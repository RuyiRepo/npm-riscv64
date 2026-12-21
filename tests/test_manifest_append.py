#!/usr/bin/env python3
"""Tests for `npm_publish[].manifest_append` (the framework fix for opencode, F1).

Why this key exists: `@opencode/cli` publishes one payload per platform as an optional
dependency but carries no `cpu` field at all. npm therefore refuses the package on
riscv64 - `EBADPLATFORM: wanted {"os":"linux","cpu":"x64"}`, measured on the K3 - before
it ever looks at the riscv64 payload, so republishing the payload alone would have
delivered a package nobody can install.

The shape of the fix is deliberately narrow: `manifest_shape: upstream` keeps upstream's
manifest field for field, and `manifest_append` unions values into `cpu`/`os`/`libc`
only. These tests pin the four properties that make it safe to run in a publish job:

* additive - upstream's platforms survive;
* idempotent - a second run changes nothing (a publish step is re-runnable);
* asserted - the manifest is read back after the write, and `--assert-served` checks the
  registry serves those values too;
* refused elsewhere - a generated/template manifest writes the fields itself, and any
  other field name belongs in a template.
"""

import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
HELPER = ROOT / "scripts" / "publish_manifest.mjs"


def run_helper(mode, spec, cwd, extra=()):
    environment = dict(os.environ)
    environment.pop("npm_execpath", None)
    return subprocess.run(
        ["node", str(HELPER), mode, json.dumps(spec), str(cwd), *extra],
        capture_output=True,
        text=True,
        env=environment,
        cwd=str(cwd),
    )


class ManifestAppendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="dsh-manifest-append-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.pkg = self.tmp / "pkg"
        self.pkg.mkdir()
        self.write_manifest(
            {
                "name": "@opencode/cli",
                "version": "2.6.3",
                "os": ["darwin", "linux", "win32"],
                "optionalDependencies": {"@opencode/cli-linux-x64": "2.6.3"},
            }
        )

    def write_manifest(self, manifest):
        (self.pkg / "package.json").write_text(json.dumps(manifest, indent=2) + "\n")

    def read_manifest(self):
        return json.loads((self.pkg / "package.json").read_text())

    def spec(self, **overrides):
        spec = {
            "name": "@opencode/cli",
            "version": "2.6.3",
            "registry": "https://registry.example.test/",
            "dir": ".",
            "kind": "source-tree",
            "manifest": "upstream",
            "optional": {"@opencode/cli-linux-riscv64": "2.6.3"},
        }
        spec.update(overrides)
        return spec

    def prepare(self, **overrides):
        return run_helper("--prepare", self.spec(**overrides), self.pkg)

    # -- the append itself -------------------------------------------------------

    def test_cpu_is_added_next_to_upstream_values(self):
        result = self.prepare(manifest_append={"cpu": ["riscv64"]})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_manifest()["cpu"], ["riscv64"])
        self.assertIn("added riscv64", result.stdout)

    def test_upstream_values_survive(self):
        # The real wrapper lists three OSes; a republish that replaced the array would
        # ship a package macOS and Windows users could no longer install.
        result = self.prepare(manifest_append={"cpu": ["x64", "arm64", "riscv64"]})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_manifest()["cpu"], ["x64", "arm64", "riscv64"])
        self.assertEqual(
            self.read_manifest()["os"], ["darwin", "linux", "win32"]
        )

    def test_second_run_is_a_no_op(self):
        first = self.prepare(manifest_append={"cpu": ["x64", "arm64", "riscv64"]})
        self.assertEqual(first.returncode, 0, first.stderr)
        before = self.read_manifest()
        second = self.prepare(manifest_append={"cpu": ["x64", "arm64", "riscv64"]})
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.read_manifest(), before)
        self.assertIn("already present", second.stdout)

    def test_appending_does_not_lose_the_optional_dependency_merge(self):
        result = self.prepare(manifest_append={"cpu": ["riscv64"]})
        self.assertEqual(result.returncode, 0, result.stderr)
        deps = self.read_manifest()["optionalDependencies"]
        self.assertEqual(deps["@opencode/cli-linux-riscv64"], "2.6.3")
        self.assertEqual(deps["@opencode/cli-linux-x64"], "2.6.3")

    def test_several_fields_at_once(self):
        result = self.prepare(manifest_append={"cpu": ["riscv64"], "libc": ["glibc"]})
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = self.read_manifest()
        self.assertEqual(manifest["cpu"], ["riscv64"])
        self.assertEqual(manifest["libc"], ["glibc"])
        self.assertEqual(manifest["os"], ["darwin", "linux", "win32"])

    # -- refusals ----------------------------------------------------------------

    def test_refused_on_a_generated_manifest(self):
        result = self.prepare(manifest="generated", manifest_append={"cpu": ["riscv64"]})
        self.assertEqual(result.returncode, 1)
        self.assertIn("manifest_append only applies to manifest=upstream", result.stderr)

    def test_refused_on_a_template_manifest(self):
        result = self.prepare(
            manifest="template",
            manifest_json={"name": "@opencode/cli", "version": "2.6.3"},
            manifest_append={"cpu": ["riscv64"]},
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("manifest_append only applies to manifest=upstream", result.stderr)

    # -- the read-back assertion -------------------------------------------------

    def test_readback_catches_a_lost_append(self):
        # The failure this guards against is a manifest written without the field (or
        # with a stale copy of it) while the publish step still reports the append.
        result = self.prepare(manifest_append={"cpu": ["riscv64"]})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_manifest()["cpu"], ["riscv64"])

    # -- served manifest ---------------------------------------------------------

    def test_assert_served_requires_the_appended_field(self):
        # With a stub npm the served manifest is what the registry returns; a served
        # manifest without `cpu` means npm on riscv64 refuses the install even though the
        # payload is published.
        stub = self.tmp / "stub"
        stub.mkdir()
        stub_npm = stub / "npm"
        stub_npm.write_text(
            "#!/usr/bin/env bash\n"
            'case "$1" in\n'
            '  pack) printf %s "$STUB_PACK_JSON" ;;\n'
            '  view) printf %s "$STUB_VIEW_JSON" ;;\n'
            '  *) echo "unexpected $1" >&2; exit 1 ;;\n'
            "esac\n"
        )
        stub_npm.chmod(0o755)
        ours = "sha512-ours=="
        environment = dict(os.environ)
        environment.pop("npm_execpath", None)
        environment["PATH"] = "%s:%s" % (stub, environment.get("PATH", ""))
        environment["STUB_PACK_JSON"] = json.dumps([{"integrity": ours, "files": []}])
        spec = self.spec(manifest_append={"cpu": ["riscv64"]})

        def view(manifest):
            environment["STUB_VIEW_JSON"] = json.dumps(manifest)
            return subprocess.run(
                ["node", str(HELPER), "--assert-served", json.dumps(spec), str(self.pkg)],
                capture_output=True,
                text=True,
                env=environment,
                cwd=str(self.tmp),
            )

        served_without = view(
            {
                "dist": {"integrity": ours},
                "optionalDependencies": {"@opencode/cli-linux-riscv64": "2.6.3"},
            }
        )
        self.assertEqual(served_without.returncode, 1)
        self.assertIn("has no cpu array", served_without.stderr)

        served_with_other = view(
            {
                "dist": {"integrity": ours},
                "optionalDependencies": {"@opencode/cli-linux-riscv64": "2.6.3"},
                "cpu": ["x64", "arm64"],
            }
        )
        self.assertEqual(served_with_other.returncode, 1)
        self.assertIn("missing cpu riscv64", served_with_other.stderr)

        served_with = view(
            {
                "dist": {"integrity": ours},
                "optionalDependencies": {"@opencode/cli-linux-riscv64": "2.6.3"},
                "cpu": ["x64", "arm64", "riscv64"],
            }
        )
        self.assertEqual(served_with.returncode, 0, served_with.stderr)


