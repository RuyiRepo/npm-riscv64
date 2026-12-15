#!/usr/bin/env python3
"""Checks the upstream increments a recipe carries.

Two kinds of patch live in a recipe and they must never be confused
(.dsh/plan.md D34):

* ``patches/`` changes the source so it builds and tests on riscv64. The composite
  action applies it, and it is part of the build key.
* ``upstream/`` is a patch for an upstream pull request. It is never applied here;
  it exists so the riscv64 increment can be submitted as it is, and so reviewers can
  see exactly what upstream would have to accept.

This module holds ``upstream/`` to that promise: a real unified diff against
upstream's own files, carrying the PR description, mentioning nothing that belongs
to this repository, and (when a network is available) applying cleanly to the
source tree the recipe pins.

Usage::

    check_patches.py --root packages/            # offline checks only
    check_patches.py --root packages/ --network  # also git apply --check upstream
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import re
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import recipe_lib as rl  # noqa: E402

#: The PR description a patch has to carry; a patch without it cannot be submitted.
#: The base is not in this tuple because an increment names it one of two ways: a git ref
#: (``Upstream-Base``) for a source-tree change, or a published tarball
#: (``Upstream-Base-Tarball`` + ``Upstream-Base-Integrity``) for a wrapper shim.
HEADER_FIELDS = ("Upstream-PR", "Upstream-Repo", "Upstream-Files")

#: Strings that only exist in this repository. A patch naming any of them has picked
#: up something from our side and is not an upstream increment any more.
LOCAL_MARKERS = (
    "forgestash",
    "oepkgs",
    "npm-rv-test",
    "dsh-",
    ".dsh/",
    "scripts/check_patches.py",
    "scripts/render.py",
    "recipes",
    "riscv64-cross.Dockerfile",
    "riscv64-toolchain.Dockerfile",
)

DIFF_HEADER = re.compile(r"^diff --git a/(?P<old>[^\s]+) b/(?P<new>[^\s]+)$")
PLUS_FILE = re.compile(r"^\+\+\+ b/(?P<path>[^\s]+)$")
MINUS_FILE = re.compile(r"^--- a/(?P<path>[^\s]+)$")


#: The parser lives in recipe_lib because the published support list reads the same
#: headers (`scripts/ruyirepo_sync.py`); one implementation, one interpretation.
parse_patch = rl.parse_increment_patch


def check_header(where: str, header: dict[str, str]) -> list[str]:
    problems = []
    for field in HEADER_FIELDS:
        if not header.get(field):
            problems.append(f"{where}: missing the '{field}:' line of the PR description")
    git_base = header.get(rl.BASE_FIELD_GIT)
    tarball = header.get(rl.BASE_FIELD_TARBALL)
    if git_base and tarball:
        problems.append(
            f"{where}: names both a git base and a tarball base; an increment has one "
            "base, and which one decides how it is checked"
        )
    elif not git_base and not tarball:
        problems.append(
            f"{where}: no base - give the upstream ref it was written against "
            f"('{rl.BASE_FIELD_GIT}: <tag> (<commit>)') or the release tarball it changes "
            f"('{rl.BASE_FIELD_TARBALL}: <url>'); an increment nobody can check against "
            "something is a claim, not a record"
        )
    if tarball:
        integrity = header.get(rl.BASE_FIELD_INTEGRITY)
        if not integrity:
            problems.append(
                f"{where}: a tarball base needs '{rl.BASE_FIELD_INTEGRITY}:' - the url "
                "is a release artifact, and an unpinned one can be replaced under the "
                "reader's feet"
            )
        elif not integrity.startswith(("sha512-", "sha256-", "sha1-")):
            problems.append(
                f"{where}: '{rl.BASE_FIELD_INTEGRITY}' must be a subresource-integrity "
                "digest (sha512-<base64>)"
            )
    return problems


def check_shape(where: str, body: list[str], files: list[str]) -> list[str]:
    problems: list[str] = []
    if not body:
        problems.append(f"{where}: no unified diff found")
        return problems
    if not files:
        problems.append(f"{where}: no '+++ b/<path>' line; the diff has no target file")
    if any(line.startswith("--- /dev/null") for line in body):
        problems.append(
            f"{where}: the increment creates a file; adding upstream files is not what "
            "a riscv64 increment does"
        )
    if any(line.startswith("+++ /dev/null") for line in body):
        problems.append(f"{where}: the increment deletes an upstream file")
    if any(re.match(r"^[-+]{3} (?!/dev/null|[ab]/)", line) for line in body):
        problems.append(f"{where}: a path lacks the a/ or b/ prefix (is it a real git diff?)")
    for line in body:
        if DIFF_HEADER.match(line):
            continue
        if line.startswith("diff --git") and not DIFF_HEADER.match(line):
            problems.append(f"{where}: malformed diff header: {line}")
    return problems


def check_paths(where: str, files: list[str], touches: list[str]) -> list[str]:
    problems: list[str] = []
    declared = {str(item) for item in touches}
    for path in files:
        if path not in declared:
            problems.append(
                f"{where}: the diff touches '{path}', which is not listed in "
                f"upstream_increments.touches ({', '.join(sorted(declared)) or 'empty'})"
            )
    for path in sorted(declared - set(files)):
        problems.append(
            f"{where}: touches names '{path}', but the diff does not change it"
        )
    return problems


def check_no_local_leak(where: str, body: list[str], registry_hosts: set[str]) -> list[str]:
    problems: list[str] = []
    corpus = "\n".join(line for line in body if line.startswith(("+", "-")))
    for marker in LOCAL_MARKERS:
        if marker in corpus:
            problems.append(
                f"{where}: the added lines mention '{marker}', which belongs to this "
                "repository, not to an upstream patch"
            )
    for host in sorted(registry_hosts):
        if host and host in corpus:
            problems.append(f"{where}: the added lines mention the registry host '{host}'")
    return problems


def check_applies_tarball(
    where: str, text: str, url: str, integrity: str
) -> list[str]:
    """Download the release tarball a shim is written against and apply it there.

    A ``wrapper-shim`` changes a file that only exists after upstream's release step,
    so there is no source tree to clone: the base is the tarball itself, pinned by the
    digest in the header. The diff is written against the archive's own paths
    (``a/package/install.js``), so it is checked inside the unpacked ``package/``
    directory with ``-p2``.
    """
    try:
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "base.tgz"
            request = urllib.request.Request(url, headers={"User-Agent": "check_patches.py"})
            with urllib.request.urlopen(request, timeout=120) as response:
                archive.write_bytes(response.read())
            algorithm, _, expected = integrity.partition("-")
            digest = hashlib.new(algorithm, archive.read_bytes()).digest()
            actual = base64.b64encode(digest).decode("ascii")
            if actual != expected.strip():
                return [
                    f"{where}: the tarball at {url} does not match "
                    f"{rl.BASE_FIELD_INTEGRITY} (expected {expected.strip()[:16]}…, "
                    f"got {actual[:16]}…)"
                ]
            unpacked = Path(tmp) / "base"
            unpacked.mkdir()
            with tarfile.open(archive) as tar:
                tar.extractall(unpacked)
            inner = unpacked / "package"
            cwd = inner if inner.is_dir() else unpacked
            patch = Path(tmp) / "increment.patch"
            patch.write_text(text, encoding="utf-8")
            result = subprocess.run(
                ["git", "apply", "--check", "-p2", str(patch)],
                cwd=cwd,
                capture_output=True,
                text=True,
            )
            if result.returncode != 0:
                return [
                    f"{where}: the shim does not apply to {url}: {result.stderr.strip()}"
                ]
    except (OSError, tarfile.TarError, ValueError) as exc:
        return [f"{where}: cannot check the tarball base {url}: {exc}"]
    return []


def check_applies(where: str, text: str, repo: str, ref: str) -> list[str]:
    """Fetch the pinned ref and assert the patch applies to it (needs a network)."""
    try:
        with tempfile.TemporaryDirectory() as tmp:
            clone = Path(tmp) / "upstream"
            result = subprocess.run(
                ["git", "clone", "--quiet", "--depth", "1", "--branch", ref, repo, str(clone)],
                capture_output=True,
                text=True,
            )
            if result.returncode != 0:
                return [f"{where}: cannot clone {repo} at {ref}: {result.stderr.strip()}"]
            patch = Path(tmp) / "increment.patch"
            patch.write_text(text, encoding="utf-8")
            result = subprocess.run(
                ["git", "apply", "--check", str(patch)],
                cwd=clone,
                capture_output=True,
                text=True,
            )
            if result.returncode != 0:
                return [
                    f"{where}: the patch does not apply to {repo} at {ref}: "
                    f"{result.stderr.strip()}"
                ]
    except OSError as exc:  # git missing, or a sandbox without a network
        return [f"{where}: cannot run git: {exc}"]
    return []


def check_naming_equivalence(target: rl.Target, stat: dict, increments_text: str) -> list[str]:
    """The published platform package and the increment must name the same target.

    Two naming conventions exist, and the recipe says which one it follows
    (``platform_naming``, §11):

    * ``napi`` (default) - napi-rs names a binding after its target triple,
      ``riscv64gc-unknown-linux-gnu`` -> ``@<scope>/binding-linux-riscv64-gnu``;
    * ``upstream-tag`` - the platform package is a *tagged version* of the recipe's own
      name (``@openai/codex@0.174.0-linux-riscv64``), which is how upstream publishes
      per-platform payloads and how the wrapper resolves them. Such a payload is
      often a static binary, so ``libc`` is legitimately absent.

    Either way the increment has to add the target the recipe publishes, otherwise the
    dependency it names would never exist.
    """
    problems: list[str] = []
    # napi names the package after the target triple (``...-linux-riscv64-gnu``),
    # while npm's libc field says "glibc": one is the toolchain ABI name, the other
    # the C library family, and they have to be mapped or this check lies.
    libc_suffix = {"glibc": "gnu", "musl": "musl"}
    naming = rl.platform_naming_of(stat)
    # What the increment *adds*, not what it says about itself: the header prose names
    # the target too, and a patch that adds nothing while describing everything would
    # otherwise pass this check.
    added = "\n".join(
        line
        for line in increments_text.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    )
    bindings = [
        entry
        for entry in stat.get("npm_publish") or []
        if isinstance(entry, dict) and entry.get("role") == "binding"
    ]
    if not bindings:
        return problems
    for entry in bindings:
        name = str(entry.get("name") or "")
        libc = str(entry.get("libc") or "")
        cpu = str(entry.get("cpu") or "")
        if naming == rl.PLATFORM_NAMING_UPSTREAM_TAG:
            problems.extend(
                _check_upstream_tag_binding(target, entry, name, added)
            )
            continue
        if not cpu or not libc:
            problems.append(
                f"{target.ident}: binding '{name}' needs cpu and libc so its name can be "
                "checked against the napi target"
            )
            continue
        suffix = libc_suffix.get(libc, libc)
        expected = f"-{cpu}-{suffix}"
        if not name.endswith(expected):
            problems.append(
                f"{target.ident}: binding '{name}' does not end with '{expected}'; napi "
                "names platform packages after the target triple"
            )
        if "riscv64gc-unknown-linux-" not in added:
            problems.append(
                f"{target.ident}: the increment does not add a riscv64gc-unknown-linux "
                "target, so upstream would never build the package this recipe publishes"
            )
    return problems


def _check_upstream_tag_binding(
    target: rl.Target, entry: dict, name: str, added: str
) -> list[str]:
    """A tag-named platform package must carry the tag the increment adds."""
    problems: list[str] = []
    tag = str(entry.get("tag") or "")
    version = str(entry.get("version") or "")
    if not tag:
        problems.append(
            f"{target.ident}: binding '{name}' needs a tag under platform_naming: "
            "upstream-tag (it is the version suffix and what the increment must add)"
        )
        return problems
    if not version.endswith(f"-{tag}"):
        problems.append(
            f"{target.ident}: binding '{name}' has version '{version}', which does not "
            f"end with its tag '-{tag}' - the tagged version is what npm resolves"
        )
    if tag not in added:
        problems.append(
            f"{target.ident}: the increment does not mention the tag '{tag}', so "
            "upstream would never publish the version this recipe republishes"
        )
    if "riscv64gc-unknown-linux-" not in added:
        problems.append(
            f"{target.ident}: the increment does not add a riscv64gc-unknown-linux "
            "target, so upstream would never build the package this recipe publishes"
        )
    return problems


def check_build_patches(target: rl.Target, stat: dict) -> list[str]:
    """Hold ``patches/`` to its one job: a fix this repository needs to build.

    The two directories cannot drift into each other any more because every build patch
    says, in its own header, why it is not an increment:

    * ``Build-Patch: build-only`` - it changes nothing a consumer observes;
    * ``Build-Patch: increment upstream/<name>.patch`` - the build applies that increment
      through ``applies_as``, so the file here must be derived from it, not a second copy.

    A build patch without a header is refused: nothing in it distinguishes "this is how
    the tree compiles on riscv64" from "this is what we ship beyond upstream", and the
    first question a reviewer asks is which one it is.
    """
    problems: list[str] = []
    increments = stat.get("upstream_increments") or []
    declared = {
        str(item.get("patch")): item
        for item in increments
        if isinstance(item, dict) and item.get("patch")
    }
    for directory in (target.path.parent / rl.COMMON_DIR, target.path):
        patches_dir = directory / "patches"
        if not patches_dir.is_dir():
            continue
        for entry in sorted(patches_dir.iterdir()):
            if not entry.is_file() or entry.name.startswith(".") or entry.suffix != ".patch":
                continue
            where = f"{target.ident} patches/{entry.name}"
            header, _, files = parse_patch(entry.read_text(encoding="utf-8"))
            value = str(header.get(rl.BUILD_PATCH_FIELD) or "").strip()
            if not value:
                problems.append(
                    f"{where}: no '{rl.BUILD_PATCH_FIELD}:' header - say '"
                    f"{rl.BUILD_PATCH_ONLY}' if it changes nothing a consumer sees, or "
                    f"'increment upstream/<name>.patch' if it applies an increment"
                )
                continue
            if value == rl.BUILD_PATCH_ONLY:
                continue
            match = rl.BUILD_PATCH_FROM_INCREMENT.match(value)
            if not match:
                problems.append(
                    f"{where}: '{rl.BUILD_PATCH_FIELD}: {value}' is neither "
                    f"'{rl.BUILD_PATCH_ONLY}' nor 'increment upstream/<name>.patch'"
                )
                continue
            named = match.group("patch")
            item = declared.get(named)
            if item is None:
                problems.append(
                    f"{where}: applies '{named}', which upstream_increments does not declare"
                )
                continue
            if not (target.path / named).is_file():
                problems.append(f"{where}: applies '{named}', which does not exist")
                continue
            mapping = item.get("applies_as") if isinstance(item.get("applies_as"), dict) else {}
            unmapped = [
                path
                for path in files
                if path not in mapping and path not in map(str, mapping.values())
            ]
            if unmapped:
                problems.append(
                    f"{where}: '{named}' has no applies_as mapping for "
                    f"{', '.join(unmapped)} - the derived patch would not cover this file, "
                    "so the build patch is a second copy of the increment"
                )
    return problems


def check_target(target: rl.Target, stat: dict, *, network: bool = False) -> list[str]:
    problems: list[str] = []
    increments = stat.get("upstream_increments") or []
    if not increments:
        return problems

    registry_hosts = set()
    for entry in stat.get("npm_publish") or []:
        if isinstance(entry, dict):
            registry = str(entry.get("registry") or "")
            if registry and "registry.npmjs.org" not in registry:
                host = re.sub(r"^[a-z]+://", "", registry).split("/")[0]
                if host:
                    registry_hosts.add(host)

    all_text = ""
    for index, item in enumerate(increments):
        if not isinstance(item, dict):
            continue
        # A fork build has no patch to inspect: its provenance is the recipe's `source:`.
        if not item.get("patch"):
            continue
        where = f"{target.ident} upstream_increments[{index}] ({item.get('patch')})"
        path = target.path / str(item.get("patch") or "")
        if not path.is_file():
            problems.append(f"{where}: missing patch file")
            continue
        text = path.read_text(encoding="utf-8")
        all_text += text
        header, body, files = parse_patch(text)
        problems.extend(check_header(where, header))
        problems.extend(check_shape(where, body, files))
        problems.extend(check_paths(where, files, item.get("touches") or []))
        problems.extend(check_no_local_leak(where, body, registry_hosts))
        if network:
            # The base named in the file decides how it is checked. A git base is cloned
            # at the ref the header names - not the recipe's - because that is what the
            # patch claims to be written against; the tarball base is downloaded and
            # verified against its digest.
            tarball = header.get(rl.BASE_FIELD_TARBALL)
            git_base = header.get(rl.BASE_FIELD_GIT)
            if tarball:
                problems.extend(
                    check_applies_tarball(
                        where, text, tarball, header.get(rl.BASE_FIELD_INTEGRITY, "")
                    )
                )
            elif git_base:
                repo = str(header.get("Upstream-Repo") or "")
                ref = str(git_base).split()[0] if str(git_base).split() else ""
                if repo and ref:
                    problems.extend(check_applies(where, text, repo, ref))

    problems.extend(check_naming_equivalence(target, stat, all_text))
    problems.extend(check_build_patches(target, stat))
    return problems


def check_all(root: Path, *, network: bool = False) -> tuple[int, list[str]]:
    problems: list[str] = []
    targets = rl.enumerate_targets(root)
    checked = 0
    for target in targets:
        stat = rl.load_stat(target)
        if stat.get("upstream_increments"):
            checked += 1
        problems.extend(check_target(target, stat, network=network))
    return checked, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check a recipe's upstream increments")
    parser.add_argument("--root", default="packages", help="recipes root (default: packages)")
    parser.add_argument(
        "--network",
        action="store_true",
        help="also clone the pinned upstream ref and run git apply --check",
    )
    args = parser.parse_args(argv)

    checked, problems = check_all(Path(args.root), network=args.network)
    for problem in problems:
        print(f"[FAIL] {problem}")
    print(f"checked {checked} recipe(s) with upstream increments, {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
