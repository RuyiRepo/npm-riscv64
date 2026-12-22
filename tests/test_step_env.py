"""A recipe step script may only use variables the rendered action exports.

The failure this prevents, measured on the first CI run of seven new recipes: every fetch
step stopped at line 8 with ``UPSTREAM_REF: UPSTREAM_REF is not set``. The scripts had been
written against ``.stat`` fields (``upstream.ref``) and a registry name (``RUYI_NPM_GROUP``)
that the framework never passes into a container - a recipe that clones upstream hardcodes
its ref, and the registries arrive as ``RUYI_NPM_DEPENDENCIES`` / ``RUYI_NPM_BASELINE``.
Locally the same scripts ran fine because the surrounding shell happened to define them.

So the contract is read from the templates rather than restated here: what a step exports is
whatever its ``docker run`` block passes with ``-e``. A reference is a failure when it cannot
survive ``set -u`` - a bare ``$VAR`` or a ``:?`` message - and passes when every use carries
a default (``${VAR:-x}``), because that is a deliberate fallback rather than an assumption.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = REPO_ROOT / ".github" / "templates"

#: Which template step runs each ``commands/<name>``. The physical action (hardware) renders
#: install + verify; the build action renders the rest.
STEP_NAMES = {
    "fetch": ("fetch upstream source",),
    "patch": ("apply patches",),
    "build": ("build",),
    "test": ("test", "test (physical)"),
    "publish": ("publish",),
}

#: The hardware action does not pass its environment through ``docker run``: every step runs
#: inside scripts/physical_template.sh, which exports one set of names for all of them.
PHYSICAL_STEPS = ("install", "verify")
PHYSICAL_HARNESS = REPO_ROOT / "scripts" / "physical_template.sh"

#: Set by the harness around a step rather than by its ``docker run`` block.
HARNESS = {"HOME", "PATH", "GITHUB_WORKSPACE", "LD_LIBRARY_PATH", "CI", "TMPDIR", "TZ"}

#: Shell internals and literals that look like environment names.
BENIGN = {"PWD", "OLDPWD", "ORIGIN", "RANDOM", "SECONDS", "LINENO", "IFS", "BASH_SOURCE", "EPOCHSECONDS"}

#: Generous on purpose: a name the file assigns itself is not the author's assumption about
#: the framework, and a case branch (``glibc) ABI=gnu ;;``) assigns just as well as a plain
#: line does.
_ASSIGNED = re.compile(r"(?:^|[;)|\s])([A-Za-z_][A-Za-z0-9_]*)=", re.MULTILINE)
#: `${NAME...}` including the operator, so a default can be told from a requirement.
_BRACED = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)([^}]*)\}")
_BARE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")
_EXPORTED = re.compile(r"-e\s+([A-Za-z_][A-Za-z0-9_]*)=")
_STEP = re.compile(r"^    - name: (.+)$", re.MULTILINE)


def physical_harness_exports() -> set[str]:
    """What a hardware step can read: the template's ``env:`` map plus the shell's exports."""
    names: set[str] = set()
    # The workflow exports part of it (RECIPE_DIR among them); the shell script exports the
    # rest (PHYSICAL_CONSUMER, PHYSICAL_WORK, ...).
    template = (TEMPLATES / "physical.template.yml").read_text(encoding="utf-8")
    names |= set(re.findall(r"^\s+([A-Z][A-Z0-9_]*):", template, re.MULTILINE))
    for line in PHYSICAL_HARNESS.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        role = stripped.removeprefix("export ").split("=", 1)[0]
        if "=" in stripped and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", role.split()[0]):
            names.add(role.split()[0])
    return names


def _with_sourced_helpers(path: Path) -> str:
    """Snippet text, plus any repo script it sources.

    ``scripts/step_dirs.sh`` is what defines ``ROOT``, and what turns the relative
    ``SRC_DIR``/``OUT_DIR`` into absolute paths, so a snippet that sources it does not
    reference those names unset - the assignment lives in the helper.
    """
    text = uncommented(path.read_text(encoding="utf-8", errors="replace"))
    for name in re.findall(r"^\s*\.\s+\"?\$[_A-Za-z]+/(scripts/[A-Za-z0-9_.-]+)\"?", text, re.MULTILINE):
        helper_path = REPO_ROOT / name
        if helper_path.is_file():
            text += "\n" + helper_path.read_text(encoding="utf-8", errors="replace")
    return uncommented(text)


def exported_by_step() -> dict[str, set[str]]:
    """Map each template step name to the variables its container is given."""
    found: dict[str, set[str]] = {}
    for template in sorted(TEMPLATES.glob("*.yml")):
        text = template.read_text(encoding="utf-8")
        steps = list(_STEP.finditer(text))
        for index, match in enumerate(steps):
            end = steps[index + 1].start() if index + 1 < len(steps) else len(text)
            body = text[match.end() : end]
            names = set(_EXPORTED.findall(body))
            if names:
                found.setdefault(match.group(1).strip(), set()).update(names)
    return found


def safe_reference(operator: str) -> bool:
    """A reference survives ``set -u`` when it has a value to fall back on."""
    if operator.startswith((":?", "?")):
        return False
    return operator.startswith((":-", ":+", "-", "+"))


#: Single-quoted text is not expanded, so it is skipped - but only within one line. A
#: regex that may cross newlines pairs an apostrophe in one command with one in another and
#: silently swallows everything between them; measured: it hid a bare $TMP_DIR in a test step,
#: which then died in CI on "TMP_DIR: unbound variable".
_SINGLE_QUOTED = re.compile(r"'[^'\n]*'")
_ALL_CAPS = re.compile(r"^[A-Z][A-Z0-9_]*$")


def uncommented(text: str) -> str:
    """Drop whole-line comments, which talk about variables instead of reading them."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def unsafe_references(text: str, provided: set[str]) -> list[str]:
    """References that would stop the step under ``set -u``.

    Two classes, deliberately different in strictness:

    * ``${NAME:?message}`` and ``${NAME?message}`` assert the variable exists, so any case is
      reported - that operator only ever appears on an input the author expected.
    * a plain ``$NAME`` is reported only for all-caps names, because those are the framework
      and configuration names; ``$abi`` or ``$f`` is a loop variable the shell defines.

    Single-quoted text is skipped and an operator starting with ``.`` or ``(`` is treated as
    another language's interpolation: ``jq -r '$JSON.name'`` and ``${JSON.stringify(x)}`` in an
    embedded script are not shell expansions.
    """
    assigned = set(_ASSIGNED.findall(text))
    scannable = _SINGLE_QUOTED.sub("''", text)
    problems = []
    for name, operator in _BRACED.findall(scannable):
        if name in assigned or name in provided or name in HARNESS or name in BENIGN:
            continue
        if operator.startswith((".", "(")):
            # Not shell: `${JSON.stringify(x)}` inside an embedded script.
            continue
        if operator.startswith((":?", "?")):
            problems.append(f"${{{name}}}{operator[:2]}")
        elif not safe_reference(operator) and _ALL_CAPS.match(name):
            problems.append(f"${{{name}}}")
    for line in scannable.splitlines():
        for name in _BARE.findall(line):
            if name in assigned or name in provided or name in HARNESS or name in BENIGN:
                continue
            if not _ALL_CAPS.match(name):
                continue
            # `[ -n "${CODEX_BUILD_JOBS:-}" ] && jobs="$CODEX_BUILD_JOBS"`: the bare use is on
            # the line that just proved the variable is set, so it cannot trip set -u.
            if f"${{{name}:-" in line or f"${{{name}:+" in line:
                continue
            problems.append(f"${name}")
    return problems