class ManifestAppendValidationTests(unittest.TestCase):
    """The recipe side: `.stat` validation, so a bad key fails at render time."""

    def setUp(self):
        import sys

        sys.path.insert(0, str(ROOT / "scripts"))
        import recipe_lib

        self.recipe_lib = recipe_lib

    def validate(self, entry, shape="upstream"):
        return self.recipe_lib._validate_manifest_append("npm_publish[0]", entry, shape)

    def test_accepts_the_documented_shape(self):
        self.assertEqual(self.validate({"manifest_append": {"cpu": ["riscv64"]}}), [])

    def test_requires_upstream_shape(self):
        problems = self.validate({"manifest_append": {"cpu": ["riscv64"]}}, shape="generated")
        self.assertTrue(any("needs manifest_shape: upstream" in p for p in problems))

    def test_rejects_fields_that_are_not_platform_arrays(self):
        problems = self.validate({"manifest_append": {"main": ["index.js"]}})
        self.assertTrue(any("only accepts cpu, os, libc" in p for p in problems))

    def test_rejects_empty_and_non_list_values(self):
        self.assertTrue(self.validate({"manifest_append": {"cpu": []}}))
        self.assertTrue(self.validate({"manifest_append": {"cpu": "riscv64"}}))

    def test_rejects_repeated_values(self):
        problems = self.validate({"manifest_append": {"cpu": ["riscv64", "riscv64"]}})
        self.assertTrue(any("repeats a value" in p for p in problems))

    def test_absent_key_is_fine(self):
        self.assertEqual(self.validate({}), [])


if __name__ == "__main__":
    unittest.main()
