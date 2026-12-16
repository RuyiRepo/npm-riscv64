"""Checks for the upstream-increment verifier (scripts/check_patches.py).

The point of these tests is the boundary itself: a patch that would ship a
build-time change or mention anything of this repository must not pass, because
"submit it upstream as is" is the only reason those files exist
(.dsh/plan.md D34).
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import check_patches as cp  # noqa: E402
import recipe_lib as rl  # noqa: E402

GOOD_PATCH = """\
Upstream-PR: ci: build a riscv64 prebuild
Upstream-Repo: https://github.com/example/demo
Upstream-Base: v1.0.0 (deadbeef)
Upstream-Files: .github/workflows/ci.yml

diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml
--- a/.github/workflows/ci.yml
+++ b/.github/workflows/ci.yml
@@ -1,2 +1,4 @@
 name: CI
+  build-riscv64:
+    runs-on: [self-hosted, linux, riscv64]
"""

STAT = """\
upstream:
  repo: https://github.com/example/demo
  ref: v1.0.0

artifacts:
  path: prebuilds/linux-riscv64/*.node

npm_publish:
  - role: main
    name: demo
    version: 1.0.0
    dir: .
    registry: https://mirror.example.net/repository/npm-local/
"""


class IncrementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.recipe = self.root / "packages/demo/1.0.0"
        (self.recipe / "upstream").mkdir(parents=True)
        self.patch = self.recipe / "upstream/riscv64.patch"

    def target(self) -> rl.Target:
        return rl.Target(pkg="demo", ver="1.0.0", path=self.recipe)

    def stat(self, patch_text: str, touches: list[str] | None = None, **extra) -> dict:
        self.patch.write_text(patch_text, encoding="utf-8")
        stat = yaml.safe_load(STAT)
        stat["upstream_increments"] = [
            {
                "patch": "upstream/riscv64.patch",
                "touches": touches or [".github/workflows/ci.yml"],
                "pr": "build a riscv64 prebuild",
            }
        ]
        stat.update(extra)
        return stat

    def check(self, patch_text: str, **kwargs) -> list[str]:
        return cp.check_target(self.target(), self.stat(patch_text, **kwargs))

    def test_a_well_formed_increment_passes(self):
        self.assertEqual(self.check(GOOD_PATCH), [])

    def test_the_pr_description_is_required(self):
        body_only = GOOD_PATCH[GOOD_PATCH.index("diff --git") :]
        problems = self.check(body_only)
        self.assertTrue(any("Upstream-PR" in problem for problem in problems))

    def test_paths_must_be_declared_in_touches(self):
        stat = self.stat(GOOD_PATCH, touches=["package.json"])
        problems = cp.check_target(self.target(), stat)
        self.assertTrue(any("not listed in upstream_increments.touches" in problem for problem in problems))

    def test_touches_must_match_the_diff(self):
        stat = self.stat(GOOD_PATCH, touches=[".github/workflows/ci.yml", "README.md"])
        problems = cp.check_target(self.target(), stat)
        self.assertTrue(any("does not change it" in problem for problem in problems))

    def test_repository_specific_strings_are_refused(self):
        leaky = GOOD_PATCH.replace(
            "+    runs-on: [self-hosted, linux, riscv64]",
            "+    run: echo forgestash-old.verify.oepkgs.net",
        )
        problems = self.check(leaky)
        self.assertTrue(any("forgestash" in problem for problem in problems))

    def test_the_registry_host_is_refused(self):
        leaky = GOOD_PATCH.replace(
            "+    runs-on: [self-hosted, linux, riscv64]",
            "+    run: npm publish --registry https://mirror.example.net/repository/npm-local/",
        )
        problems = self.check(leaky)
        self.assertTrue(any("registry host" in problem for problem in problems))

    def test_deleting_an_upstream_file_is_refused(self):
        deletion = GOOD_PATCH.replace(
            "--- a/.github/workflows/ci.yml\n+++ b/.github/workflows/ci.yml",
            "--- a/.github/workflows/ci.yml\n+++ /dev/null",
        )
        problems = self.check(deletion)
        self.assertTrue(any("deletes an upstream file" in problem for problem in problems))

    def test_a_binding_package_must_match_the_napi_target(self):
        stat = self.stat(GOOD_PATCH)
        stat["npm_publish"] = [
            {
                "role": "binding",
                "name": "@demo/binding-linux-riscv64-glibc",
                "version": "1.0.0",
                "dir": "out/binding",
                "os": "linux",
                "cpu": "riscv64",
                "libc": "glibc",
            },
            {
                "role": "main",
                "name": "demo",
                "version": "1.0.0",
                "dir": ".",
                "optional_dependencies": ["@demo/binding-linux-riscv64-glibc"],
            },
        ]
        problems = cp.check_target(self.target(), stat)
        # napi names the package after the triple: "...-linux-riscv64-gnu".
        self.assertTrue(any("does not end with '-riscv64-gnu'" in problem for problem in problems))

        stat["npm_publish"][0]["name"] = "@demo/binding-linux-riscv64-gnu"
        stat["npm_publish"][1]["optional_dependencies"] = ["@demo/binding-linux-riscv64-gnu"]
        problems = cp.check_target(self.target(), stat)
        self.assertTrue(any("does not add a riscv64gc-unknown-linux" in problem for problem in problems))

        patched = GOOD_PATCH.replace(
            "+    runs-on: [self-hosted, linux, riscv64]",
            '+    "riscv64gc-unknown-linux-gnu",',
        )
        self.patch.write_text(patched, encoding="utf-8")
        self.assertEqual(cp.check_target(self.target(), stat), [])

    def test_a_missing_patch_file_is_reported(self):
        stat = self.stat(GOOD_PATCH)
        self.patch.unlink()
        problems = cp.check_target(self.target(), stat)
        self.assertTrue(any("missing patch file" in problem for problem in problems))

    # --- platform_naming: upstream-tag (§11) ---------------------------------

    TAG_PATCH = """\
Upstream-PR: build and publish a linux-riscv64 payload
Upstream-Repo: https://github.com/example/demo
Upstream-Base: v1.0.0 (deadbeef)
Upstream-Files: cli/launcher.js

diff --git a/cli/launcher.js b/cli/launcher.js
--- a/cli/launcher.js
+++ b/cli/launcher.js
@@ -1,2 +1,3 @@
 const PLATFORMS = {
+  "riscv64gc-unknown-linux-musl": "linux-riscv64",
 };
"""

    def tag_stat(self, *, tag: str = "linux-riscv64", suffix: str = "-linux-riscv64") -> dict:
        stat = self.stat(self.TAG_PATCH, touches=["cli/launcher.js"])
        stat["platform_naming"] = "upstream-tag"
        stat["npm_publish"] = [
            {
                "role": "binding",
                "name": "demo",
                "version": f"1.0.0{suffix}",
                "tag": tag,
                "dir": "out/platform",
                "os": "linux",
                "cpu": "riscv64",
            },
            {"role": "main", "name": "demo", "version": "1.0.0", "dir": "out/wrapper"},
        ]
        return stat

    def test_a_tag_named_payload_needs_no_libc(self):
        # codex-style: the payload is a static binary, so npm must install it on every
        # libc; demanding a libc field would force a false ABI on it.
        stat = self.tag_stat()
        self.assertEqual(cp.check_target(self.target(), stat), [])

    def test_a_tag_named_payload_must_carry_its_tag_in_the_version(self):
        stat = self.tag_stat(suffix="-linux-x64")
        problems = cp.check_target(self.target(), stat)
        self.assertTrue(any("does not end with its tag" in problem for problem in problems))

    def test_the_increment_must_add_the_tagged_version(self):
        stat = self.tag_stat()
        self.patch.write_text(
            self.TAG_PATCH.replace('+  "riscv64gc-unknown-linux-musl": "linux-riscv64",',
                                   '+  "riscv64gc-unknown-linux-musl": "linux-arm64",'),
            encoding="utf-8",
        )
        problems = cp.check_target(self.target(), stat)
        self.assertTrue(
            any("does not mention the tag 'linux-riscv64'" in problem for problem in problems)
        )

    # --- the base each shape is checked against (I6) -------------------------

    def test_a_patch_without_a_base_is_refused(self):
        # Neither a git ref nor a tarball: there is nothing to check it against.
        headerless = GOOD_PATCH.replace("Upstream-Base: v1.0.0 (deadbeef)\n", "")
        problems = self.check(headerless)
        self.assertTrue(any("no base" in problem for problem in problems))

    def test_a_patch_cannot_name_two_bases(self):
        both = GOOD_PATCH.replace(
            "Upstream-Base: v1.0.0 (deadbeef)\n",
            "Upstream-Base: v1.0.0 (deadbeef)\n"
            "Upstream-Base-Tarball: https://registry.npmjs.org/demo/-/demo-1.0.0.tgz\n",
        )
        problems = self.check(both)
        self.assertTrue(any("both a git base and a tarball base" in problem for problem in problems))

    def test_a_tarball_base_must_be_pinned_by_digest(self):
        base = GOOD_PATCH.replace(
            "Upstream-Base: v1.0.0 (deadbeef)\n",
            "Upstream-Base-Tarball: https://registry.npmjs.org/demo/-/demo-1.0.0.tgz\n",
        )
        problems = self.check(base)
        self.assertTrue(any("needs 'Upstream-Base-Integrity:'" in problem for problem in problems))

        bad = base.replace(
            "Upstream-Files: .github/workflows/ci.yml\n",
            "Upstream-Files: .github/workflows/ci.yml\nUpstream-Base-Integrity: md5-abc\n",
        )
        problems = self.check(bad)
        self.assertTrue(any("subresource-integrity" in problem for problem in problems))

    def test_the_base_in_the_header_decides_the_shape(self):
        # The shape is read from the file, never declared twice: a tarball base is a
        # wrapper shim, a git ref is an upstream patch, and no patch at all is a fork
        # build whose artifact the recipe pins in `source:`.
        git_header = {
            "Upstream-Base": "v1.0.0 (deadbeef)",
            "Upstream-Files": ".github/workflows/ci.yml",
        }
        tarball_header = {
            "Upstream-Base-Tarball": "https://registry.npmjs.org/demo/-/demo-1.0.0.tgz",
            "Upstream-Base-Integrity": "sha512-" + "A" * 64,
            "Upstream-Files": "package/install.js, package/package.json",
        }
        entry = {"patch": "upstream/riscv64.patch", "touches": ["package/package.json"]}
        self.assertEqual(
            rl.increment_shape_of({}, entry, git_header), rl.INCREMENT_UPSTREAM_PATCH
        )
        self.assertEqual(
            rl.increment_shape_of({}, entry, tarball_header), rl.INCREMENT_WRAPPER_SHIM
        )
        self.assertEqual(rl.increment_files(entry, tarball_header), ["package/package.json"])
        fork = {"pr": "built from the fork's release", "pr_state": "none"}
        self.assertEqual(rl.increment_shape_of({}, fork, None), rl.INCREMENT_FORK_BUILD)
        self.assertEqual(rl.increment_files(fork, None), [])

    # --- patches/ keeps build fixes only, and says so (§11.1) ----------------

    def build_patch(self, text: str) -> list[str]:
        (self.recipe / "patches").mkdir(exist_ok=True)
        (self.recipe / "patches" / "0002-build.patch").write_text(text, encoding="utf-8")
        return cp.check_target(self.target(), self.stat(GOOD_PATCH))

    BUILD_DIFF = """\
diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml
--- a/.github/workflows/ci.yml
+++ b/.github/workflows/ci.yml
@@ -1,2 +1,3 @@
 name: CI
+  rustflags: --target=riscv64gc-unknown-linux-gnu
"""

    def test_a_build_patch_without_a_header_is_refused(self):
        problems = self.build_patch(self.BUILD_DIFF)
        self.assertTrue(any("no 'Build-Patch:' header" in problem for problem in problems))

    def test_a_build_only_patch_is_accepted(self):
        problems = self.build_patch("Build-Patch: build-only\n\n" + self.BUILD_DIFF)
        self.assertEqual(problems, [])

    def test_a_build_patch_naming_an_undeclared_increment_is_refused(self):
        problems = self.build_patch(
            "Build-Patch: increment upstream/0009-absent.patch\n\n" + self.BUILD_DIFF
        )
        self.assertTrue(any("upstream_increments does not declare" in problem for problem in problems))

    def test_a_build_patch_must_be_derivable_from_the_increment(self):
        stat = self.stat(GOOD_PATCH)
        stat["upstream_increments"][0]["applies_as"] = {
            ".github/workflows/other.yml": "out/other.yml"
        }
        (self.recipe / "patches").mkdir(exist_ok=True)
        (self.recipe / "patches" / "0002-build.patch").write_text(
            "Build-Patch: increment upstream/riscv64.patch\n\n" + self.BUILD_DIFF,
            encoding="utf-8",
        )
        problems = cp.check_target(self.target(), stat)
        self.assertTrue(any("has no applies_as mapping" in problem for problem in problems))

        stat["upstream_increments"][0]["applies_as"] = {
            ".github/workflows/ci.yml": "out/ci.yml"
        }
        self.assertEqual(cp.check_target(self.target(), stat), [])

    def test_platform_naming_must_be_one_of_the_two_values(self):
        stat = self.stat(GOOD_PATCH)
        stat["platform_naming"] = "socket-naming"
        problems = rl.validate_stat(self.target(), stat)
        self.assertTrue(any("platform_naming" in problem for problem in problems))


if __name__ == "__main__":
    unittest.main()