def recipe_commands() -> list[Path]:
    return sorted(
        path
        for path in (REPO_ROOT / "packages").rglob("commands/*")
        if path.is_file()
    )


class StepEnvTests(unittest.TestCase):
    def test_the_templates_export_something(self) -> None:
        # A silent parse failure would make the whole gate vacuous.
        exported = exported_by_step()
        self.assertIn("build", exported)
        self.assertIn("SRC_DIR", exported["build"])
        self.assertIn("RUYI_NPM_DEPENDENCIES", exported["fetch upstream source"])
        self.assertIn("PHYSICAL_CONSUMER", physical_harness_exports())

    def test_no_step_requires_a_variable_the_framework_does_not_export(self) -> None:
        exported = exported_by_step()
        offences = []
        harness = physical_harness_exports()
        for path in recipe_commands():
            step = path.name
            if step in PHYSICAL_STEPS:
                for problem in unsafe_references(path.read_text(encoding="utf-8", errors="replace"), harness):
                    offences.append(f"{path.relative_to(REPO_ROOT)}: {problem}")
                continue
            names = STEP_NAMES.get(step)
            if not names:
                self.fail(f"{path.relative_to(REPO_ROOT)}: no template step known for commands/{step}")
            provided: set[str] = set()
            for name in names:
                provided |= exported.get(name, set())
            if not provided:
                self.fail(f"template exports nothing for step {names}; update STEP_NAMES or the template")
            for problem in unsafe_references(_with_sourced_helpers(path), provided):
                offences.append(f"{path.relative_to(REPO_ROOT)}: {problem}")
        self.assertEqual(offences, [], "these variables are not exported to the step and have no default")

    def test_an_apostrophe_does_not_swallow_the_rest_of_the_file(self) -> None:
        """Single-quoted text is skipped, but only within a line.

        A regex that pairs an apostrophe in one command with one in another treats everything
        between them as a literal and hides real references - measured: a bare $TMP_DIR in a
        test step went unflagged, and CI then died on "TMP_DIR: unbound variable". The
        variable is not exported to test or build steps (only to fetch).
        """
        text = "echo \"it's fine\"\nWRAP=\"$TMP_DIR/wrapper-sim\"\necho 'done'\n"
        self.assertEqual(unsafe_references(text, set()), ["$TMP_DIR"])

    def test_a_guarded_bare_reference_is_not_an_offence(self) -> None:
        # `[ -n "${CODEX_BUILD_JOBS:-}" ] && jobs="$CODEX_BUILD_JOBS"`: the bare use sits on
        # the line that just proved the variable is set, so set -u cannot trip on it.
        guarded = '[ -n "${CODEX_BUILD_JOBS:-}" ] && jobs="$CODEX_BUILD_JOBS"\n'
        self.assertEqual(unsafe_references(guarded, set()), [])
        unguarded = 'jobs="$CODEX_BUILD_JOBS"\n'
        self.assertEqual(unsafe_references(unguarded, set()), ["$CODEX_BUILD_JOBS"])

    def test_the_rule_catches_the_failure_that_stopped_seven_recipes(self) -> None:
        # The exact shape the first CI run died on.
        text = 'set -euo pipefail\nREF="${UPSTREAM_REF:?UPSTREAM_REF is not set}"\n'
        self.assertEqual(unsafe_references(text, set()), ["${UPSTREAM_REF}:?"])
        # A default is a deliberate fallback, not an assumption.
        self.assertEqual(unsafe_references('REF="${UPSTREAM_REF:-v2.6.3}"\n', set()), [])
        self.assertEqual(unsafe_references('git clone --branch "${UPSTREAM_REF:-v1}" r\n', set()), [])
        # A bare use under `set -u` fails just as hard.
        self.assertEqual(unsafe_references('git apply "$RECIPE_DIR/x.patch"\n', set()), ["$RECIPE_DIR"])
        # Provided or locally assigned names are fine.
        self.assertEqual(unsafe_references('cd "$SRC_DIR"\n', {"SRC_DIR"}), [])
        self.assertEqual(unsafe_references('OUT_DIR=out\nmkdir -p "$OUT_DIR"\n', set()), [])


