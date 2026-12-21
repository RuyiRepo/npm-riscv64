"""Tests for scripts/lock_patch.py.

The tool exists because reshaping a consumer lockfile is a two-field, three-step operation
and every step was paid for once in the opencode recipe:

  * URL and integrity are a pair - changing one alone still fails ("Integrity check failed
    for tarball");
  * an optionalDependency with no resolution in the lockfile is never installed, so the
    platform package needs its own entry;
  * the wrapper's optionalDependencies map has to list it too, or the installer never
    considers it.

These tests pin those rules against a synthetic lock shaped like bun's.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import lock_patch  # noqa: E402

LOCK = """{
  "lockfileVersion": 1,
  "workspaces": {
    "": {
      "dependencies": {
        "vite": "8.2.4",
      },
    },
  },
  "packages": {
    "vite": ["vite@8.2.4", "", { "dependencies": { "lightningcss": "^1.33.0" } }, "sha512-vite=="],

    "lightningcss": ["lightningcss@1.33.0", "", { "dependencies": { "detect-libc": "^2.0.3" }, "optionalDependencies": { "lightningcss-android-arm64": "1.33.0", "lightningcss-linux-x64-gnu": "1.33.0" } }, "sha512-upstream-lightningcss=="],

    "lightningcss-android-arm64": ["lightningcss-android-arm64@1.33.0", "https://upstream.android/-/a.tgz", { "os": "android", "cpu": "arm64" }, "sha512-android=="],

    "lightningcss-linux-x64-gnu": ["lightningcss-linux-x64-gnu@1.33.0", "https://upstream.linux/-/g.tgz", { "os": "linux", "cpu": "x64" }, "sha512-x64=="],
  }
}
"""

REGISTRY = "https://group.example/repository/npm-riscv-group"


def record(*, integrate=True) -> dict:
    def entry(name, libc=None):
        found = {
            "name": name,
            "version": "1.33.0",
            "url": f"{REGISTRY}/{name}/-/{name}-1.33.0.tgz",
            "integrity": f"sha512-{name}-bytes==",
            "bytes": 1,
        }
        if libc:
            found["libc"] = libc
        return found

    entries = [entry("lightningcss")]
    if integrate:
        entries += [entry("lightningcss-linux-riscv64-gnu", "glibc"), entry("lightningcss-linux-riscv64-musl", "musl")]
    return {"package": "lightningcss", "version": "1.33.0", "registry": REGISTRY, "entries": entries}


class TarballUrlTests(unittest.TestCase):
    """The URL a record downloads from, which 404ed for the first scoped platform package.

    npm keeps the scope in the path but not in the file name, so
    "@opencode/pty-linux-riscv64-gnu" is served as ".../pty-linux-riscv64-gnu-0.6.1.tgz".
    Spelling the full name there is a 404, and the fetch step died on it.
    """

    def test_an_unscoped_package(self) -> None:
        self.assertEqual(
            lock_patch.tarball_url("https://r.example/repo/npm-riscv-group/", "lightningcss", "1.33.0"),
            "https://r.example/repo/npm-riscv-group/lightningcss/-/lightningcss-1.33.0.tgz",
        )

    def test_a_scoped_package_keeps_the_scope_out_of_the_file_name(self) -> None:
        self.assertEqual(
            lock_patch.tarball_url("https://r.example/repo/npm-riscv-group", "@opencode/pty", "0.6.1"),
            "https://r.example/repo/npm-riscv-group/@opencode/pty/-/pty-0.6.1.tgz",
        )
        self.assertEqual(
            lock_patch.tarball_url(
                "https://r.example/repo/npm-riscv-group", "@opencode/pty-linux-riscv64-gnu", "0.6.1"
            ),
            "https://r.example/repo/npm-riscv-group/@opencode/pty-linux-riscv64-gnu/-/pty-linux-riscv64-gnu-0.6.1.tgz",
        )


class LockPatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.lock = Path(self.directory.name) / "bun.lock"
        self.lock.write_text(LOCK, encoding="utf-8")

    def lines(self) -> list[str]:
        return self.lock.read_text(encoding="utf-8").splitlines()

    def lightningcss_line(self) -> str:
        return next(line for line in self.lines() if line.strip().startswith('"lightningcss":'))

    # -- the pair rule -------------------------------------------------------------------

    def test_url_and_integrity_are_rewritten_together(self) -> None:
        lock_patch.apply_record(str(self.lock), record())
        line = self.lightningcss_line()
        self.assertIn(f"{REGISTRY}/lightningcss/-/lightningcss-1.33.0.tgz", line)
        self.assertIn("sha512-lightningcss-bytes==", line)
        # The upstream digest must be gone: keeping it is the failure this tool prevents.
        self.assertNotIn("sha512-upstream-lightningcss==", line)

    def test_rewrite_does_not_touch_other_entries(self) -> None:
        before = self.lines()
        lock_patch.apply_record(str(self.lock), record())
        after = self.lines()
        untouched = [line for line in before if '"lightningcss"' not in line]
        for line in untouched:
            self.assertIn(line, after)

    def test_empty_url_field_is_handled(self) -> None:
        # A clean lockfile records "" (resolve through the registry); a resolved one holds a
        # URL. Both shapes must be accepted - matching only the URL shape is what made the
        # first version of the opencode patch a no-op on a fresh checkout.
        self.assertIn('["lightningcss@1.33.0", ""', self.lightningcss_line())
        lock_patch.apply_record(str(self.lock), record())
        self.assertIn(f'["lightningcss@1.33.0", "{REGISTRY}', self.lightningcss_line())

    def test_resolved_url_field_is_handled(self) -> None:
        self.lock.write_text(
            LOCK.replace(
                '["lightningcss@1.33.0", ""',
                '["lightningcss@1.33.0", "https://group.example/repository/npm-riscv-group/lightningcss/-/lightningcss-1.33.0.tgz"',
            ),
            encoding="utf-8",
        )
        lock_patch.apply_record(str(self.lock), record())
        self.assertEqual(self.lightningcss_line().count("https://"), 1)

    # -- the platform-package rule -------------------------------------------------------

    def test_platform_packages_get_resolutions(self) -> None:
        lock_patch.apply_record(str(self.lock), record())
        text = self.lock.read_text(encoding="utf-8")
        for name, libc in (("lightningcss-linux-riscv64-gnu", "glibc"), ("lightningcss-linux-riscv64-musl", "musl")):
            self.assertIn(f'"{name}": ["{name}@1.33.0"', text)
            self.assertIn(f'"libc": "{libc}"', text)

    def test_platform_packages_join_the_wrapper_dependencies(self) -> None:
        lock_patch.apply_record(str(self.lock), record())
        line = self.lightningcss_line()
        self.assertIn('"lightningcss-linux-riscv64-gnu": "1.33.0"', line)
        self.assertIn('"lightningcss-linux-riscv64-musl": "1.33.0"', line)
        # Upstream's own platform entries survive.
        self.assertIn('"lightningcss-linux-x64-gnu": "1.33.0"', line)

    def test_a_package_without_platform_packages_is_rewritten_and_nothing_else(self) -> None:
        """bun-pty ships its cdylib inside its own tarball: no platform package to declare.

        Its entry still needs the url and integrity of this project's republish, which is
        what the build failed on: "Integrity check failed for tarball: bun-pty".
        """
        payload = record()
        payload["entries"] = [entry for entry in payload["entries"] if entry["name"] == "lightningcss"]
        steps = lock_patch.apply_record(str(self.lock), payload)
        self.assertTrue(any("url + integrity" in step for step in steps), steps)
        line = self.lightningcss_line()
        self.assertIn(payload["entries"][0]["integrity"], line)
        self.assertNotIn("riscv64", line)
        self.assertEqual(lock_patch.verify_record(str(self.lock), payload), [])

    def test_the_platform_resolution_lands_in_the_packages_map(self) -> None:
        """A resolution inserted anywhere else makes bun reject the whole lockfile.

        The first implementation looked for a line that starts like a sibling entry, which
        matched a *workspace dependency* ("@parcel/watcher-linux-arm64-glibc": "2.5.1") and
        wrote the four-element array into that map. bun then reported
        "error: Expected a string / InvalidLockfile", ignored the lockfile, resolved from
        scratch and passed the integrity check by never reading it.
        """
        lock = self.lock.read_text(encoding="utf-8")
        lock = lock.replace(
            '      "dependencies": {\n        "vite": "8.2.4",\n      },',
            '      "dependencies": {\n        "vite": "8.2.4",\n'
            '        "lightningcss-linux-x64-gnu": "1.33.0",\n      },',
        )
        self.lock.write_text(lock, encoding="utf-8")
        lock_patch.apply_record(str(self.lock), record())
        lines = self.lock.read_text(encoding="utf-8").splitlines()
        packages = next(i for i, line in enumerate(lines) if line.rstrip() == '  "packages": {')
        for name in ("lightningcss-linux-riscv64-gnu", "lightningcss-linux-riscv64-musl"):
            index = next(i for i, line in enumerate(lines) if line.lstrip().startswith(f'"{name}": ['))
            self.assertGreater(index, packages, f"{name} was inserted outside the packages map")
        dependency_array = [
            line for line in lines[:packages] if line.lstrip().startswith('"') and '": [' in line
        ]
        self.assertEqual(dependency_array, [], "a dependency map got an array value")

    def test_missing_wrapper_entry_is_refused(self) -> None:
        self.lock.write_text(LOCK.replace('"lightningcss": ["lightningcss@1.33.0"', '"other": ["other@1.0.0"'), encoding="utf-8")
        with self.assertRaises(lock_patch.LockPatchError):
            lock_patch.apply_record(str(self.lock), record())

    # -- idempotency and the gate --------------------------------------------------------

    def test_apply_is_idempotent(self) -> None:
        self.assertTrue(lock_patch.apply_record(str(self.lock), record()))
        first = self.lock.read_text(encoding="utf-8")
        self.assertEqual(lock_patch.apply_record(str(self.lock), record()), [])
        self.assertEqual(self.lock.read_text(encoding="utf-8"), first)

    def test_verify_accepts_a_reshaped_lock(self) -> None:
        lock_patch.apply_record(str(self.lock), record())
        self.assertEqual(lock_patch.verify_record(str(self.lock), record()), [])

    def test_verify_rejects_an_unreshaped_lock(self) -> None:
        problems = lock_patch.verify_record(str(self.lock), record())
        self.assertTrue(problems)
        self.assertTrue(any("no resolution" in problem for problem in problems))
        self.assertTrue(any("does not carry the recorded integrity" in problem for problem in problems))

    def test_verify_names_what_is_missing_from_the_wrapper(self) -> None:
        lock_patch.apply_record(str(self.lock), record())
        # Drop one optionalDependency from the wrapper line, as a hand edit could.
        self.lock.write_text(
            self.lock.read_text(encoding="utf-8").replace('"lightningcss-linux-riscv64-musl": "1.33.0", ', ""),
            encoding="utf-8",
        )
        problems = lock_patch.verify_record(str(self.lock), record())
        self.assertTrue(any("optionalDependencies does not list" in problem for problem in problems))


class RecordTests(unittest.TestCase):
    def test_libc_vocabulary_is_translated_to_npm(self) -> None:
        # A Rust target triple says gnu/musl; npm's libc field says glibc/musl.
        self.assertEqual(lock_patch.NPM_LIBC["gnu"], "glibc")
        self.assertEqual(lock_patch.NPM_LIBC["glibc"], "glibc")
        self.assertEqual(lock_patch.NPM_LIBC["musl"], "musl")

    def test_platform_version_must_match_the_wrapper(self) -> None:
        with self.assertRaises(lock_patch.LockPatchError):
            lock_patch.build_record(
                REGISTRY,
                "lightningcss@1.33.0",
                ["lightningcss-linux-riscv64-gnu@1.32.0:glibc"],
            )

    def test_unknown_libc_is_refused(self) -> None:
        with self.assertRaises(lock_patch.LockPatchError):
            lock_patch.build_record(
                REGISTRY,
                "lightningcss@1.33.0",
                ["lightningcss-linux-riscv64-foo@1.33.0:uclibc"],
            )


class RecipeAdoptionTests(unittest.TestCase):
    """No recipe may hand-roll lockfile reshaping: the rules above are not obvious."""

    def test_commands_that_edit_bun_lock_use_the_tool(self) -> None:
        offenders = []
        for path in sorted((REPO_ROOT / "packages").rglob("commands/*")):
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            touches_lock = "bun.lock" in text and ".write(" in text or 'open(path, "w"' in text and "bun.lock" in text
            if touches_lock and "lock_patch.py" not in text:
                offenders.append(str(path.relative_to(REPO_ROOT)))
        self.assertEqual(offenders, [], "use scripts/lock_patch.py instead of rewriting bun.lock by hand")


if __name__ == "__main__":
    unittest.main()