class StepScriptShapeTests(unittest.TestCase):
    """Catches the other two failures the first CI replay produced.

    A step is told ``SRC_DIR=src`` and ``OUT_DIR=out`` - both relative - and runs from the
    workspace root. A script that enters the source tree and then writes to ``$OUT_DIR``
    puts the artifact in ``src/out``: ripgrep's binary landed there and its test step then
    reported "no binary at out/bin/rg". The fix is to resolve both paths once, before any
    ``cd``, which is what ``PRELUDE`` recognises.
    """

    PRELUDE = "scripts/step_dirs.sh"

    def test_a_step_resolves_its_directories_through_step_dirs(self) -> None:
        """Every step sees a different working directory, so relative is never safe.

        The action runs fetch and the patch step from the workspace root but build and test
        from the source tree (``-w /w/{{src.dir}}``), and it exports ``SRC_DIR=src`` /
        ``OUT_DIR=out`` relative to the root. Reading them as relative to ``$PWD`` produced
        ``cd: /w/src/src: No such file or directory`` in all six native recipes and
        ``binding.gyp not found (cwd: /w/src/src)`` in the watcher one.
        """
        # Which steps the template gives a non-root workdir: that is the contract, not a list
        # kept by hand here.
        stranded: set[str] = set()
        for template in sorted(TEMPLATES.glob("*.yml")):
            text = template.read_text(encoding="utf-8")
            steps = list(_STEP.finditer(text))
            for index, match in enumerate(steps):
                end = steps[index + 1].start() if index + 1 < len(steps) else len(text)
                if re.search(r'-w "/w/\{\{', text[match.end() : end]):
                    for name in STEP_NAMES.get(match.group(1).strip(), ()):
                        stranded.add(name)
        self.assertTrue(stranded, "no template step runs outside the workspace root any more")

        offenders = []
        for path in recipe_commands():
            if path.name not in stranded:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if "$SRC_DIR" not in text and "$OUT_DIR" not in text:
                continue  # derives everything from $PWD, which is the tree here
            if self.PRELUDE not in text:
                offenders.append(str(path.relative_to(REPO_ROOT)))
        self.assertEqual(offenders, [], "source scripts/step_dirs.sh: this step does not start at the root")

    def test_no_step_assumes_it_runs_from_the_workspace_root(self) -> None:
        offenders = []
        for path in recipe_commands():
            for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if re.search(r'"\$\(pwd\)/scripts/|"\$PWD/scripts/', line):
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{number}")
        self.assertEqual(offenders, [], "scripts/ is under $ROOT, not necessarily under $PWD")

    def test_a_fetch_step_stages_nothing_before_it_wipes_the_tree(self) -> None:
        """`rm -rf "$SRC_DIR"` deletes OUT_DIR too, because OUT_DIR lives inside the tree.

        Measured: opencode's fetch staged its increment and then wrote the lightningcss
        record into src/out/work, after the clone had already removed the directory -
        FileNotFoundError: /w/src/out/work/lightningcss-lock.json.
        """
        offenders = []
        staging = re.compile(r'^\s*(?:mkdir -p|cp |install |git -C|python3 \S+ .*--out )')
        for path in recipe_commands():
            if path.name != "fetch":
                continue
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            wipe = next((i for i, line in enumerate(lines) if 'rm -rf "$SRC_DIR"' in line), None)
            if wipe is None:
                continue
            for index, line in enumerate(lines[:wipe]):
                if "$OUT_DIR" in line and staging.match(line) and not line.lstrip().startswith("#"):
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{index + 1}")
                    break
        self.assertEqual(offenders, [], "stage into $OUT_DIR after the clone, not before")

    def test_no_step_uses_a_tool_the_images_do_not_ship(self) -> None:
        # xxd sits in vim-common; the riscv64 image has none, so a digest check written with
        # it failed on the first real run. od is in coreutils and is everywhere.
        offenders = []
        for path in recipe_commands():
            for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if re.search(r"\bxxd\b", line) and not line.lstrip().startswith("#"):
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{number}")
        self.assertEqual(offenders, [], "the build images have no xxd; pipe through `od -An -v -tx1`")


if __name__ == "__main__":
    unittest.main()
