"""Renderer tests (L0: static/unit level).

The fixtures are built in a temporary directory instead of being committed:
each test states the recipe it needs, which keeps intent visible and avoids a
second copy of the recipe format drifting away from docs/recipe-spec.md.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import unittest
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import mirrors as mo  # noqa: E402
import recipe_lib as rl  # noqa: E402
import render  # noqa: E402

REAL_TEMPLATE = REPO_ROOT / ".github/templates/action.template.yml"

STAT_TEMPLATE = """\
upstream:
  repo: https://github.com/example/demo
  ref: v{ver}

artifacts:
  path: build/Release/*.node

npm_publish:
  - role: main
    name: "{name}"
    version: {ver}
    dir: .
    generate_manifest: true
"""


#: The real wiring file. A miniature repository is still a repository: the renderer
#: reads mirrors.yml for the npm addresses it hands to containers, and inventing one
#: in each fixture would let the real file rot unnoticed.
MIRRORS = (REPO_ROOT / "mirrors.yml").read_text(encoding="utf-8")


class TempRepo:
    """Helper that materialises a small recipe tree on disk."""

    def __init__(self, root: Path):
        self.root = root
        self.packages = root / "packages"
        (root / "mirrors.yml").write_text(MIRRORS, encoding="utf-8")

    def _write(self, relative: str, content: str) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(content).lstrip("\n"), encoding="utf-8")
        return path

    def add_recipe(
        self,
        pkg: str,
        ver: str,
        *,
        stat: str | None = None,
        build: str | None = "echo build",
        test: str | None = "echo test",
        patches: dict[str, str] | None = None,
        disable: list[str] | None = None,
        common_build: str | None = None,
        common_patches: dict[str, str] | None = None,
    ) -> Path:
        pkg_dir = self.packages.joinpath(*pkg.split("/"))
        recipe = pkg_dir / ver
        recipe.mkdir(parents=True, exist_ok=True)
        if stat is not False:
            (recipe / rl.STAT_FILE).write_text(
                textwrap.dedent(stat or STAT_TEMPLATE.format(ver=ver, name=f"@demo/{pkg.split('/')[-1]}")),
                encoding="utf-8",
            )
        if build is not None:
            (recipe / "commands").mkdir(exist_ok=True)
            (recipe / "commands" / "build").write_text(build + "\n", encoding="utf-8")
        if test is not None:
            (recipe / "commands").mkdir(exist_ok=True)
            (recipe / "commands" / "test").write_text(test + "\n", encoding="utf-8")
        for name, content in (patches or {}).items():
            (recipe / "patches").mkdir(exist_ok=True)
            (recipe / "patches" / name).write_text(content, encoding="utf-8")
        if disable is not None:
            (recipe / "patches").mkdir(exist_ok=True)
            (recipe / "patches" / rl.DISABLE_FILE).write_text(
                "\n".join(disable) + "\n", encoding="utf-8"
            )

        common = pkg_dir / rl.COMMON_DIR
        if common_build is not None:
            (common / "commands").mkdir(parents=True, exist_ok=True)
            (common / "commands" / "build").write_text(common_build + "\n", encoding="utf-8")
        for name, content in (common_patches or {}).items():
            (common / "patches").mkdir(parents=True, exist_ok=True)
            (common / "patches" / name).write_text(content, encoding="utf-8")
        return recipe


class EngineTests(unittest.TestCase):
    def test_multiline_values_are_reindented(self):
        template = "run: |\n  {{script}}\n"
        rendered, missing, _ = render.substitute(template, {"script": "line1\nline2\nline3"})
        self.assertEqual(rendered, "run: |\n  line1\n  line2\n  line3\n")
        self.assertEqual(missing, set())

    def test_blank_lines_in_value_are_not_indented(self):
        rendered, _, _ = render.substitute("a: |\n  {{v}}\n", {"v": "one\n\ntwo"})
        self.assertEqual(rendered, "a: |\n  one\n\n  two\n")

    def test_unresolved_placeholder_fails(self):
        with self.assertRaises(render.RenderError):
            render.render_template("x: {{nope}}\n", {})

    def test_conditionals_if_and_unless(self):
        template = textwrap.dedent(
            """\
            keep-me
            {{#if flag}}
            if-body
            {{/if}}
            {{#unless flag}}
            unless-body
            {{/unless}}
            """
        )
        on = render.apply_conditionals(template, {"flag": True})
        self.assertIn("if-body", on)
        self.assertNotIn("unless-body", on)
        off = render.apply_conditionals(template, {"flag": False})
        self.assertNotIn("if-body", off)
        self.assertIn("unless-body", off)

    def test_nested_conditionals(self):
        template = "{{#if a}}\nA\n{{#if b}}\nB\n{{/if}}\n{{/if}}\n"
        self.assertEqual(render.apply_conditionals(template, {"a": True, "b": False}).count("B"), 0)
        self.assertEqual(render.apply_conditionals(template, {"a": True, "b": True}).count("B"), 1)
        self.assertEqual(render.apply_conditionals(template, {"a": False, "b": True}).count("B"), 0)

    def test_unclosed_conditional_fails(self):
        with self.assertRaises(render.RenderError):
            render.apply_conditionals("{{#if a}}\n", {"a": True})

    def test_mismatched_close_fails(self):
        with self.assertRaises(render.RenderError):
            render.apply_conditionals("{{#if a}}\n{{/unless}}\n", {"a": True})

    def test_conditional_on_unknown_variable_fails(self):
        with self.assertRaises(render.RenderError):
            render.apply_conditionals("{{#if missing}}\n{{/if}}\n", {})

    def test_repeated_blank_lines_are_collapsed(self):
        rendered = render.render_template("a:\n\n\n\nb:\n", {})
        self.assertEqual(rendered, "a:\n\nb:\n")


class RecipeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = TempRepo(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def render(self, pkg, ver, overrides=None, template=None, **extra):
        return render.render_target(
            self.repo.packages,
            pkg,
            ver,
            Path(template or REAL_TEMPLATE),
            overrides or {},
            **extra,
        )

    # ----------------------------------------------------------------------
    # ABI variants (D43): one recipe, one action per ABI, no cross-ABI guessing
    # ----------------------------------------------------------------------

    def two_variant_stat(self, ver: str = "1.2.3") -> str:
        return textwrap.dedent(
            f"""\
            upstream:
              repo: https://github.com/example/demo
              ref: v{ver}
            variants: [glibc, musl]
            artifacts:
              glibc: prebuilds/linux-riscv64/*.glibc.node
              musl: prebuilds/linux-riscv64/*.musl.node
            npm_publish:
              - role: main
                name: "@demo/demo"
                version: {ver}
                dir: .
                generate_manifest: true
            """
        )

    def test_the_test_image_follows_the_variant(self):
        # A musl artifact has to be tested where its loader lives; the pair is fixed
        # here, and asserted once more on the host before anything is built.
        self.repo.add_recipe("demo", "1.2.3", stat=self.two_variant_stat())
        glibc, _ = self.render("demo", "1.2.3", variant="glibc")
        musl, _ = self.render("demo", "1.2.3", variant="musl")
        glibc_action = yaml.safe_load(glibc)
        musl_action = yaml.safe_load(musl)
        glibc_prepare = glibc_action["runs"]["steps"][0]["run"]
        musl_prepare = musl_action["runs"]["steps"][0]["run"]
        self.assertIn('test_image="${RISCV_TEST_IMAGE:-${RISCV_IMAGE:-npm-riscv64/toolchain:riscv64}}"', glibc_prepare)
        self.assertIn('test_image="${RISCV_TEST_IMAGE:-${RISCV_IMAGE:-npm-riscv64/toolchain:musl}}"', musl_prepare)

    def test_every_container_run_is_told_which_abi_it_builds(self):
        self.repo.add_recipe("demo", "1.2.3", stat=self.two_variant_stat())
        rendered, _ = self.render("demo", "1.2.3", variant="musl")
        action = yaml.safe_load(rendered)
        runs = [
            step
            for step in action["runs"]["steps"]
            if step.get("name") in ("fetch upstream source", "apply patches", "build", "test")
        ]
        # A recipe without patches renders three container steps; the point is that
        # every one of them carries the ABI, not the count.
        self.assertEqual(len(runs), 3)
        for step in runs:
            self.assertIn("-e RISCV_VARIANT=musl -e RISCV_LIBC=musl", step["run"])

    def test_the_host_asserts_the_runtime_libc(self):
        # Not a warning: a mismatch is exactly the "green while wrong" case the plan
        # forbids, so it fails the job.
        self.repo.add_recipe("demo", "1.2.3", stat=self.two_variant_stat())
        rendered, _ = self.render("demo", "1.2.3", variant="musl")
        action = yaml.safe_load(rendered)
        prepare = action["runs"]["steps"][0]["run"]
        self.assertIn("libc_of_image", prepare)
        self.assertIn('if [ "$test_libc" != "musl" ]; then', prepare)
        body = prepare.split('if [ "$test_libc"')[1].split("\nfi\n")[0]
        self.assertTrue(any(line.strip() == "exit 1" for line in body.splitlines()), body)

    def test_rendering_an_undeclared_variant_is_refused(self):
        self.repo.add_recipe("demo", "1.2.3", stat=self.two_variant_stat())
        with self.assertRaises(render.RenderError) as caught:
            self.render("demo", "1.2.3", variant="uclibc")
        self.assertIn("only runs declared ABIs", str(caught.exception))

    def test_the_default_variant_is_the_first_declared_one(self):
        self.repo.add_recipe("demo", "1.2.3", stat=self.two_variant_stat())
        rendered, _ = self.render("demo", "1.2.3")
        self.assertIn("-e RISCV_VARIANT=glibc -e RISCV_LIBC=glibc", rendered)

    def test_a_musl_only_recipe_renders_musl_by_default(self):
        stat = self.two_variant_stat().replace("variants: [glibc, musl]", "variants: [musl]")
        stat = stat.replace("  glibc: prebuilds/linux-riscv64/*.glibc.node\n", "")
        self.repo.add_recipe("demo", "1.2.3", stat=stat)
        rendered, _ = self.render("demo", "1.2.3")
        self.assertIn("-e RISCV_VARIANT=musl -e RISCV_LIBC=musl", rendered)

    def test_reuse_guard_skips_fetch_patch_and_build_only(self):
        # A cached tree means the workspace already holds the source and artifact,
        # so exactly the three producing steps are guarded; test must still run
        # against a restored artifact (D16).
        self.repo.add_recipe("demo", "1.0.0", patches={"fix.patch": "diff\n"})
        rendered, _ = self.render("demo", "1.0.0")
        action = yaml.safe_load(rendered)
        steps = {step.get("name"): step for step in action["runs"]["steps"]}
        for name in ("fetch upstream source", "apply patches", "build"):
            self.assertEqual(
                steps[name].get("if"),
                "inputs.reuse != 'true'",
                f"{name} must be skipped when the tree came from the cache",
            )
        # The test step is the one that must NOT be skipped on a cache hit, but it is
        # skipped when the run only re-delivers a cached tree (publish_only).
        self.assertEqual(steps["test"].get("if"), "inputs.publish_only != 'true'")
        self.assertEqual(steps["publish"].get("if"), "inputs.publish == 'true'")
        self.assertEqual(action["inputs"]["reuse"].get("default"), "false")
        self.assertEqual(action["inputs"]["publish_only"].get("default"), "false")

    def test_a_recipe_supplied_patch_step_is_rendered_and_run(self):
        # The step's existence used to be decided by patches/ and derived increments alone, so
        # a recipe that brought its own commands/patch rendered the script and then never ran
        # it: no error, and the build went ahead on unpatched sources.
        recipe = self.repo.add_recipe("demo", "1.0.0")
        (recipe / "commands").mkdir(exist_ok=True)
        (recipe / "commands" / "patch").write_text("echo own-patch-step\n", encoding="utf-8")
        rendered, scripts = self.render("demo", "1.0.0")
        action = yaml.safe_load(rendered)
        names = [step.get("name") for step in action["runs"]["steps"]]
        self.assertIn("apply patches", names)
        self.assertIn("own-patch-step", scripts["patch"])

    def test_publish_only_refuses_to_run_without_a_cached_tree(self):
        # Publishing a workspace that was never restored would ship a wrong package,
        # so the combination fails loudly instead of publishing whatever is there.
        self.repo.add_recipe("demo", "1.0.0")
        rendered, _ = self.render("demo", "1.0.0")
        action = yaml.safe_load(rendered)
        steps = {step.get("name"): step for step in action["runs"]["steps"]}
        guard = steps["require the cached tree for publish-only"]
        self.assertEqual(
            guard.get("if"),
            "inputs.publish == 'true' && inputs.publish_only == 'true' && inputs.reuse != 'true'",
        )
        steps_before_publish = [
            step.get("name") for step in action["runs"]["steps"]
        ]
        self.assertLess(
            steps_before_publish.index("require the cached tree for publish-only"),
            steps_before_publish.index("publish"),
        )

    def test_scoped_slug_and_artifact_name(self):
        self.repo.add_recipe("@demo/pkg", "1.2.3")
        target = rl.find_target(self.repo.packages, "@demo/pkg", "1.2.3")
        self.assertEqual(target.slug_pkg, "demo-pkg")
        self.assertEqual(target.artifact_name, "demo-pkg-1.2.3-riscv64-glibc")

    def test_render_produces_valid_composite_action(self):
        self.repo.add_recipe("@demo/pkg", "1.0.0")
        rendered, scripts = self.render("@demo/pkg", "1.0.0")
        import yaml

        data = yaml.safe_load(rendered)
        self.assertEqual(data["runs"]["using"], "composite")
        names = [step.get("name") for step in data["runs"]["steps"]]
        self.assertIn("build", names)
        self.assertIn("test", names)
        self.assertIn("publish", names)
        # no patches in this recipe -> the patch step must be gone, not empty
        self.assertNotIn("apply patches", names)
        self.assertNotIn("patch", scripts)
        self.assertEqual(sorted(scripts), ["build", "fetch", "publish", "test"])

    def test_required_snippet_missing_is_rejected(self):
        self.repo.add_recipe("@demo/pkg", "1.0.0", test=None)
        with self.assertRaises(render.RenderError) as ctx:
            self.render("@demo/pkg", "1.0.0")
        self.assertIn("required command snippet 'test'", str(ctx.exception))

    def test_missing_stat_is_rejected(self):
        self.repo.add_recipe("@demo/pkg", "1.0.0", stat=False)
        with self.assertRaises(rl.RecipeError):
            self.render("@demo/pkg", "1.0.0")

    def test_source_route_requires_sha256(self):
        stat = STAT_TEMPLATE.format(ver="1.0.0", name="@demo/pkg") + textwrap.dedent(
            """\
            source:
              url: https://example.com/demo-1.0.0.tar.gz
            """
        )
        self.repo.add_recipe("@demo/pkg", "1.0.0", stat=stat)
        with self.assertRaises(render.RenderError) as ctx:
            self.render("@demo/pkg", "1.0.0")
        self.assertIn("source.sha256 is required", str(ctx.exception))

    def test_mutable_ref_is_rejected(self):
        stat = STAT_TEMPLATE.format(ver="1.0.0", name="@demo/pkg").replace("v1.0.0", "main")
        self.repo.add_recipe("@demo/pkg", "1.0.0", stat=stat)
        with self.assertRaises(render.RenderError) as ctx:
            self.render("@demo/pkg", "1.0.0")
        self.assertIn("mutable reference", str(ctx.exception))

    def test_unknown_snippet_name_is_rejected(self):
        recipe = self.repo.add_recipe("@demo/pkg", "1.0.0")
        (recipe / "commands" / "biuld").write_text("echo typo\n", encoding="utf-8")
        with self.assertRaises(render.RenderError) as ctx:
            self.render("@demo/pkg", "1.0.0")
        self.assertIn("unknown command snippet 'biuld'", str(ctx.exception))

    # ---------------------------------------------------------- toolchain kind
    def _cross_stat(self, ver="1.0.0"):
        return STAT_TEMPLATE.format(ver=ver, name="@demo/pkg") + "toolchain: cross\n"

    def test_native_is_the_default_toolchain(self):
        self.repo.add_recipe("@demo/pkg", "1.0.0")
        rendered, _ = self.render("@demo/pkg", "1.0.0")
        action = yaml.safe_load(rendered)
        steps = {step.get("name"): step["run"] for step in action["runs"]["steps"]}
        # Everything runs on riscv64, and nothing mentions the cross toolchain.
        for name in ("fetch upstream source", "build", "test"):
            self.assertIn("--platform linux/riscv64", steps[name], name)
            self.assertIn("npm-riscv64/toolchain:riscv64", steps[name], name)
        # No *executed* amd64 platform anywhere (a comment may name it).
        self.assertNotIn("--platform linux/amd64", rendered)
        self.assertNotIn('pull_image "linux/amd64"', rendered)
        self.assertNotIn("riscv64-linux-gnu-gcc", rendered)
        # Both images of a native recipe are the riscv64 one, pulled by platform.
        self.assertIn('pull_image "linux/riscv64" "$image"', steps["prepare toolchain"])
        self.assertIn('pull_image "linux/riscv64" "$test_image"', steps["prepare toolchain"])
        self.assertNotIn("RISCV_TARGET", rendered)

    def test_cross_recipe_builds_on_amd64_and_tests_on_riscv64(self):
        self.repo.add_recipe("@demo/pkg", "1.0.0", stat=self._cross_stat())
        rendered, _ = self.render("@demo/pkg", "1.0.0")
        action = yaml.safe_load(rendered)
        steps = {step.get("name"): step["run"] for step in action["runs"]["steps"]}
        # The producing steps run on the host architecture with the cross toolchain,
        # and the target triple is handed to the recipe.
        for name in ("fetch upstream source", "build"):
            self.assertIn("--platform linux/amd64", steps[name], name)
            self.assertIn("npm-riscv64/toolchain:cross", steps[name], name)
        self.assertIn("-e RISCV_TARGET=riscv64gc-unknown-linux-gnu", steps["build"])
        # The test step still runs on riscv64, on the native image.
        self.assertIn("--platform linux/riscv64", steps["test"])
        self.assertIn(
            'image="${RISCV_TEST_IMAGE:-${RISCV_IMAGE:-npm-riscv64/toolchain:riscv64}}"',
            steps["test"],
        )
        # The prepare step proves the cross toolchain works before anything else runs.
        self.assertIn("riscv64-linux-gnu-gcc --version", steps["prepare toolchain"])
        self.assertIn("docker/riscv64-cross.Dockerfile", steps["prepare toolchain"])
        # Each published image is single-platform, so a pull that does not name the
        # platform fails on the runner with "no matching manifest for linux/amd64".
        self.assertIn('pull_image "linux/amd64" "$image"', steps["prepare toolchain"])
        self.assertIn('pull_image "linux/riscv64" "$test_image"', steps["prepare toolchain"])

    def test_cross_patch_step_runs_on_the_build_platform(self):
        # Patches are applied with git inside the build container; they are not
        # riscv64-specific, so they belong to the build side of the cross split.
        self.repo.add_recipe("@demo/pkg", "1.0.0", stat=self._cross_stat(), patches={"fix.patch": "diff\n"})
        rendered, _ = self.render("@demo/pkg", "1.0.0")
        action = yaml.safe_load(rendered)
        steps = {step.get("name"): step["run"] for step in action["runs"]["steps"]}
        self.assertIn("--platform linux/amd64", steps["apply patches"])

    def test_unknown_toolchain_is_rejected(self):
        self.repo.add_recipe(
            "@demo/pkg",
            "1.0.0",
            stat=STAT_TEMPLATE.format(ver="1.0.0", name="@demo/pkg") + "toolchain: zig\n",
        )
        with self.assertRaises(render.RenderError) as ctx:
            self.render("@demo/pkg", "1.0.0")
        self.assertIn("toolchain 'zig' is not supported", str(ctx.exception))

    def test_version_snippet_overrides_common(self):
        self.repo.add_recipe(
            "@demo/pkg",
            "1.0.0",
            build="echo version-build",
            common_build="echo common-build",
        )
        _, scripts = self.render("@demo/pkg", "1.0.0")
        self.assertIn("version-build", scripts["build"])
        self.assertNotIn("common-build", scripts["build"])

    def test_version_inherits_common_snippet(self):
        self.repo.add_recipe(
            "@demo/pkg", "1.0.0", build=None, common_build="echo common-build"
        )
        _, scripts = self.render("@demo/pkg", "1.0.0")
        self.assertIn("common-build", scripts["build"])

    def test_patch_order_common_first_then_version(self):
        self.repo.add_recipe(
            "@demo/pkg",
            "1.0.0",
            patches={"0002-version.patch": "version patch\n"},
            common_patches={"0001-common.patch": "common patch\n"},
        )
        _, scripts = self.render("@demo/pkg", "1.0.0")
        body = scripts["patch"]
        self.assertLess(body.index("0001-common.patch"), body.index("0002-version.patch"))

    def test_disable_removes_common_patch(self):
        self.repo.add_recipe(
            "@demo/pkg",
            "1.0.0",
            patches={"0002-version.patch": "version patch\n"},
            common_patches={"0001-common.patch": "common patch\n"},
            disable=["0001-common.patch"],
        )
        _, scripts = self.render("@demo/pkg", "1.0.0")
        self.assertNotIn("0001-common.patch", scripts["patch"])
        self.assertIn("0002-version.patch", scripts["patch"])

    def test_dotfiles_are_not_patches(self):
        recipe = self.repo.add_recipe("@demo/pkg", "1.0.0", patches={"0001-a.patch": "a\n"})
        (recipe / "patches" / ".keep").write_text("", encoding="utf-8")
        _, scripts = self.render("@demo/pkg", "1.0.0")
        self.assertNotIn(".keep", scripts["patch"])

    def test_unquoted_scoped_name_is_caught(self):
        self.repo.add_recipe("@demo/pkg", "1.0.0")
        template = Path(self.tmp.name) / "bad-template.yml"
        template.write_text(
            "name: {{pkg.name}}\ndescription: x\nruns:\n  using: composite\n"
            "  steps:\n    - name: fetch\n      shell: bash\n      run: |\n        true\n"
            "    - name: build\n      shell: bash\n      run: |\n        true\n"
            "    - name: test\n      shell: bash\n      run: |\n        true\n"
            "    - name: publish\n      shell: bash\n      run: |\n        true\n",
            encoding="utf-8",
        )
        # `@demo/...` at the start of a scalar is not valid YAML: the quote rule
        # documented in docs/recipe-spec.md is enforced, not assumed.
        with self.assertRaises(render.RenderError) as ctx:
            self.render("@demo/pkg", "1.0.0", template=template)
        self.assertIn("not valid YAML", str(ctx.exception))

    def test_override_replaces_registry(self):
        self.repo.add_recipe("@demo/pkg", "1.0.0")
        _, scripts = self.render(
            "@demo/pkg",
            "1.0.0",
            overrides={"npm_publish.0.registry": "http://127.0.0.1:4873"},
        )
        self.assertIn("http://127.0.0.1:4873", scripts["publish"])

    def test_fetch_chain_covers_only_configured_routes(self):
        self.repo.add_recipe("@demo/pkg", "1.0.0")
        _, scripts = self.render("@demo/pkg", "1.0.0")
        fetch = scripts["fetch"]
        self.assertIn("route upstream", fetch)
        self.assertIn("not configured", fetch)  # source/npm stubs still present
        self.assertIn("fetch_upstream", fetch)

    def test_publish_order_puts_binary_first(self):
        stat = textwrap.dedent(
            """\
            upstream:
              repo: https://github.com/example/demo
              ref: v1.0.0

            artifacts:
              path: build/Release/*.node

            npm_publish:
              - role: main
                name: "@demo/main"
                version: 1.0.0
                dir: .
                requires: ["@demo/binding-linux-riscv64-gnu"]
                generate_manifest: true
              - role: binary
                name: "@demo/binding-linux-riscv64-gnu"
                version: 1.0.0
                dir: prebuilds-package
                os: linux
                cpu: riscv64
                generate_manifest: true
            """
        )
        self.repo.add_recipe("@demo/pkg", "1.0.0", stat=stat)
        _, scripts = self.render("@demo/pkg", "1.0.0")
        publish = scripts["publish"]
        self.assertLess(
            publish.index("@demo/binding-linux-riscv64-gnu"),
            publish.index("@demo/main"),
        )
        self.assertIn("generate", publish)

    def test_publish_scope_rewrites_names_and_requires(self):
        stat = textwrap.dedent(
            """\
            upstream:
              repo: https://github.com/example/demo
              ref: v1.0.0

            artifacts:
              path: build/Release/*.node

            npm_publish:
              - role: main
                name: "@demo/main"
                version: 1.0.0
                dir: .
                requires: ["@demo/binding-linux-riscv64-gnu"]
              - role: binary
                name: "@demo/binding-linux-riscv64-gnu"
                version: 1.0.0
                dir: pkg
                os: linux
                cpu: riscv64
            """
        )
        self.repo.add_recipe("@demo/pkg", "1.0.0", stat=stat)
        rendered, scripts = self.render("@demo/pkg", "1.0.0", publish_scope="cannedfish")
        publish = scripts["publish"]
        self.assertIn("@cannedfish/main", publish)
        self.assertIn("@cannedfish/binding-linux-riscv64-gnu", publish)
        self.assertNotIn("@demo/main", publish)
        self.assertNotIn("@demo/binding-linux-riscv64-gnu", publish)
        # the dependency follows the rename, otherwise validation would refuse
        # the recipe (requires must name a package of the same recipe)
        self.assertIn('"@cannedfish/binding-linux-riscv64-gnu"', publish)
        self.assertLess(
            publish.index("@cannedfish/binding-linux-riscv64-gnu"),
            publish.index("@cannedfish/main"),
        )

    def test_publish_scope_accepts_leading_at_and_unscoped_names(self):
        stat = textwrap.dedent(
            """\
            upstream:
              repo: https://github.com/example/demo
              ref: v1.0.0

            artifacts:
              path: build/*.node

            npm_publish:
              - role: main
                name: plain-name
                version: 1.0.0
                dir: .
            """
        )
        self.repo.add_recipe("@demo/pkg", "1.0.0", stat=stat)
        _, scripts = self.render("@demo/pkg", "1.0.0", publish_scope="@CannedFish/")
        self.assertIn("@CannedFish/plain-name", scripts["publish"])

    def test_publish_scope_rejects_an_empty_scope(self):
        self.repo.add_recipe("@demo/pkg", "1.0.0")
        with self.assertRaises(render.RenderError) as ctx:
            self.render("@demo/pkg", "1.0.0", publish_scope="@/")
        self.assertIn("non-empty scope", str(ctx.exception))

    def test_publish_registry_applies_to_every_entry(self):
        stat = textwrap.dedent(
            """\
            upstream:
              repo: https://github.com/example/demo
              ref: v1.0.0

            artifacts:
              path: build/*.node

            npm_publish:
              - role: main
                name: "@demo/main"
                version: 1.0.0
                dir: .
                registry: https://registry.npmjs.org
              - role: binary
                name: "@demo/binding"
                version: 1.0.0
                dir: pkg
                os: linux
                cpu: riscv64
                registry: https://npm.pkg.github.com
            """
        )
        self.repo.add_recipe("@demo/pkg", "1.0.0", stat=stat)
        _, scripts = self.render(
            "@demo/pkg", "1.0.0", publish_registry="http://127.0.0.1:4873"
        )
        publish = scripts["publish"]
        # one setup_auth call plus one publish_one line per entry
        self.assertEqual(publish.count("http://127.0.0.1:4873"), 3)
        self.assertNotIn("npm.pkg.github.com", publish)

    def test_publish_requires_os_and_cpu_for_binary(self):
        stat = textwrap.dedent(
            """\
            upstream:
              repo: https://github.com/example/demo
              ref: v1.0.0

            artifacts:
              path: build/*.node

            npm_publish:
              - role: binary
                name: "@demo/binding"
                version: 1.0.0
                dir: pkg
              - role: main
                name: "@demo/main"
                version: 1.0.0
                dir: .
            """
        )
        self.repo.add_recipe("@demo/pkg", "1.0.0", stat=stat)
        with self.assertRaises(render.RenderError) as ctx:
            self.render("@demo/pkg", "1.0.0")
        self.assertIn("requires os and cpu", str(ctx.exception))

    def test_publish_version_must_match_directory(self):
        stat = STAT_TEMPLATE.format(ver="1.0.0", name="@demo/pkg").replace(
            "version: 1.0.0", "version: 9.9.9"
        )
        self.repo.add_recipe("@demo/pkg", "1.0.0", stat=stat)
        with self.assertRaises(render.RenderError) as ctx:
            self.render("@demo/pkg", "1.0.0")
        self.assertIn("is neither the recipe version", str(ctx.exception))
        # A suffixed version is legitimate for a platform payload, but only with its own
        # dist-tag - the same throw also has to say so (CX4/CX10).
        self.assertIn("must declare its own dist-tag", str(ctx.exception))

    def test_requires_version_drift_is_rejected(self):
        stat = textwrap.dedent(
            """\
            upstream:
              repo: https://github.com/example/demo
              ref: v1.0.0

            artifacts:
              path: build/*.node

            npm_publish:
              - role: binary
                name: "@demo/binding"
                version: 1.0.0
                dir: pkg
                os: linux
                cpu: riscv64
              - role: main
                name: "@demo/main"
                version: 2.0.0
                dir: .
                requires: ["@demo/binding"]
            """
        )
        self.repo.add_recipe("@demo/pkg", "1.0.0", stat=stat)
        with self.assertRaises(render.RenderError) as ctx:
            self.render("@demo/pkg", "1.0.0")
        self.assertIn("does not match required package", str(ctx.exception))


class RepositoryStructureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = TempRepo(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_empty_package_directory_is_reported(self):
        (self.repo.packages / "empty").mkdir(parents=True)
        problems = rl.repository_problems(self.repo.packages)
        self.assertTrue(any("no version subdirectory" in p for p in problems), problems)

    def test_version_directory_without_stat_is_reported(self):
        self.repo.add_recipe("@demo/pkg", "1.0.0")
        (self.repo.packages / "@demo/pkg/2.0.0").mkdir()
        problems = rl.repository_problems(self.repo.packages)
        self.assertTrue(any("missing .stat" in p for p in problems), problems)

    def test_stray_file_in_package_directory_is_reported(self):
        self.repo.add_recipe("@demo/pkg", "1.0.0")
        (self.repo.packages / "@demo/pkg/notes.txt").write_text("x", encoding="utf-8")
        problems = rl.repository_problems(self.repo.packages)
        self.assertTrue(any("unexpected file" in p for p in problems), problems)

    def test_clean_tree_has_no_problems(self):
        self.repo.add_recipe("@demo/pkg", "1.0.0")
        self.repo.add_recipe("@demo/pkg", "2.0.0")
        self.assertEqual(rl.repository_problems(self.repo.packages), [])


class PublishAuthTests(unittest.TestCase):
    """The generated publish step must send the credential the registry wants."""

    def _publish(self, publish_entries, recipe_dir: str = "packages/demo/1.0.0"):
        recipe = {
            "upstream": {"repo": "https://github.com/websockets/bufferutil", "ref": "v4.2.0"},
            "artifacts": {"path": "prebuilds/linux-riscv64/*.node"},
            "npm_publish": publish_entries,
        }
        target = rl.Target(pkg="demo", ver="1.0.0", path=Path("packages/demo/1.0.0"))
        return render.generate_publish(
            recipe, target, "prebuilds/linux-riscv64/*.node", Path(recipe_dir)
        )

    def _entry(self, **extra):
        entry = {
            "role": "main",
            "name": "demo",
            "version": "1.0.0",
            "dir": ".",
            "registry": "https://registry.example.net/repository/npm-local",
            "token_env": "NODE_AUTH_TOKEN",
        }
        entry.update(extra)
        return entry

    def test_basic_auth_writes_the_auth_line_keyed_by_the_full_url(self):
        script = self._publish([self._entry(auth="basic")])
        # The registry is normalized to end with a slash: npm derives the credential
        # key from new URL(".", registryUrl), so without it npm drops the last path
        # segment and refuses with ENEEDAUTH before sending anything.
        self.assertIn('setup_auth "https://registry.example.net/repository/npm-local/" '
                      '"NODE_AUTH_TOKEN" "basic"', script)
        self.assertIn('"registry": "https://registry.example.net/repository/npm-local/"',
                      script)
        self.assertIn('_auth=${%s}', script)
        self.assertIn('//host/repository/name/', script)  # explains the key shape
        self.assertIn('dart="${1#*://}"', script)
        self.assertIn("auth_dart()", script)

    def test_token_is_the_default_and_unknown_kinds_are_refused(self):
        script = self._publish([self._entry()])
        self.assertIn('"NODE_AUTH_TOKEN" "token"', script)
        target = rl.Target(pkg="demo", ver="1.0.0", path=Path("packages/demo/1.0.0"))
        recipe = {
            "upstream": {"repo": "https://github.com/x/y", "ref": "v1.0.0"},
            "artifacts": {"path": "*.node"},
            "npm_publish": [self._entry(auth="bearer")],
        }
        problems = rl.validate_stat(target, recipe)
        self.assertTrue(any("auth 'bearer'" in problem for problem in problems))

    def test_registry_url_is_normalized_to_a_directory(self):
        self.assertEqual(
            render.normalize_registry("https://host.example.net/repository/npm-local"),
            "https://host.example.net/repository/npm-local/",
        )
        self.assertEqual(
            render.normalize_registry("https://host.example.net/repository/npm-local/"),
            "https://host.example.net/repository/npm-local/",
        )
        self.assertEqual(render.normalize_registry("https://registry.npmjs.org"),
                         "https://registry.npmjs.org/")

    def test_publish_output_is_streamed_with_request_timing(self):
        script = self._publish([self._entry()])
        # A captured npm prints nothing until it exits, which reads as "publish hangs"
        # when the upload is slow; tee keeps the log moving.
        self.assertIn('tee "$out_file"', script)
        self.assertIn("--loglevel http", script)
        self.assertIn("status=${PIPESTATUS[0]}", script)

    def test_the_upload_budget_is_derived_and_passed_to_npm(self):
        script = self._publish([self._entry()])
        # npm's fetch-timeout is a wall-clock budget for the whole request, upload
        # included, so the default 300 s caps a package by the route's speed; the step
        # derives it from the packed size and says what it chose.
        self.assertIn("--plan \"$spec_json\" \"$publish_dir\"", script)
        self.assertIn("upload $packed_bytes bytes, fetch timeout ${fetch_timeout}ms", script)
        self.assertIn('--fetch-timeout "$fetch_timeout"', script)
        # Retries cost a full re-upload, so a large package retries once.
        self.assertIn('--fetch-retries "$fetch_retries"', script)

    def test_idempotency_trusts_the_registry_answer_not_a_lookup(self):
        script = self._publish([self._entry()])
        # A lookup would be fooled by a proxy/group registry serving upstream versions.
        self.assertNotIn("$(npm view", script)
        self.assertIn("EPUBLISHCONFLICT", script)
        self.assertIn("already published: $P_NAME@$P_VERSION", script)


class PublishSourceTests(unittest.TestCase):
    """How a publish entry turns into files, and in which order packages go out.

    The rule from .dsh/plan.md D33: a published package keeps upstream's structure and
    carries one riscv64 increment. Two shapes exist, and each is checked here.
    """

    def _script(self, entries, recipe_dir: str = "packages/demo/1.0.0",
                files: dict[str, str] | None = None):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        for relative, content in (files or {}).items():
            path = root / "packages/demo/1.0.0" / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        recipe = {
            "upstream": {"repo": "https://github.com/example/demo", "ref": "v1.0.0"},
            "artifacts": {"path": "*.node"},
            "npm_publish": entries,
        }
        target = rl.Target(pkg="demo", ver="1.0.0", path=root / recipe_dir)
        return render.generate_publish(recipe, target, "*.node", root / recipe_dir)

    def _specs(self, script: str) -> list[dict]:
        bodies = script.split("publish_pkg <<'PUBLISH_SPEC'\n")[1:]
        return [json.loads(body.split("\nPUBLISH_SPEC")[0]) for body in bodies]

    def test_source_tree_kind_is_the_default(self):
        spec = self._specs(self._script([{
            "role": "main", "name": "demo", "version": "1.0.0", "dir": ".",
        }]))[0]
        self.assertEqual(spec["kind"], "source-tree")
        self.assertEqual(spec["manifest"], "upstream")
        self.assertEqual(spec["dir"], ".")

    def test_generate_manifest_is_the_older_spelling_of_manifest_shape(self):
        spec = self._specs(self._script([{
            "role": "main", "name": "demo", "version": "1.0.0", "dir": ".",
            "generate_manifest": True,
        }]))[0]
        self.assertEqual(spec["manifest"], "generated")

    def test_base_kind_is_the_documented_spelling(self):
        # The plan spells the kind inside base: (.dsh/plan.md D33); a top-level kind is
        # the shorter form and must not disagree with it.
        spec = self._specs(self._script([{
            "role": "main", "name": "demo", "version": "1.0.0", "dir": ".",
            "base": {
                "kind": "upstream-tarball",
                "url": "https://registry.npmjs.org/demo/-/demo-1.0.0.tgz",
                "integrity": "sha512-abc",
            },
            "overlay": ["prebuilds/linux-riscv64"],
        }]))[0]
        self.assertEqual(spec["kind"], "upstream-tarball")
        self.assertFalse(spec["allow_overwrite"])

    def test_allow_overwrite_reaches_the_script(self):
        script = self._script([{
            "role": "main", "name": "demo", "version": "1.0.0", "dir": ".",
            "base": {"kind": "upstream-tarball",
                     "url": "https://registry.npmjs.org/demo/-/demo-1.0.0.tgz",
                     "integrity": "sha512-abc"},
            "overlay": ["prebuilds/linux-riscv64"],
            "allow_overwrite": True,
        }])
        self.assertIn('"allow_overwrite": true', script)

    def test_upstream_tarball_carries_the_base_and_the_overlay(self):
        spec = self._specs(self._script([{
            "role": "main", "name": "demo", "version": "1.0.0", "dir": ".",
            "kind": "upstream-tarball",
            "base": {
                "url": "https://registry.npmjs.org/demo/-/demo-1.0.0.tgz",
                "integrity": "sha512-abc",
            },
            "overlay": ["prebuilds/linux-riscv64"],
        }]))[0]
        self.assertEqual(spec["kind"], "upstream-tarball")
        self.assertEqual(spec["base"]["url"],
                         "https://registry.npmjs.org/demo/-/demo-1.0.0.tgz")
        self.assertEqual(spec["overlay"], ["prebuilds/linux-riscv64"])

    def test_platform_packages_are_published_before_the_main_package(self):
        script = self._script([
            {
                "role": "main", "name": "@demo/wrapper", "version": "1.0.0", "dir": "out/wrapper",
                "manifest_shape": "upstream",
                "optional_dependencies": ["@demo/binding-linux-riscv64-gnu"],
            },
            {
                "role": "binding", "name": "@demo/binding-linux-riscv64-gnu",
                "version": "1.0.0", "dir": "out/binding", "os": "linux", "cpu": "riscv64",
                "libc": "glibc",
            },
        ])
        specs = self._specs(script)
        self.assertEqual([spec["name"] for spec in specs],
                         ["@demo/binding-linux-riscv64-gnu", "@demo/wrapper"])
        # The main package names the platform package it depends on, by version.
        self.assertEqual(specs[1]["optional"],
                         {"@demo/binding-linux-riscv64-gnu": "1.0.0"})
        self.assertEqual(specs[0]["os"], "linux")
        self.assertEqual(specs[0]["cpu"], "riscv64")
        self.assertEqual(specs[0]["libc"], "glibc")

    def test_manifest_template_is_resolved_at_render_time(self):
        template = json.dumps({
            "name": "{{name}}",
            "version": "{{version}}",
            "cpu": ["{{cpu}}"],
            "os": ["{{os}}"],
            "libc": ["{{libc}}"],
            "main": "{{main}}",
            "files": ["{{main}}"],
        })
        script = self._script(
            [{
                "role": "binding", "name": "@demo/binding-linux-riscv64-gnu",
                "version": "1.0.0", "dir": "out/binding", "os": "linux", "cpu": "riscv64",
                "libc": "glibc", "main": "demo.node",
                "manifest_shape": "template",
                "manifest_template": "templates/package.json",
            }],
            files={"templates/package.json": template},
        )
        spec = self._specs(script)[0]
        self.assertEqual(spec["manifest"], "template")
        self.assertEqual(spec["manifest_json"]["name"], "@demo/binding-linux-riscv64-gnu")
        self.assertEqual(spec["manifest_json"]["cpu"], ["riscv64"])
        self.assertEqual(spec["manifest_json"]["main"], "demo.node")

    def test_readme_is_carried_into_the_spec(self):
        script = self._script(
            [{
                "role": "binding", "name": "@demo/binding-linux-riscv64-gnu",
                "version": "1.0.0", "dir": "out/binding", "os": "linux", "cpu": "riscv64",
                "manifest_shape": "template",
                "manifest_template": "templates/package.json",
                "readme": "templates/README.md",
            }],
            files={
                "templates/package.json": json.dumps({"name": "{{name}}", "version": "{{version}}"}),
                "templates/README.md": "# `{{name}}`\n\nThis is the riscv64 binary.\n",
            },
        )
        spec = self._specs(script)[0]
        self.assertIn("@demo/binding-linux-riscv64-gnu", spec["readme_text"])


class PublishDryRunTests(unittest.TestCase):
    """The publish step, run by a pull request, must not reach the registry.

    `overlay source missing: src/install.js` was found by the only run allowed to
    publish - after the merge. The step now runs on every pull request with
    PUBLISH_DRY_RUN=1: everything that can fail before the upload happens (the base
    tarball and its integrity, the overlay sources, the manifest, the packed size) and
    the upload does not. This test drives the rendered script itself, so the switch is
    proven where it is used rather than by grepping for it.
    """

    # `pack --dry-run --json` in npm >= 11 answers one object keyed by package name, and
    # that is the shape the helper reads; `view` is what the read-back assertion asks.
    STUB_NPM = """#!/usr/bin/env bash
set -euo pipefail
case "$1" in
  pack)
    printf '%s' "${STUB_PACK_JSON:?}"
    ;;
  publish)
    : > "${STUB_PUBLISH_MARKER:?}"
    echo "+ published"
    ;;
  view)
    printf '%s' "${STUB_VIEW_JSON:?}"
    ;;
  *) echo "stub npm: unexpected command $1" >&2; exit 1 ;;
esac
"""

    def _workspace(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        recipe_dir = root / "packages/demo/1.0.0"
        recipe_dir.mkdir(parents=True)
        files = {"templates/package.json": json.dumps({
            "name": "{{name}}", "version": "{{version}}", "main": "index.js",
        })}
        for relative, content in files.items():
            path = recipe_dir / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        recipe = {
            "upstream": {"repo": "https://github.com/example/demo", "ref": "v1.0.0"},
            "artifacts": {"path": "*.node"},
            "npm_publish": [{
                "role": "main", "name": "demo", "version": "1.0.0", "dir": "out/demo",
                "manifest_shape": "template",
                "manifest_template": "templates/package.json",
                "registry": "https://registry.example.net/repository/npm-local",
                "token_env": "NODE_AUTH_TOKEN",
            }],
        }
        target = rl.Target(pkg="demo", ver="1.0.0", path=recipe_dir)
        script = render.generate_publish(recipe, target, "*.node", recipe_dir)
        steps = root / "steps"
        steps.mkdir()
        (steps / "publish.sh").write_text(script, encoding="utf-8")
        shutil.copy(REPO_ROOT / "scripts" / "publish_manifest.mjs", steps / "manifest.mjs")
        # The package the build would have produced.
        package = root / "src" / "out" / "demo"
        package.mkdir(parents=True)
        (package / "package.json").write_text(
            json.dumps({"name": "demo", "version": "1.0.0", "main": "index.js"}) + "\n",
            encoding="utf-8",
        )
        (package / "index.js").write_text("module.exports = 1;\n", encoding="utf-8")
        # A stub npm: `pack --dry-run` answers like npm's --json output, `publish`
        # records that it was called.
        bin_dir = root / "bin"
        bin_dir.mkdir()
        stub = bin_dir / "npm"
        stub.write_text(self.STUB_NPM, encoding="utf-8")
        stub.chmod(0o755)
        return root, bin_dir, recipe_dir

    def _run(self, root, bin_dir, recipe_dir, extra_env=None):
        env = {
            "PATH": "%s:%s" % (bin_dir, os.environ.get("PATH", "")),
            "HOME": str(root / "home"),
            "SRC_DIR": "src",
            "STUB_PACK_JSON": json.dumps({"demo": {
                "name": "demo", "version": "1.0.0", "filename": "demo-1.0.0.tgz",
                "integrity": "sha512-" + "A" * 64, "shasum": "a" * 40,
                "size": 1234, "unpackedSize": 4096, "files": [{"path": "index.js"}],
            }}),
            "STUB_VIEW_JSON": json.dumps({
                "name": "demo", "version": "1.0.0",
                "dist": {"integrity": "sha512-" + "A" * 64,
                         "tarball": "https://registry.example.net/demo-1.0.0.tgz"},
            }),
            "STUB_PUBLISH_MARKER": str(root / "publish-was-called"),
            "RECIPE_ROOT": str(recipe_dir),
        }
        env.update(extra_env or {})
        return subprocess.run(
            ["bash", "steps/publish.sh"], cwd=root, env=env,
            capture_output=True, text=True,
        )

    def test_dry_run_assembles_the_package_and_upload_nothing(self):
        root, bin_dir, recipe_dir = self._workspace()
        result = self._run(root, bin_dir, recipe_dir, {"PUBLISH_DRY_RUN": "1"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("dry run: demo@1.0.0 assembled", result.stdout)
        self.assertIn("nothing uploaded", result.stdout)
        self.assertFalse((root / "publish-was-called").exists(),
                         "a dry run reached npm publish")
        self.assertFalse((root / "publish-reports").exists(),
                         "a dry run wrote a publish report; the report is about a registry")

    def test_a_real_run_still_publishes(self):
        # The same workspace without the switch: the stub npm sees `publish`, so the
        # test above proves the switch and not a broken script.
        root, bin_dir, recipe_dir = self._workspace()
        result = self._run(root, bin_dir, recipe_dir)
        self.assertIn("publish", result.stdout.lower())
        self.assertTrue((root / "publish-was-called").exists(),
                        "the switch leaked into the real path: %s" % result.stdout[-500:])


class PublishDryRunVariantTests(unittest.TestCase):
    """A build job holds only the ABI it built; the dry run has to know that.

    rolldown publishes one binding package per ABI from a single publish step, while the
    glibc job's tree has no `out/binding-musl` - so a dry run that called every absent
    directory a failure made both variants red on a healthy build (the merged publish job
    is the only place both halves exist). The skip is scoped to the other ABI's package:
    the same absence for the ABI this job *did* build stays a failure, and a real publish
    never skips anything.
    """

    STUB_NPM = PublishDryRunTests.STUB_NPM

    def _workspace(self, variant: str):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        recipe_dir = root / "packages/demo/1.0.0"
        recipe_dir.mkdir(parents=True)
        template = recipe_dir / "templates" / "package.json"
        template.parent.mkdir(parents=True)
        template.write_text(
            json.dumps({"name": "{{name}}", "version": "{{version}}", "main": "x.node"}),
            encoding="utf-8",
        )
        entries = []
        for libc, package in (("glibc", "gnu"), ("musl", "musl")):
            entries.append({
                "role": "binding", "name": "@demo/binding-%s" % package,
                "version": "1.0.0", "dir": "out/binding-" + libc, "os": "linux",
                "cpu": "riscv64", "libc": libc, "main": "x.node",
                "manifest_shape": "template",
                "manifest_template": "templates/package.json",
                "registry": "https://registry.example.net/repository/npm-local",
                "token_env": "NODE_AUTH_TOKEN",
            })
        recipe = {
            "upstream": {"repo": "https://github.com/example/demo", "ref": "v1.0.0"},
            "artifacts": {"path": "*.node"},
            "npm_publish": entries,
        }
        target = rl.Target(pkg="demo", ver="1.0.0", path=recipe_dir)
        script = render.generate_publish(
            recipe, target, "*.node", recipe_dir, variant=variant
        )
        steps = root / "steps"
        steps.mkdir()
        (steps / "publish.sh").write_text(script, encoding="utf-8")
        shutil.copy(REPO_ROOT / "scripts" / "publish_manifest.mjs", steps / "manifest.mjs")
        # The glibc job's tree: its own ABI only.
        package = root / "src" / "out" / "binding-glibc"
        package.mkdir(parents=True)
        (package / "package.json").write_text(
            json.dumps({"name": "@demo/binding-gnu", "version": "1.0.0", "main": "x.node"}) + "\n",
            encoding="utf-8",
        )
        (package / "x.node").write_text("elf\n", encoding="utf-8")
        bin_dir = root / "bin"
        bin_dir.mkdir()
        stub = bin_dir / "npm"
        stub.write_text(self.STUB_NPM, encoding="utf-8")
        stub.chmod(0o755)
        return root, bin_dir

    def _run(self, root, bin_dir, extra_env=None):
        env = {
            "PATH": "%s:%s" % (bin_dir, os.environ.get("PATH", "")),
            "HOME": str(root / "home"),
            "SRC_DIR": "src",
            "STUB_PACK_JSON": json.dumps({"demo": {
                "name": "demo", "version": "1.0.0", "filename": "demo-1.0.0.tgz",
                "integrity": "sha512-" + "A" * 64, "shasum": "a" * 40,
                "size": 1234, "unpackedSize": 4096, "files": [{"path": "x.node"}],
            }}),
            "STUB_VIEW_JSON": json.dumps({
                "name": "demo", "version": "1.0.0",
                "dist": {"integrity": "sha512-" + "A" * 64,
                         "tarball": "https://registry.example.net/demo-1.0.0.tgz"},
            }),
            "STUB_PUBLISH_MARKER": str(root / "publish-was-called"),
        }
        env.update(extra_env or {})
        return subprocess.run(
            ["bash", "steps/publish.sh"], cwd=root, env=env,
            capture_output=True, text=True,
        )

    def test_the_other_abis_package_is_only_skipped_in_a_dry_run(self):
        root, bin_dir = self._workspace("glibc")
        result = self._run(root, bin_dir, {"PUBLISH_DRY_RUN": "1"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("skip: @demo/binding-musl@1.0.0 is the musl package, this job built glibc",
                      result.stdout)
        # The ABI this job built was still assembled, so the skip did not swallow the gate.
        self.assertIn("dry run: @demo/binding-gnu@1.0.0 assembled", result.stdout)
        self.assertFalse((root / "publish-was-called").exists())

    def test_the_abi_this_job_built_still_fails_when_it_is_missing(self):
        root, bin_dir = self._workspace("musl")
        result = self._run(root, bin_dir, {"PUBLISH_DRY_RUN": "1"})
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("missing package directory: src/out/binding-musl", result.stdout)

    def test_a_real_publish_never_skips_a_missing_abi(self):
        # On the merged tree every ABI is present; if one is not, the upload must stop
        # rather than publish half a recipe.
        root, bin_dir = self._workspace("musl")
        result = self._run(root, bin_dir)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("missing package directory: src/out/binding-musl", result.stdout)


class PublishFailureIsolationTests(unittest.TestCase):
    """One rejected upload must not leave a recipe half-delivered.

    The packages of a recipe are separate uploads, and the step used to abandon the
    rest on the first failure - a registry PUT that failed on the platform package left
    the wrapper undelivered and the job red, so nothing was released for that recipe.
    Now every package gets its attempt, the step reports the count and still fails.
    """

    STUB_NPM = """#!/usr/bin/env bash
set -euo pipefail
case "$1" in
  pack)
    printf '%s' "${STUB_PACK_JSON:?}"
    ;;
  publish)
    if [ -n "${STUB_FAIL_DIR:-}" ] && [ "$2" = "$STUB_FAIL_DIR" ]; then
      echo "npm error code E500" >&2
      exit 1
    fi
    printf '%s\n' "$2" >> "${STUB_PUBLISHED_LOG:?}"
    ;;
  view)
    printf '%s' "${STUB_VIEW_JSON:?}"
    ;;
  *) echo "stub npm: unexpected command $1" >&2; exit 1 ;;
esac
"""

    def _workspace(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        recipe_dir = root / "packages/demo/1.0.0"
        recipe_dir.mkdir(parents=True)
        entries = []
        for name, directory in (("@demo/one", "out/one"), ("@demo/two", "out/two")):
            entries.append({
                "role": "binding", "name": name, "version": "1.0.0", "dir": directory,
                "os": "linux", "cpu": "riscv64", "libc": "glibc", "main": "x.node",
                "manifest_shape": "generated",
                "registry": "https://registry.example.net/repository/npm-local",
                "token_env": "NODE_AUTH_TOKEN",
            })
        recipe = {
            "upstream": {"repo": "https://github.com/example/demo", "ref": "v1.0.0"},
            "artifacts": {"path": "*.node"},
            "npm_publish": entries,
        }
        target = rl.Target(pkg="demo", ver="1.0.0", path=recipe_dir)
        script = render.generate_publish(recipe, target, "*.node", recipe_dir)
        steps = root / "steps"
        steps.mkdir()
        (steps / "publish.sh").write_text(script, encoding="utf-8")
        shutil.copy(REPO_ROOT / "scripts" / "publish_manifest.mjs", steps / "manifest.mjs")
        for directory in ("one", "two"):
            package = root / "src" / "out" / directory
            package.mkdir(parents=True)
            (package / "x.node").write_text("elf\n", encoding="utf-8")
        bin_dir = root / "bin"
        bin_dir.mkdir()
        stub = bin_dir / "npm"
        stub.write_text(self.STUB_NPM, encoding="utf-8")
        stub.chmod(0o755)
        return root, bin_dir

    def _run(self, root, bin_dir, fail_dir=None):
        env = {
            "PATH": "%s:%s" % (bin_dir, os.environ.get("PATH", "")),
            "HOME": str(root / "home"),
            "SRC_DIR": "src",
            "STUB_PACK_JSON": json.dumps({"demo": {
                "name": "demo", "version": "1.0.0", "filename": "demo-1.0.0.tgz",
                "integrity": "sha512-" + "A" * 64, "shasum": "a" * 40,
                "size": 1234, "unpackedSize": 4096, "files": [{"path": "x.node"}],
            }}),
            "STUB_VIEW_JSON": json.dumps({
                "name": "demo", "version": "1.0.0",
                "dist": {"integrity": "sha512-" + "A" * 64,
                         "tarball": "https://registry.example.net/demo-1.0.0.tgz"},
            }),
            "STUB_PUBLISHED_LOG": str(root / "published.txt"),
        }
        if fail_dir is not None:
            env["STUB_FAIL_DIR"] = fail_dir
        return subprocess.run(
            ["bash", "steps/publish.sh"], cwd=root, env=env,
            capture_output=True, text=True,
        )

    def test_a_rejected_package_does_not_block_the_next_one(self):
        root, bin_dir = self._workspace()
        # Resolved the way the step passes it: an absolute path.
        one = str((root / "src" / "out" / "one").resolve())
        result = self._run(root, bin_dir, fail_dir=one)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        published = (root / "published.txt").read_text(encoding="utf-8")
        self.assertIn("out/two", published, "the second package was never attempted")
        self.assertNotIn("out/one\n", published)
        self.assertIn("publish failed: @demo/one@1.0.0", result.stdout)
        # The step still ends red, and says what is missing.
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("1 package(s) of demo@1.0.0 did not publish", result.stdout)

    def test_a_healthy_run_reports_no_failures(self):
        root, bin_dir = self._workspace()
        result = self._run(root, bin_dir)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        published = (root / "published.txt").read_text(encoding="utf-8")
        self.assertIn("out/one", published)
        self.assertIn("out/two", published)
        self.assertIn("publish finished for demo@1.0.0", result.stdout)


class PublishDryRunWiringTests(unittest.TestCase):
    """The rendered action has to carry the dry run, for every recipe.

    The step is worth nothing if a template edit drops it, and nothing in the publish
    tests above would notice: they drive the script, not the action around it.
    """

    def test_every_rendered_action_runs_the_publish_step_without_the_upload(self):
        for pkg, ver in (("bufferutil", "4.2.0"), ("rolldown", "1.3.3")):
            root = REPO_ROOT / "packages" / pkg / ver
            target = rl.Target(pkg=pkg, ver=ver, path=root)
            rendered, _ = render.render_target(
                REPO_ROOT / "packages", pkg, ver,
                REPO_ROOT / ".github" / "templates" / "action.template.yml", {},
            )
            with self.subTest(recipe="%s@%s" % (pkg, ver)):
                self.assertIn("name: publish (dry run)", rendered)
                # It must stand exactly where publishing is *not* allowed.
                block = rendered[rendered.index("name: publish (dry run)"):]
                block = block[: block.index("run: |")]
                self.assertIn("inputs.publish != 'true'", block)
                self.assertIn("PUBLISH_DRY_RUN=1", rendered)
                # And the real publish must still be the only one that uploads.
                publish = rendered[rendered.index("- name: publish\n"):]
                publish = publish[: publish.index("name: publish (dry run)")]
                self.assertIn("inputs.publish == 'true'", publish)
                self.assertNotIn("PUBLISH_DRY_RUN", publish)


class PlatformVersionTests(unittest.TestCase):
    """Same name, suffixed versions, and npm: aliases (CX4/CX10).

    Upstream ships its platform payloads as *versions* of the same package, so one recipe
    directory publishes several versions of one name, each with its own dist-tag, and the
    JS wrapper addresses them through npm: alias specs.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = TempRepo(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def stat(self, *, version: str, tag: str | None, specs: list[dict] | None, dep: str) -> str:
        lines = [
            "upstream:",
            "  repo: https://github.com/example/demo",
            "  ref: v0.1.0",
            "",
            "toolchain: cross",
            "variants: [musl]",
            "",
            "artifacts:",
            "  path: out/platform/*",
            "",
            "npm_publish:",
            "  - role: binding",
            '    name: "@demo/cli"',
            f"    version: {version}",
        ]
        if tag:
            lines.append(f"    tag: {tag}")
        lines += [
            "    dir: out/platform",
            "    os: linux",
            "    cpu: riscv64",
            "    libc: musl",
            "    generate_manifest: true",
            "",
            "  - role: main",
            '    name: "@demo/cli"',
            "    version: 0.1.0",
            "    dir: out/wrapper",
            "    generate_manifest: true",
            "    optional_dependencies:",
            f'      - "{dep}"',
        ]
        if specs is not None:
            lines.append("    optional_dependency_specs:")
            for item in specs:
                lines.append(f'      - name: "{item["name"]}"')
                lines.append(f'        spec: "{item["spec"]}"')
        return "\n".join(lines) + "\n"

    def render(self, stat: str) -> str:
        """Render and return the publish snippets, where the specs actually live."""
        self.repo.add_recipe("@demo/cli", "0.1.0", stat=stat)
        _, scripts = render.render_target(
            self.repo.packages,
            "@demo/cli",
            "0.1.0",
            Path(REAL_TEMPLATE),
            {},
        )
        return scripts["publish"]

    def test_a_suffixed_platform_version_carries_its_own_tag(self):
        out = self.render(
            self.stat(
                version="0.1.0-linux-riscv64",
                tag="linux-riscv64",
                specs=[{"name": "@demo/cli-linux-riscv64", "spec": "npm:@demo/cli@0.1.0-linux-riscv64"}],
                dep="@demo/cli-linux-riscv64",
            )
        )
        self.assertIn('"version": "0.1.0-linux-riscv64"', out)
        self.assertIn('"tag": "linux-riscv64"', out)
        # The platform payload is a `binding` role: it is the package that carries the
        # native files, published under its own suffixed version (CX10).
        # The alias points at the published pair, not at a package npm could resolve.
        self.assertIn('"@demo/cli-linux-riscv64": "npm:@demo/cli@0.1.0-linux-riscv64"', out)

    def test_a_recipe_version_entry_publishes_as_latest(self):
        # A recipe whose only publish target is the main package: no tag needed, and the
        # default has to reach npm publish as --tag latest (CX4 keeps it explicit).
        self.repo.add_recipe("@demo/cli", "0.1.0", stat=textwrap.dedent("""\
            upstream:
              repo: https://github.com/example/demo
              ref: v0.1.0

            artifacts:
              path: build/Release/*.node

            npm_publish:
              - role: main
                name: "@demo/cli"
                version: 0.1.0
                dir: .
                generate_manifest: true
            """))
        _, scripts = render.render_target(
            self.repo.packages, "@demo/cli", "0.1.0", Path(REAL_TEMPLATE), {}
        )
        self.assertIn('"tag": "latest"', scripts["publish"])

    def test_a_suffixed_version_without_a_tag_is_refused(self):
        with self.assertRaises(render.RenderError) as ctx:
            self.render(
                self.stat(version="0.1.0-linux-riscv64", tag=None, specs=None, dep="@demo/cli")
            )
        self.assertIn("must declare its own dist-tag", str(ctx.exception))

    def test_an_alias_pointing_nowhere_is_refused(self):
        with self.assertRaises(render.RenderError) as ctx:
            self.render(
                self.stat(
                    version="0.1.0-linux-riscv64",
                    tag="linux-riscv64",
                    specs=[{"name": "@demo/cli-linux-riscv64", "spec": "npm:@demo/cli@0.1.0-mips"}],
                    dep="@demo/cli-linux-riscv64",
                )
            )
        self.assertIn("does not name a platform package this recipe publishes", str(ctx.exception))


class ManifestGenerationTests(unittest.TestCase):
    """What the publish helper does to a manifest, per manifest shape.

    One rule here is not cosmetic: npm prefers publishConfig.registry over --registry,
    so a manifest that pins its own registry would publish somewhere the recipe did
    not ask for. Every shape realigns it, because the registry is the recipe's decision.
    """

    NODE = shutil.which("node")
    HELPER = REPO_ROOT / "scripts/publish_manifest.mjs"

    def run_helper(self, spec: dict, *args: str, directory: Path | None = None) -> subprocess.CompletedProcess:
        spec_file = Path(self.tmp.name) / "spec.json"
        spec_file.write_text(json.dumps(spec), encoding="utf-8")
        return subprocess.run(
            [self.NODE, str(self.HELPER), *args[:1], str(spec_file), *args[1:]],
            capture_output=True,
            text=True,
        )

    def prepare(self, spec: dict, directory: Path | None = None) -> subprocess.CompletedProcess:
        return self.run_helper(spec, "--prepare", str(directory or self.dir))

    def setUp(self):
        if not self.NODE:
            self.skipTest("node is required to exercise the manifest helper")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "pkg"
        self.dir.mkdir()

    def write_manifest(self, manifest: dict) -> None:
        (self.dir / "package.json").write_text(json.dumps(manifest, indent=2) + "\n",
                                               encoding="utf-8")

    def manifest(self, directory: Path | None = None) -> dict:
        return json.loads((Path(directory or self.dir) / "package.json").read_text(encoding="utf-8"))

    def spec(self, **extra) -> dict:
        spec = {
            "name": "@demo/widget",
            "version": "1.0.0",
            "registry": "https://example.invalid",
            "dir": ".",
            "kind": "source-tree",
            "manifest": "generated",
        }
        spec.update(extra)
        return spec

    def test_generate_realigns_a_pinned_registry(self):
        # An upstream manifest that pins npmjs.org must not win over the recipe.
        self.write_manifest({"name": "widget", "version": "0.0.0", "files": ["dist"],
                             "publishConfig": {"access": "public",
                                               "registry": "https://registry.npmjs.org/"}})
        result = self.prepare(self.spec())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.manifest()["name"], "@demo/widget")
        self.assertEqual(self.manifest()["version"], "1.0.0")
        self.assertEqual(self.manifest()["publishConfig"]["registry"], "https://example.invalid")
        self.assertEqual(self.manifest()["publishConfig"]["access"], "public")
        self.assertIn("publishConfig.registry", result.stdout)

    def test_a_provenance_pin_is_dropped(self):
        # @swc/core ships publishConfig.provenance: true. npm prefers publishConfig over
        # the command line, so a republish would try to mint an attestation and fail.
        self.write_manifest({"name": "@demo/widget", "version": "1.0.0",
                             "publishConfig": {"access": "public", "provenance": True,
                                               "registry": "https://registry.npmjs.org/"}})
        result = self.prepare(self.spec())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("provenance", self.manifest()["publishConfig"])
        self.assertEqual(self.manifest()["publishConfig"]["access"], "public")
        self.assertIn("publishConfig.provenance", result.stdout)

    def test_generate_keeps_an_equal_registry_untouched(self):
        self.write_manifest({"name": "@demo/widget", "version": "1.0.0",
                             "publishConfig": {"registry": "https://example.invalid"}})
        result = self.prepare(self.spec())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("publishConfig.registry", result.stdout)

    def test_generate_writes_the_platform_fields(self):
        self.write_manifest({"name": "@demo/widget", "version": "1.0.0"})
        result = self.prepare(self.spec(main="widget.node", os="linux", cpu="riscv64",
                                        libc="glibc", engines={"node": "^20.19.0 || >=22.12.0"}))
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = self.manifest()
        self.assertEqual(manifest["main"], "widget.node")
        self.assertEqual(manifest["os"], ["linux"])
        self.assertEqual(manifest["cpu"], ["riscv64"])
        self.assertEqual(manifest["libc"], ["glibc"])
        self.assertEqual(manifest["engines"], {"node": "^20.19.0 || >=22.12.0"})

    def test_optional_dependencies_are_merged_and_never_trimmed(self):
        # Upstream ships 16 platform packages; adding riscv64 must not drop any.
        self.write_manifest({
            "name": "@demo/widget", "version": "1.0.0",
            "optionalDependencies": {"@demo/widget-linux-x64": "1.0.0",
                                     "@demo/widget-darwin-arm64": "1.0.0"},
        })
        result = self.prepare(self.spec(manifest="upstream",
                                       optional={"@demo/widget-linux-riscv64": "1.0.0"}))
        self.assertEqual(result.returncode, 0, result.stderr)
        deps = self.manifest()["optionalDependencies"]
        self.assertEqual(sorted(deps), ["@demo/widget-darwin-arm64",
                                       "@demo/widget-linux-riscv64",
                                       "@demo/widget-linux-x64"])
        self.assertEqual(deps["@demo/widget-linux-riscv64"], "1.0.0")

    def test_the_merge_is_idempotent(self):
        # The publish step rewrites the manifest of the tree it publishes from, so a
        # second run sees its own entry. Refusing that turned a re-run into a failure
        # ("did not grow") instead of a no-op.
        self.write_manifest({
            "name": "@demo/widget", "version": "1.0.0",
            "optionalDependencies": {"@demo/widget-linux-x64": "1.0.0",
                                     "@demo/widget-linux-riscv64": "1.0.0"},
        })
        spec = self.spec(manifest="upstream", optional={"@demo/widget-linux-riscv64": "1.0.0"})
        first = self.prepare(spec)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertNotIn("added", first.stdout)
        bytes_after_first = self.manifest()
        second = self.prepare(spec)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.manifest(), bytes_after_first)

    def test_upstream_shape_keeps_upstreams_other_platforms(self):
        self.write_manifest({
            "name": "@demo/widget", "version": "1.0.0",
            "optionalDependencies": {"@demo/widget-linux-x64": "1.0.0",
                                     "@demo/widget-darwin-arm64": "1.0.0"},
        })
        result = self.prepare(self.spec(manifest="upstream",
                                        optional={"@demo/widget-linux-riscv64": "1.0.0"}))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.manifest()["optionalDependencies"], {
            "@demo/widget-linux-x64": "1.0.0",
            "@demo/widget-darwin-arm64": "1.0.0",
            "@demo/widget-linux-riscv64": "1.0.0",
        })

    def test_optional_dependencies_replace_drops_the_foreign_platforms(self):
        # npm counts an optional dependency it cannot install as a failed optional
        # dependency, and npm 9 then creates no node_modules/.bin links at all - which is
        # how `@tloncorp/tlon-skill` installed on riscv64 ended up without `.bin/tlon`.
        # A recipe that says its package targets one platform keeps only its own.
        self.write_manifest({
            "name": "@demo/widget", "version": "1.0.0",
            "optionalDependencies": {"@demo/widget-linux-x64": "1.0.0",
                                     "@demo/widget-darwin-arm64": "1.0.0"},
        })
        result = self.prepare(self.spec(manifest="upstream",
                                        optional={"@demo/widget-linux-riscv64": "1.0.0"},
                                        optional_replace=True))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.manifest()["optionalDependencies"],
                         {"@demo/widget-linux-riscv64": "1.0.0"})
        self.assertIn("dropped 2 foreign platform(s)", result.stdout)

    def test_optional_dependencies_replace_is_idempotent(self):
        manifest = {
            "name": "@demo/widget", "version": "1.0.0",
            "optionalDependencies": {"@demo/widget-linux-x64": "1.0.0"},
        }
        self.write_manifest(manifest)
        spec = self.spec(manifest="upstream",
                         optional={"@demo/widget-linux-riscv64": "1.0.0"},
                         optional_replace=True)
        first = self.prepare(spec)
        self.assertEqual(first.returncode, 0, first.stderr)
        bytes_after_first = (self.dir / "package.json").read_bytes()
        second = self.prepare(spec)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual((self.dir / "package.json").read_bytes(), bytes_after_first)

    def test_upstream_shape_touches_only_what_the_recipe_declares(self):
        self.write_manifest({"name": "@demo/widget", "version": "1.0.0", "main": "widget.js"})
        result = self.prepare(self.spec(manifest="upstream", main="widget.node",
                                        cpu="riscv64", os="linux"))
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = self.manifest()
        self.assertEqual(manifest["main"], "widget.js")   # upstream keeps its entry point
        self.assertNotIn("os", manifest)                   # and its platform fields
        self.assertNotIn("cpu", manifest)

    def test_upstream_shape_refuses_a_name_mismatch(self):
        self.write_manifest({"name": "@demo/other", "version": "1.0.0"})
        result = self.prepare(self.spec(manifest="upstream"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("@demo/other", result.stderr)

    def test_template_shape_writes_the_resolved_manifest(self):
        spec = self.spec(manifest="template",
                         manifest_json={"name": "@demo/widget", "version": "1.0.0",
                                        "main": "widget.node", "files": ["widget.node"]},
                         readme_text="# `@demo/widget`\n")
        result = self.prepare(spec)
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = self.manifest()
        self.assertEqual(manifest["main"], "widget.node")
        self.assertEqual(manifest["files"], ["widget.node"])
        self.assertEqual((self.dir / "README.md").read_text(encoding="utf-8"),
                         "# `@demo/widget`\n")

    def test_shell_mode_emits_what_the_script_needs(self):
        result = self.run_helper(self.spec(kind="upstream-tarball",
                                           base={"url": "https://host/demo-1.0.0.tgz",
                                                 "integrity": "sha512-abc"},
                                           overlay=["prebuilds/linux-riscv64"]),
                                 "--shell")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("P_NAME='@demo/widget'", result.stdout)
        self.assertIn("P_REGISTRY='https://example.invalid'", result.stdout)
        self.assertIn("P_OVERLAY='prebuilds/linux-riscv64'", result.stdout)
        self.assertIn("P_BASE_INTEGRITY='sha512-abc'", result.stdout)

    def test_integrity_mode_verifies_the_base_tarball(self):
        tarball = Path(self.tmp.name) / "base.tgz"
        tarball.write_bytes(b"not really a tarball")
        digest = "sha512-" + base64.b64encode(hashlib.sha512(b"not really a tarball").digest()).decode()
        result = self.run_helper(self.spec(base={"url": "https://host/demo-1.0.0.tgz",
                                                "integrity": digest}),
                                 "--verify-integrity", str(tarball))
        self.assertEqual(result.returncode, 0, result.stderr)
        bad = self.run_helper(self.spec(base={"url": "https://host/demo-1.0.0.tgz",
                                             "integrity": "sha512-wrong"}),
                             "--verify-integrity", str(tarball))
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("integrity mismatch", bad.stderr)


class OverlaySourceResolutionTests(unittest.TestCase):
    """Where the build put an overlay source, and what the step does when it is not there.

    A wrapper package is laid out as a package-shaped directory (`dir: out/wrapper`), so a
    recipe naturally names its overlay files relative to that directory - while the step
    used to resolve every entry against the tree root only, which made bun and
    tlon-skill fail at publish time with `overlay source missing: src/<file>`. The entry's
    own directory is now a second candidate; an explicit `staged:published` pair still
    says exactly where to look.
    """

    STUB_NPM = PublishFailureIsolationTests.STUB_NPM

    def _workspace(self, overlay, staged, dir_name="out/wrapper"):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        base = root / "base.tgz"
        with tarfile.open(base, "w:gz") as tar:
            payload = json.dumps({"name": "@demo/wrapper", "version": "1.0.0"}).encode()
            info = tarfile.TarInfo("package/package.json")
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
        digest = "sha512-" + base64.b64encode(
            hashlib.sha512(base.read_bytes()).digest()
        ).decode()
        entry = {
            "role": "main", "name": "@demo/wrapper", "version": "1.0.0",
            "dir": dir_name, "kind": "upstream-tarball",
            "base": {"url": base.as_uri(), "integrity": digest},
            "overlay": overlay, "allow_overwrite": True,
            "manifest_shape": "upstream",
            "registry": "https://registry.example.net/repository/npm-local",
            "token_env": "NODE_AUTH_TOKEN",
        }
        recipe = {
            "upstream": {"repo": "https://github.com/example/demo", "ref": "v1.0.0"},
            "artifacts": {"path": "wrapper"},
            "npm_publish": [entry],
        }
        recipe_dir = root / "packages/demo/1.0.0"
        recipe_dir.mkdir(parents=True)
        target = rl.Target(pkg="demo", ver="1.0.0", path=recipe_dir)
        steps = root / "steps"
        steps.mkdir()
        (steps / "publish.sh").write_text(
            render.generate_publish(recipe, target, "wrapper", recipe_dir), encoding="utf-8"
        )
        shutil.copy(REPO_ROOT / "scripts" / "publish_manifest.mjs", steps / "manifest.mjs")
        if staged:
            path = root / "src" / staged
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("// staged by the build\n", encoding="utf-8")
        bin_dir = root / "bin"
        bin_dir.mkdir()
        stub = bin_dir / "npm"
        stub.write_text(self.STUB_NPM, encoding="utf-8")
        stub.chmod(0o755)
        return root, bin_dir

    def _run(self, root, bin_dir, extra_env=None):
        env = {
            "PATH": "%s:%s" % (bin_dir, os.environ.get("PATH", "")),
            "HOME": str(root / "home"),
            "SRC_DIR": "src",
            "PUBLISH_DRY_RUN": "1",
            "STUB_PACK_JSON": json.dumps({"demo": {
                "name": "demo", "version": "1.0.0", "filename": "demo-1.0.0.tgz",
                "integrity": "sha512-" + "A" * 64, "shasum": "a" * 40,
                "size": 1234, "unpackedSize": 4096, "files": [{"path": "bin/x.js"}],
            }}),
            "STUB_VIEW_JSON": "{}",
        }
        env.update(extra_env or {})
        return subprocess.run(
            ["bash", "steps/publish.sh"], cwd=root, env=env,
            capture_output=True, text=True,
        )

    def test_the_entrys_own_directory_is_a_candidate(self):
        root, bin_dir = self._workspace(overlay=["bin/x.js"], staged="out/wrapper/bin/x.js")
        result = self._run(root, bin_dir)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("overlay source: out/wrapper/bin/x.js (the entry's dir)", result.stdout)
        self.assertIn("overlay bin/x.js -> bin/x.js", result.stdout)

    def test_the_explicit_form_is_taken_literally(self):
        # `staged:published` names the tree path, so the entry's dir is not consulted -
        # even when a file of the same name sits there.
        root, bin_dir = self._workspace(
            overlay=["other/x.js:bin/x.js"], staged="other/x.js"
        )
        (root / "src" / "out" / "wrapper" / "bin").mkdir(parents=True, exist_ok=True)
        (root / "src" / "out" / "wrapper" / "bin" / "x.js").write_text("decoy\n", encoding="utf-8")
        result = self._run(root, bin_dir)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("overlay other/x.js -> bin/x.js", result.stdout)
        self.assertNotIn("the entry's dir", result.stdout)

    def test_a_missing_source_names_both_candidates(self):
        root, bin_dir = self._workspace(overlay=["bin/x.js"], staged=None)
        result = self._run(root, bin_dir)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("overlay source missing: src/bin/x.js", result.stdout)
        self.assertIn("also tried: src/out/wrapper/bin/x.js", result.stdout)
        self.assertIn("path/in/tree:path/in/package", result.stdout)


class PublishValidationTests(unittest.TestCase):
    """Recipes must not be able to describe a package that cannot exist."""

    def _target(self, root: Path) -> rl.Target:
        return rl.Target(pkg="demo", ver="1.0.0", path=root / "packages/demo/1.0.0")

    def _problems(self, root: Path, publish, **extra) -> list[str]:
        recipe = {
            "upstream": {"repo": "https://github.com/example/demo", "ref": "v1.0.0"},
            "artifacts": {"path": "*.node"},
            "npm_publish": publish,
        }
        recipe.update(extra)
        return rl.validate_stat(self._target(root), recipe)

    def test_binding_role_needs_a_platform(self):
        with tempfile.TemporaryDirectory() as tmp:
            problems = self._problems(Path(tmp), [{
                "role": "binding", "name": "@demo/binding", "version": "1.0.0", "dir": "out",
            }, {
                "role": "main", "name": "@demo/widget", "version": "1.0.0", "dir": ".",
            }])
        self.assertTrue(any("requires os and cpu" in problem for problem in problems))

    def test_base_must_be_the_upstream_tarball_of_this_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            problems = self._problems(Path(tmp), [{
                "role": "main", "name": "demo", "version": "1.0.0", "dir": ".",
                "kind": "upstream-tarball",
                "base": {"url": "https://host/other-9.9.9.tgz", "integrity": "sha512-abc"},
                "overlay": ["prebuilds/linux-riscv64"],
            }])
        self.assertTrue(any("must end with 'demo-1.0.0.tgz'" in p for p in problems))

    def test_optional_dependencies_replace_must_be_a_bool(self):
        with tempfile.TemporaryDirectory() as tmp:
            problems = self._problems(Path(tmp), [{
                "role": "main", "name": "demo", "version": "1.0.0", "dir": ".",
                "optional_dependencies": ["@demo/demo-linux-riscv64"],
                "optional_dependencies_replace": "yes",
            }, {
                "role": "binary", "name": "@demo/demo-linux-riscv64", "version": "1.0.0",
                "dir": ".", "os": "linux", "cpu": "riscv64", "main": "x.node",
            }])
        self.assertIn("optional_dependencies_replace must be true or false", " ".join(problems))

    def test_base_needs_an_integrity(self):
        with tempfile.TemporaryDirectory() as tmp:
            problems = self._problems(Path(tmp), [{
                "role": "main", "name": "demo", "version": "1.0.0", "dir": ".",
                "kind": "upstream-tarball",
                "base": {"url": "https://host/demo-1.0.0.tgz"},
                "overlay": ["prebuilds/linux-riscv64"],
            }])
        self.assertTrue(any("base.integrity is required" in p for p in problems))

    def test_overlay_must_stay_inside_the_source_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            problems = self._problems(Path(tmp), [{
                "role": "main", "name": "demo", "version": "1.0.0", "dir": ".",
                "kind": "upstream-tarball",
                "base": {"url": "https://host/demo-1.0.0.tgz", "integrity": "sha512-abc"},
                "overlay": ["../outside"],
            }])
        self.assertTrue(any("must stay inside the source tree" in p for p in problems))

    def test_optional_dependencies_must_name_a_platform_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            problems = self._problems(Path(tmp), [{
                "role": "main", "name": "@demo/widget", "version": "1.0.0", "dir": ".",
                "optional_dependencies": ["@demo/widget"],
            }, {
                "role": "main", "name": "@demo/widget", "version": "1.0.0", "dir": "other",
            }])
        self.assertTrue(any("is duplicated" in problem for problem in problems))

        with tempfile.TemporaryDirectory() as tmp:
            problems = self._problems(Path(tmp), [{
                "role": "main", "name": "@demo/widget", "version": "1.0.0", "dir": ".",
                "optional_dependencies": ["@demo/gone"],
            }])
        self.assertTrue(any("references unknown package" in problem for problem in problems))

    def test_manifest_shape_and_generate_manifest_are_mutually_exclusive(self):
        with tempfile.TemporaryDirectory() as tmp:
            problems = self._problems(Path(tmp), [{
                "role": "main", "name": "demo", "version": "1.0.0", "dir": ".",
                "manifest_shape": "upstream", "generate_manifest": True,
            }])
        self.assertTrue(any("set either manifest_shape or generate_manifest" in p
                            for p in problems))

    def test_manifest_template_must_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "packages/demo/1.0.0").mkdir(parents=True)
            problems = self._problems(Path(tmp), [{
                "role": "main", "name": "demo", "version": "1.0.0", "dir": ".",
                "manifest_shape": "template", "manifest_template": "templates/package.json",
            }])
        self.assertTrue(any("manifest_template not found" in problem for problem in problems))


class UpstreamIncrementTests(unittest.TestCase):
    """Upstream increments are patches for an upstream PR, never build-time patches.

    Two tracks must stay apart (.dsh/plan.md D34): patches/ changes the build and is
    applied by the composite action, upstream/ is documentation-grade and must never be
    applied. These tests pin both sides of that boundary.
    """

    def _target(self, root: Path) -> rl.Target:
        return rl.Target(pkg="demo", ver="1.0.0", path=root / "packages/demo/1.0.0")

    def _problems(self, root: Path, increments) -> list[str]:
        recipe = {
            "upstream": {"repo": "https://github.com/example/demo", "ref": "v1.0.0"},
            "artifacts": {"path": "*.node"},
            "npm_publish": [{
                "role": "main", "name": "demo", "version": "1.0.0", "dir": ".",
            }],
            "upstream_increments": increments,
        }
        return rl.validate_stat(self._target(root), recipe)

    def test_increments_must_live_under_upstream(self):
        with tempfile.TemporaryDirectory() as tmp:
            recipe = Path(tmp) / "packages/demo/1.0.0"
            (recipe / "patches").mkdir(parents=True)
            (recipe / "patches" / "riscv64.patch").write_text("diff\n", encoding="utf-8")
            problems = self._problems(Path(tmp), [{
                "patch": "patches/riscv64.patch", "touches": ["package.json"], "pr": "...",
            }])
        self.assertTrue(any("must live under 'upstream/'" in problem for problem in problems))

    def test_increments_need_touches_and_a_pr_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            recipe = Path(tmp) / "packages/demo/1.0.0"
            (recipe / "upstream").mkdir(parents=True)
            (recipe / "upstream" / "riscv64.patch").write_text("diff\n", encoding="utf-8")
            problems = self._problems(Path(tmp), [{"patch": "upstream/riscv64.patch"}])
        self.assertTrue(any("touches" in problem for problem in problems))
        self.assertTrue(any("pr is required" in problem for problem in problems))

    def test_the_generated_patch_step_never_applies_an_increment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            recipe = root / "packages/demo/1.0.0"
            (recipe / "patches").mkdir(parents=True)
            (recipe / "patches" / "build.patch").write_text("diff\n", encoding="utf-8")
            (recipe / "upstream").mkdir()
            (recipe / "upstream" / "riscv64.patch").write_text("diff\n", encoding="utf-8")
            (recipe / "commands").mkdir()
            (recipe / "commands" / "build").write_text("echo build\n", encoding="utf-8")
            (recipe / "commands" / "test").write_text("echo test\n", encoding="utf-8")
            (recipe / rl.STAT_FILE).write_text(textwrap.dedent("""
                upstream:
                  repo: https://github.com/example/demo
                  ref: v1.0.0
                artifacts:
                  path: "*.node"
                npm_publish:
                  - role: main
                    name: demo
                    version: 1.0.0
                    dir: .
                upstream_increments:
                  - patch: upstream/riscv64.patch
                    touches: [package.json]
                    pr: "add riscv64 to the build matrix"
            """).lstrip("\n"), encoding="utf-8")
            patches = [recipe / "patches" / "build.patch"]
            script = render.generate_patch(patches, "packages/demo/1.0.0")
        self.assertIn("patches/build.patch", script)
        self.assertNotIn("upstream/", script)


INCREMENT_PATCH = """\
Upstream-PR: teach the launcher what riscv64 is
Upstream-Repo: https://github.com/example/launcher
Upstream-Base: v1.0.0 (abc1234)
Upstream-Files: cli/launcher.js, cli/release.py

Why: the launcher refuses the target, and the release script has no row for it.

diff --git a/cli/launcher.js b/cli/launcher.js
--- a/cli/launcher.js
+++ b/cli/launcher.js
@@ -1,4 +1,5 @@
 const PLATFORMS = {
   "x86_64-unknown-linux-gnu": "@demo/launcher-linux-x64",
+  "riscv64gc-unknown-linux-gnu": "@demo/launcher-linux-riscv64",
   "aarch64-unknown-linux-gnu": "@demo/launcher-linux-arm64",
 };
diff --git a/cli/release.py b/cli/release.py
--- a/cli/release.py
+++ b/cli/release.py
@@ -1,3 +1,4 @@
 TARGETS = ["x86_64-unknown-linux-gnu"]
+TARGETS.append("riscv64gc-unknown-linux-gnu")
 MATRIX = {target: {} for target in TARGETS}
"""


class DerivedIncrementTests(unittest.TestCase):
    """``applies_as`` derives the build patch from upstream/, one copy only (§11.1).

    The increment is the increment: the published support list links what the build
    applies, so a mapped increment must land exactly where the build keeps the file, and
    a file the build does not need must be dropped rather than applied at a path that
    does not exist.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = TempRepo(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def stat(self, applies_as: str | None) -> str:
        lines = [
            "upstream:",
            "  repo: https://github.com/example/launcher",
            "  ref: v1.0.0",
            "",
            "artifacts:",
            '  path: "*.node"',
            "",
            "npm_publish:",
            "  - role: main",
            '    name: "@demo/launcher"',
            "    version: 1.0.0",
            "    dir: .",
            "    generate_manifest: true",
            "",
            "upstream_increments:",
            "  - patch: upstream/0001-riscv64-launcher.patch",
            "    touches: [cli/launcher.js, cli/release.py]",
            '    pr: "teach the launcher and the release matrix about riscv64"',
        ]
        if applies_as:
            lines += ["    applies_as:", f"      cli/launcher.js: {applies_as}"]
        return "\n".join(lines) + "\n"

    def recipe(self, applies_as: str | None = "out/wrapper/bin/launcher.js", build: str = "echo build"):
        recipe = self.repo.add_recipe(
            "@demo/launcher", "1.0.0", stat=self.stat(applies_as), build=build
        )
        (recipe / "upstream").mkdir()
        (recipe / "upstream" / "0001-riscv64-launcher.patch").write_text(
            INCREMENT_PATCH, encoding="utf-8"
        )
        return recipe

    def render(self):
        return render.render_target(
            self.repo.packages, "@demo/launcher", "1.0.0", Path(REAL_TEMPLATE), {}
        )

    def test_the_mapped_file_lands_where_the_build_keeps_it(self):
        self.recipe()
        rendered, scripts = self.render()
        script = scripts["patch"]
        self.assertIn("diff --git a/out/wrapper/bin/launcher.js", script)
        self.assertIn("+++ b/out/wrapper/bin/launcher.js", script)
        self.assertNotIn("cli/launcher.js", script)
        self.assertIn("apply patches", rendered)

    def test_the_unmapped_file_of_a_two_file_increment_is_dropped(self):
        self.recipe()
        _, scripts = self.render()
        self.assertNotIn("release.py", scripts["patch"])
        # ...and the published increment itself still names both files.
        self.assertIn("cli/release.py", INCREMENT_PATCH)

    def test_a_derived_increment_never_uses_three_way(self):
        # `git apply --3way` cannot merge a file that is not in the index, which is
        # exactly where a staged wrapper lives. The derived patch applies as it is.
        self.recipe()
        _, scripts = self.render()
        patch_step = scripts["patch"].split("# increment ")[1]
        self.assertNotIn("--3way", patch_step)

    def test_an_increment_only_recipe_still_gets_a_patch_step(self):
        self.recipe()
        rendered, scripts = self.render()
        self.assertIn("patch", scripts)
        self.assertIn("1 change(s)", scripts["patch"])

    def test_a_recipe_without_applies_as_records_only(self):
        self.recipe(applies_as=None)
        rendered, scripts = self.render()
        self.assertNotIn("patch", scripts)
        self.assertNotIn("apply patches", rendered)

    def test_a_mapping_that_matches_no_file_in_the_diff_is_an_error(self):
        with self.assertRaises(rl.RecipeError) as caught:
            rl.derive_increment_patch(
                "upstream/0001-riscv64-launcher.patch",
                INCREMENT_PATCH,
                {"cli/absent.js": "out/wrapper/bin/absent.js"},
            )
        self.assertIn("applies_as maps none of the files", str(caught.exception))

    def test_a_copied_or_renamed_file_cannot_be_derived(self):
        with self.assertRaises(rl.RecipeError) as caught:
            rl.derive_increment_patch(
                "upstream/0001.patch",
                "diff --git a/cli/a.js b/cli/b.js\n--- a/cli/a.js\n+++ b/cli/b.js\n",
                {"cli/a.js": "out/a.js"},
            )
        self.assertIn("copied or renamed", str(caught.exception))

    # --- validation ---------------------------------------------------------

    def problems(self, increment: dict) -> list[str]:
        recipe = {
            "upstream": {"repo": "https://github.com/example/launcher", "ref": "v1.0.0"},
            "artifacts": {"path": "*.node"},
            "npm_publish": [
                {"role": "main", "name": "@demo/launcher", "version": "1.0.0", "dir": "."}
            ],
            "upstream_increments": [increment],
        }
        target = rl.Target(pkg="@demo/launcher", ver="1.0.0", path=Path(self.tmp.name))
        (Path(self.tmp.name) / "upstream").mkdir(exist_ok=True)
        (Path(self.tmp.name) / "upstream" / "0001.patch").write_text("diff\n", encoding="utf-8")
        return rl.validate_stat(target, recipe)

    def increment(self, **extra) -> dict:
        return {
            "patch": "upstream/0001.patch",
            "touches": ["cli/launcher.js"],
            "pr": "teach the launcher about riscv64",
            **extra,
        }

    def test_applies_as_must_name_a_file_the_increment_touches(self):
        problems = self.problems(
            self.increment(applies_as={"cli/other.js": "out/other.js"})
        )
        self.assertTrue(any("which touches does not list" in problem for problem in problems))

    def test_applies_as_paths_must_be_relative_and_space_free(self):
        problems = self.problems(
            self.increment(applies_as={"cli/launcher.js": "/abs/launcher.js"})
        )
        self.assertTrue(any("must be relative" in problem for problem in problems))
        self.assertTrue(
            any("whitespace" in problem for problem in self.problems(
                self.increment(applies_as={"cli/launcher.js": "out/my launcher.js"})
            ))
        )

    def test_applies_as_must_be_a_mapping(self):
        problems = self.problems(self.increment(applies_as=["cli/launcher.js"]))
        self.assertTrue(any("must be a non-empty mapping" in problem for problem in problems))

    def test_pr_state_is_an_enum(self):
        problems = self.problems(self.increment(pr_state="maybe"))
        self.assertTrue(any("pr_state" in problem for problem in problems))
        self.assertEqual(self.problems(self.increment(pr_state="filed")), [])

    # --- running the generated step -----------------------------------------

    def _run_patch(self, skip_layout: bool) -> subprocess.CompletedProcess:
        """Run the rendered patch step against a tree the increment maps onto."""
        self.recipe()
        _, scripts = self.render()
        root = Path(self.tmp.name)
        (root / "steps").mkdir()
        (root / "steps" / "patch.sh").write_text(scripts["patch"], encoding="utf-8")
        target = root / "src" / "out" / "wrapper" / "bin" / "launcher.js"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            'const PLATFORMS = {\n  "x86_64-unknown-linux-gnu": "@demo/launcher-linux-x64",\n'
            '  "aarch64-unknown-linux-gnu": "@demo/launcher-linux-arm64",\n};\n',
            encoding="utf-8",
        )
        if skip_layout:
            # The build tree has no `.git` of its own and sits inside a checkout: git
            # resolves the patch path against the outer work tree, where it does not
            # exist, and exits 0 having applied nothing.
            subprocess.run(["git", "init", "-q", str(root)], check=True)
        else:
            subprocess.run(["git", "init", "-q", str(root / "src")], check=True)
        return subprocess.run(
            ["bash", "steps/patch.sh"], cwd=root, capture_output=True, text=True
        )

    def test_the_generated_step_applies_the_increment(self):
        result = self._run_patch(skip_layout=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("derived from upstream/", result.stdout)
        patched = (Path(self.tmp.name) / "src/out/wrapper/bin/launcher.js").read_text(
            encoding="utf-8"
        )
        self.assertIn('"riscv64gc-unknown-linux-gnu": "@demo/launcher-linux-riscv64"', patched)

    def test_a_skipped_application_fails_the_step(self):
        result = self._run_patch(skip_layout=True)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("was skipped, not applied", result.stderr)
        self.assertIn("Skipped patch", result.stderr)

    def test_a_fork_build_is_recorded_without_a_patch(self):
        # bun's platform payload is built outside upstream, so there is nothing to submit
        # and nothing to patch: the entry records where the artifact comes from instead.
        recipe = {
            "upstream": {"repo": "https://github.com/oven-sh/bun", "ref": "bun-v1.4.5"},
            "source": {
                "url": "https://github.com/fork/bun-riscv64/releases/download/v1.4.5/bun.tar.gz",
                "sha256": "1" * 64,
            },
            "artifacts": {"path": "out/*.js"},
            "npm_publish": [{"role": "main", "name": "bun", "version": "1.4.5", "dir": "."}],
            "upstream_increments": [
                {"pr": "no upstream path: the payload is built by a fork", "pr_state": "none"}
            ],
        }
        target = rl.Target(pkg="bun", ver="1.4.5", path=Path(self.tmp.name))
        self.assertEqual(rl.validate_stat(target, recipe), [])
        self.assertEqual(
            rl.fork_build_source(recipe),
            {
                "kind": rl.FORK_SOURCE_KIND,
                "url": recipe["source"]["url"],
                "sha256": recipe["source"]["sha256"],
            },
        )
        del recipe["source"]
        problems = rl.validate_stat(target, recipe)
        self.assertTrue(any("declares no source.url" in problem for problem in problems))

    def test_a_fork_build_that_lists_files_is_refused(self):
        recipe = {
            "source": {"url": "https://example.invalid/bun.tar.gz", "sha256": "1" * 64},
            "artifacts": {"path": "out/*.js"},
            "npm_publish": [{"role": "main", "name": "bun", "version": "1.4.5", "dir": "."}],
            "upstream_increments": [
                {
                    "touches": ["package/install.js"],
                    "pr": "no upstream path",
                    "pr_state": "none",
                }
            ],
        }
        target = rl.Target(pkg="bun", ver="1.4.5", path=Path(self.tmp.name))
        problems = rl.validate_stat(target, recipe)
        self.assertTrue(any("must be empty without a patch" in problem for problem in problems))

    def test_a_valid_applies_as_is_accepted(self):
        self.assertEqual(
            self.problems(
                self.increment(applies_as={"cli/launcher.js": "out/wrapper/bin/launcher.js"})
            ),
            [],
        )


class GeneratedScriptSyntaxTests(unittest.TestCase):
    """Every generated script must at least be valid bash (L0 gate)."""

    def test_generated_scripts_pass_bash_syntax_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "action"
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/render.py",
                    "--pkg",
                    "bufferutil",
                    "--ver",
                    "4.2.0",
                    "--out-dir",
                    str(out),
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            scripts = sorted((out / "steps").glob("*.sh"))
            self.assertTrue(scripts, "no scripts were generated")
            for script in scripts:
                check = subprocess.run(
                    ["bash", "-n", str(script)], capture_output=True, text=True
                )
                self.assertEqual(check.returncode, 0, f"{script}: {check.stderr}")

    def test_action_yml_is_self_consistent(self):
        import yaml

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "action"
            subprocess.run(
                [
                    sys.executable,
                    "scripts/render.py",
                    "--pkg",
                    "bufferutil",
                    "--ver",
                    "4.2.0",
                    "--out-dir",
                    str(out),
                ],
                cwd=REPO_ROOT,
                check=True,
                capture_output=True,
            )
            action = yaml.safe_load((out / "action.yml").read_text(encoding="utf-8"))
            self.assertEqual(action["runs"]["using"], "composite")
            # Every script the action mentions must exist, and every generated
            # script must be mentioned: a stale reference is a broken action.
            referenced = {
                line.split("/steps/")[-1].rstrip('"')
                for line in (out / "action.yml").read_text(encoding="utf-8").splitlines()
                if "/steps/" in line
            }
            on_disk = {script.name for script in (out / "steps").glob("*.sh")}
            self.assertEqual(referenced, on_disk, f"referenced {referenced}, on disk {on_disk}")


    def test_the_manifest_helper_and_template_are_valid(self):
        # Both are real files now, so they can be checked without rendering anything.
        helper = REPO_ROOT / "scripts/publish_manifest.mjs"
        node = shutil.which("node")
        if node:
            check = subprocess.run([node, "--check", str(helper)], capture_output=True, text=True)
            self.assertEqual(check.returncode, 0, check.stderr)
        template = REPO_ROOT / "scripts/publish_template.sh"
        check = subprocess.run(["bash", "-n", str(template)], capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stderr)

    def test_the_rendered_action_carries_the_helper_next_to_the_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "action"
            subprocess.run(
                [sys.executable, "scripts/render.py", "--pkg", "bufferutil", "--ver", "4.2.0",
                 "--out-dir", str(out)],
                cwd=REPO_ROOT, check=True, capture_output=True,
            )
            self.assertTrue((out / "steps/manifest.mjs").is_file())

class AddonLinkageTests(unittest.TestCase):
    """The addons must not depend on the build machine's own node library.

    Measured 2026-12-16 on x86 against a distribution node (the same shape as the glibc
    toolchain image): Debian's ``/usr/bin/node-gyp`` patches ``addon.gypi`` to pass
    ``-lnode`` for every Linux addon, so the produced ``.node`` carries
    ``NEEDED libnode.so.<abi>`` and cannot load on a host whose node is the official,
    monolithic build - or on the same host after its distro node is upgraded. The same
    sources built with node-gyp from npm carry only ``NEEDED libc.so.6`` and load under
    both. These two recipes are the ones node-gyp builds, so both properties are pinned
    here: build with npm's node-gyp, and refuse an artifact that still names libnode.
    """

    RECIPES = [("bufferutil", "4.2.0"), ("utf-8-validate", "6.0.6")]

    def build_script(self, pkg: str, ver: str) -> str:
        return (REPO_ROOT / "packages" / pkg / ver / "commands/build").read_text(encoding="utf-8")

    def test_each_gyp_build_installs_node_gyp_from_npm(self):
        for pkg, ver in self.RECIPES:
            body = self.build_script(pkg, ver)
            with self.subTest(recipe=f"{pkg}@{ver}"):
                self.assertIn("npm install -g --prefix \"$GYP_HOME\" node-gyp", body)
                # ...and the build uses that copy, not the image's patched one.
                self.assertIn('"$GYP" rebuild', body)
                self.assertNotIn("\nnode-gyp rebuild", body)

    def test_each_verify_step_takes_the_abi_from_the_wrapper(self):
        """The ABI that ran is the wrapper's call, not a reading of the file name.

        Measured on hardware 2026-12-16: parsing ``basename "$binding"`` as
        ``${x##*.}`` then ``${x%%.*}`` turns ``bufferutil.glibc.node`` into ``node``, so
        both companion ABIs were reported "execution is out of scope" although the
        glibc one had just loaded. The wrapper already detects the host libc for its own
        unverified list, so that value is used and the name is only a fallback.
        """
        for pkg, ver in self.RECIPES:
            body = (REPO_ROOT / "packages" / pkg / ver / "commands/verify").read_text(encoding="utf-8")
            with self.subTest(recipe=f"{pkg}@{ver}"):
                self.assertIn('executed_abi="${PHYSICAL_HOST_LIBC:-}"', body)
                # Fallback order matters: strip the extension before reading the segment.
                index = body.index('executed_abi="${PHYSICAL_HOST_LIBC:-}"')
                self.assertIn('executed_abi="${executed_abi%.node}"', body[index:])
                self.assertLess(
                    body.index('executed_abi="${executed_abi%.node}"'),
                    body.index('executed_abi="${executed_abi##*.}"'),
                )

    def test_each_gyp_build_refuses_a_libnode_link(self):
        for pkg, ver in self.RECIPES:
            body = self.build_script(pkg, ver)
            with self.subTest(recipe=f"{pkg}@{ver}"):
                self.assertIn("NEEDED.*libnode", body)
                # The assertion has to be an error, not a note in the log.
                index = body.index("NEEDED.*libnode")
                self.assertIn("exit 1", body[index:])


class CodexDaemonPatchTests(unittest.TestCase):
    """The daemon exclusion has to be applied, not merely declared.

    Increments whose files a published package carries are derived into the patch step;
    this one changes a Rust source file instead, so the recipe declares it and the build
    applies it. Both halves are pinned here, because either alone reads as "fixed" while
    the shipped binary stays unpatched - and the failure it prevents only shows up on the
    second launch of the TUI, on hardware.
    """

    RECIPE = REPO_ROOT / "packages" / "@openai" / "codex" / "0.174.0"

    def test_the_patch_declares_only_the_tui_file(self):
        patch = (self.RECIPE / "upstream" / "0002-riscv64-embedded-only.patch").read_text(encoding="utf-8")
        header = patch.split("diff --git", 1)[0]
        self.assertIn("packaged daemon", header)
        files = [line for line in header.splitlines() if line.startswith("Upstream-Files:")]
        self.assertEqual(len(files), 1, files)
        self.assertIn("codex-rs/tui/src/daemon_startup.rs", files[0])
        # The change is the exclusion arm plus the predicate it calls.
        self.assertIn("else if !packaged_daemon_available()", patch)
        self.assertIn("fn packaged_daemon_available() -> bool", patch)
        self.assertIn('cfg!(target_arch = "riscv64")', patch)

    def test_the_stat_declares_it_and_the_build_applies_it(self):
        stat = (self.RECIPE / rl.STAT_FILE).read_text(encoding="utf-8")
        self.assertIn("upstream/0002-riscv64-embedded-only.patch", stat)
        self.assertIn("codex-rs/tui/src/daemon_startup.rs", stat)
        build = (self.RECIPE / "commands" / "build").read_text(encoding="utf-8")
        self.assertIn('git apply -p1 "$daemon_patch"', build)
        # The build proves the change reached the checkout, not just that git exited 0.
        self.assertIn('grep -q "packaged_daemon_available"', build)


class GoldenTests(unittest.TestCase):
    """Snapshot the rendered actions so rendering drift is visible in review.

    Two recipes are pinned on purpose: bufferutil is the single-package shape and
    rolldown is the two-package shape, so the parts of the renderer that only differ
    between them (publish ordering, manifest sources, template substitution) cannot
    change unnoticed.
    """

    CASES = [("bufferutil", "4.2.0"), ("rolldown", "1.3.3")]
    GOLDEN_ROOT = REPO_ROOT / "tests/golden"

    def _render(self, pkg: str, ver: str, target: Path) -> None:
        result = subprocess.run(
            [
                sys.executable,
                "scripts/render.py",
                "--pkg",
                pkg,
                "--ver",
                ver,
                "--out-dir",
                str(target),
                "--steps-dir",
                ".rendered/action",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_render_matches_golden(self):
        import difflib

        for pkg, ver in self.CASES:
            golden_root = self.GOLDEN_ROOT / f"{pkg}-{ver}"
            with self.subTest(recipe=f"{pkg}@{ver}"), tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / "action"
                self._render(pkg, ver, target)

                # The file *sets* have to match in both directions: a step file the
                # renderer newly emits is exactly the kind of change a golden file
                # comparison alone would miss.
                expected_names = {p.name for p in (golden_root / "steps").iterdir() if p.is_file()}
                actual_names = {p.name for p in (target / "steps").iterdir() if p.is_file()}
                self.assertEqual(
                    expected_names,
                    actual_names,
                    f"steps/ differs from {golden_root.name}/steps; regenerate with "
                    "`python3 tests/regen_golden.py` and review the diff",
                )

                pairs = [(golden_root / "action.yml", target / "action.yml")]
                pairs += [(golden_root / "steps" / name, target / "steps" / name)
                          for name in sorted(expected_names)]
                for golden, actual in pairs:
                    self.assertTrue(golden.is_file(), f"missing golden {golden}")
                    expected = golden.read_text(encoding="utf-8")
                    got = actual.read_text(encoding="utf-8")
                    if expected != got:
                        diff = "".join(
                            difflib.unified_diff(
                                expected.splitlines(keepends=True),
                                got.splitlines(keepends=True),
                                fromfile=f"golden/{golden.name}",
                                tofile=f"rendered/{actual.name}",
                            )
                        )
                        self.fail(
                            "rendered output differs from the golden files; if the "
                            "change is intended run `python3 tests/regen_golden.py` "
                            f"and review the diff:\n{diff}"
                        )


class MirrorWiringTests(unittest.TestCase):
    """The npm wiring the renderer hands to containers (.dsh/plan.md D43).

    The address of a registry belongs in mirrors.yml, not in a recipe, a template or a
    generated snippet: a copy in the repository would be the second source of truth that
    keeps the plan from working after a mirror moves. These tests pin where each value
    comes out, and - just as important - where it must not appear.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = TempRepo(self.root)
        self.repo.add_recipe("demo", "1.0.0")

    def tearDown(self):
        self.tmp.cleanup()

    def render(self):
        return render.render_target(
            self.repo.packages, "demo", "1.0.0", REAL_TEMPLATE, {}
        )

    def action(self):
        rendered, _ = self.render()
        return yaml.safe_load(rendered), rendered

    def steps(self):
        return {step.get("name"): step for step in self.action()[0]["runs"]["steps"]}

    def rewrite_mirrors(self, mutate):
        path = self.root / "mirrors.yml"
        path.write_text(mutate(path.read_text(encoding="utf-8")), encoding="utf-8")

    def test_every_container_run_that_installs_gets_the_wiring(self):
        steps = self.steps()
        wiring = (
            "-e npm_config_registry=",
            "-e npm_config_userconfig=/w/.container-home/.npmrc",
            "-e RUYI_NPM_DEPENDENCIES=",
            "-e RUYI_NPM_BASELINE=",
        )
        for name in ("fetch upstream source", "build", "test"):
            body = steps[name]["run"]
            for flag in wiring:
                self.assertIn(flag, body, f"{name} must be handed {flag}")

    def test_the_npmrc_is_written_before_any_step_runs(self):
        steps = self.steps()
        prepare = steps["prepare toolchain"]["run"]
        self.assertIn('.container-home/.npmrc', prepare)
        self.assertIn(
            "registry=https://forgestash.artifact.yuantu.ac.cn/repository/npm-riscv-group",
            prepare,
        )
        # Written by the first step, and every consumer runs after it.
        first = list(steps)[0]
        self.assertEqual(first, "prepare toolchain")

    def test_the_npmrc_follows_the_wiring_file(self):
        # A mirror move is a change to mirrors.yml, never to the template or a recipe.
        self.rewrite_mirrors(
            lambda text: text.replace(
                "https://forgestash.artifact.yuantu.ac.cn/repository/npm-riscv-group",
                "https://mirror.example.com/npm",
            )
        )
        _, rendered = self.action()
        self.assertIn("registry=https://mirror.example.com/npm", rendered)
        self.assertNotIn("registry=https://forgestash", rendered)

    def test_the_publish_registry_reaches_the_test_step_only(self):
        # Where a package is published cannot change the artifact, so it must not enter
        # the steps the build key hashes (D16); the test step needs it because it renders
        # the manifest a recipe asserts on (D43-M7).
        steps = self.steps()
        self.assertIn("-e RUYI_NPM_PUBLISH=", steps["test"]["run"])
        for name in ("fetch upstream source", "build"):
            self.assertNotIn("RUYI_NPM_PUBLISH", steps[name]["run"])

    def test_the_generated_npm_route_reads_the_baseline_from_the_wiring(self):
        # The npm route fetches upstream's tarball, so it is a baseline consumer. A
        # literal address would be a copy that stops moving; the variable is required,
        # so a missing one fails loudly instead of quietly reading the wrong registry.
        self.repo.add_recipe(
            "demo",
            "1.0.0",
            stat=STAT_TEMPLATE.format(ver="1.0.0", name="@demo/demo")
            + '\nnpm:\n  name: "@demo/demo"\n  version: 1.0.0\n',
        )
        _, scripts = self.render()
        fetch = scripts["fetch"]
        self.assertIn("RUYI_NPM_BASELINE", fetch)
        self.assertNotIn("registry.npmjs.org", fetch)
        self.assertIn("sha512-*", fetch)  # the checksum guard is still there

    def test_a_pinned_npm_registry_still_renders_as_a_literal(self):
        # A recipe naming its own registry is pinning a specific release, which is
        # exactly when a literal belongs in the generated script.
        self.repo.add_recipe(
            "demo",
            "1.0.0",
            stat=STAT_TEMPLATE.format(ver="1.0.0", name="@demo/demo")
            + '\nnpm:\n  name: "@demo/demo"\n  version: 1.0.0\n'
            + "  registry: https://pinned.example.com/npm\n",
        )
        _, scripts = self.render()
        self.assertIn("https://pinned.example.com/npm", scripts["fetch"])
        self.assertNotIn("RUYI_NPM_BASELINE", scripts["fetch"])

    def test_no_credential_code_without_a_credential(self):
        _, rendered = self.action()
        self.assertNotIn("_authToken", rendered)

    def test_a_credential_writes_the_line_npm_expands(self):
        # npm expands the variable itself, so the file holds the name and the runtime
        # holds the value - the same shape scripts/auth_function.sh writes for
        # publishing. The block is executed here rather than pattern-matched, because
        # what matters is what ends up in the file.
        self.rewrite_mirrors(
            lambda text: text.replace(
                '    auth: none\n    token_env: ""',
                "    auth: token\n    token_env: NPM_READ_TOKEN",
            )
        )
        action, _ = self.action()
        prepare = action["runs"]["steps"][0]["run"]
        start = prepare.index('npmrc="$GITHUB_WORKSPACE/.container-home/.npmrc"')
        stop = prepare.index('echo "npm dependencies')
        script = (
            "set -euo pipefail\n"
            + f'GITHUB_WORKSPACE="{self.root / "workspace"}"\n'
            + 'mkdir -p "$GITHUB_WORKSPACE/.container-home"\n'
            + prepare[start:stop]
            + '\ncat "$npmrc"\n'
        )
        result = subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            env={**os.environ, "NPM_READ_TOKEN": "s3cret"},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.strip().splitlines()
        self.assertEqual(
            lines[0],
            "registry=https://forgestash.artifact.yuantu.ac.cn/repository/npm-riscv-group",
        )
        self.assertEqual(
            lines[1],
            "//forgestash.artifact.yuantu.ac.cn/repository/npm-riscv-group/"
            ":_authToken=${NPM_READ_TOKEN}",
        )
        # And every rendered step is still syntactically valid shell.
        for step in action["runs"]["steps"]:
            body = textwrap.dedent(step["run"])
            checked = subprocess.run(["bash", "-n"], input=body, text=True, capture_output=True)
            self.assertEqual(checked.returncode, 0, f"{step['name']}: {checked.stderr}")

    def test_a_missing_wiring_file_fails_instead_of_guessing(self):
        (self.root / "mirrors.yml").unlink()
        with self.assertRaises(render.RenderError) as raised:
            self.render()
        self.assertIn("mirrors.yml", str(raised.exception))
        self.assertIn("demo@1.0.0", str(raised.exception))

    def test_the_wiring_is_exposed_as_variables(self):
        # A snippet cannot see the renderer's variables, so the values reach it through
        # container environment; the template is the one place that spells out the names.
        target = rl.find_target(self.repo.packages, "demo", "1.0.0")
        variables, _ = render.build_variables(
            target,
            rl.load_stat(target),
            rl.resolve_layers(self.repo.packages, target),
            "packages/demo/1.0.0",
            ".rendered/demo/1.0.0",
            "action.template.yml",
            mo.load(self.root),
        )
        wiring = mo.load(self.root)
        self.assertEqual(variables["mirror.npm.dependencies"], wiring.npm.dependencies)
        self.assertEqual(variables["mirror.npm.baseline"], wiring.npm.baseline)
        self.assertEqual(variables["mirror.npm.userconfig"], "/w/.container-home/.npmrc")
        # No credential is declared by default, so the template's credential block is
        # dropped entirely rather than rendering an empty line.
        self.assertFalse(variables["mirror.npm.credential"])
        self.assertEqual(
            variables["npm.publish.registry"],
            "https://forgestash.artifact.yuantu.ac.cn/repository/npm-riscv-local/",
        )


class RepoIntegrationTests(unittest.TestCase):
    def test_check_all_passes_for_the_real_repository(self):
        result = subprocess.run(
            [sys.executable, "scripts/render.py", "--check-all"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[ OK ]", result.stdout)


class SharedLayerTests(unittest.TestCase):
    """rolldown shares one copy of every step across its releases (§4).

    Two versions of the same upstream project differ in their pins and in what they
    check, not in how they fetch, build or run. What makes that possible here:
    ``common/`` holds the snippets, the version directory holds the pins (``fetch.env``)
    and its release-specific fragments (``tests/extra-test.sh``), and the shared snippet
    sources the fragment when it exists. The tests below exist because each half is
    individually plausible and together they are the thing that must not drift: a pin
    file nobody reads, a fragment nobody sources, a version literal creeping back into
    the shared script.
    """

    PACKAGE = REPO_ROOT / "packages" / "rolldown"
    VERSIONS = ("1.3.3", "1.4.0")

    def layers(self, version: str):
        target = rl.find_target(self.PACKAGE.parent, "rolldown", version)
        return rl.resolve_layers(self.PACKAGE.parent, target)

    def test_every_step_comes_from_the_common_layer(self):
        for version in self.VERSIONS:
            layers = self.layers(version)
            with self.subTest(version=version):
                self.assertEqual(layers.problems, [])
                for name in ("fetch", "build", "test", "verify"):
                    self.assertIn(name, layers.commands)
                    self.assertEqual(
                        layers.commands[name].parent,
                        self.PACKAGE / "common" / "commands",
                        f"{name} for {version} is not the shared one",
                    )
                # Nothing left over in the version layer: a second copy would be the
                # duplication this merge exists to remove, and it would silently win.
                self.assertFalse((self.PACKAGE / version / "commands").exists())

    def test_the_shared_snippets_carry_no_version_of_their_own(self):
        # Comments may name a release to explain a measurement (that is how this
        # repository records what it saw). Code may not: a version inside the shared
        # snippet means the pin moved back in, and the next release would need a copy.
        def code_only(text: str) -> str:
            return "\n".join(
                line for line in text.splitlines() if not line.lstrip().startswith("#")
            )

        for name in ("fetch", "build", "test", "verify"):
            text = (self.PACKAGE / "common" / "commands" / name).read_text(encoding="utf-8")
            live = code_only(text)
            with self.subTest(snippet=name):
                for version in self.VERSIONS:
                    self.assertNotIn("v" + version, live, f"{name} names v{version}")
                    self.assertNotIn(f"rolldown-{version}", live, f"{name} names {version}")
                    self.assertNotIn(f'"${version}"', live)

    def test_the_shared_build_asks_rustup_for_the_target_not_the_version(self):
        """The trap: `rustup show active-toolchain` honours rust-toolchain.toml.

        Comparing the pin against it always answers "already selected", so the branch
        carrying `--target` never ran and rustup's own lazy auto-install brought only the
        host std - both ABIs of v1.4.0 then stopped at the first crate with "can't find
        crate for `core`". What the build needs is the target's std, so it asks for that.
        """
        text = (self.PACKAGE / "common" / "commands" / "build").read_text(encoding="utf-8")
        # Live lines only: the comment explains the trap by naming it.
        live = "\n".join(
            line for line in text.splitlines() if not line.lstrip().startswith("#")
        )
        self.assertIn('rustup target list --installed --toolchain "$toolchain"', live)
        self.assertIn('--target "$TARGET" --no-self-update', live)
        self.assertNotIn("rustup show active-toolchain", live)

    def test_each_version_pins_its_own_wrapper_digest(self):
        for version in self.VERSIONS:
            pin = (self.PACKAGE / version / "fetch.env").read_text(encoding="utf-8")
            with self.subTest(version=version):
                match = re.search(r"GLUE_SHA512=([0-9a-f]{128})", pin)
                self.assertIsNotNone(match, "a sha512 pin is missing")
        digests = {
            version: re.search(
                r"GLUE_SHA512=([0-9a-f]{128})",
                (self.PACKAGE / version / "fetch.env").read_text(encoding="utf-8"),
            ).group(1)
            for version in self.VERSIONS
        }
        self.assertEqual(len(set(digests.values())), len(digests), "the releases share a digest")

    def test_the_shared_steps_source_the_release_fragments(self):
        test_snippet = (self.PACKAGE / "common" / "commands" / "test").read_text(encoding="utf-8")
        verify_snippet = (self.PACKAGE / "common" / "commands" / "verify").read_text(encoding="utf-8")
        self.assertIn('. "$recipe_dir/tests/extra-test.sh"', test_snippet)
        self.assertIn('. "$RECIPE_DIR/tests/extra-verify.sh"', verify_snippet)

        # v1.4.0 has them (the vite checks); v1.3.3 does not, and the shared steps must
        # then run exactly the suite that predates the merge.
        for name in ("extra-test.sh", "extra-verify.sh"):
            with self.subTest(fragment=name):
                self.assertTrue((self.PACKAGE / "1.4.0" / "tests" / name).is_file())
                self.assertFalse((self.PACKAGE / "1.3.3" / "tests" / name).exists())
                fragment = self.PACKAGE / "1.4.0" / "tests" / name
                result = subprocess.run(
                    ["bash", "-n", str(fragment)], capture_output=True, text=True
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_release_checks_are_not_inlined_again(self):
        # The rendered 1.4.0 test step must call the fragment; if the vite block ever
        # moves back into the shared snippet, this fails and the merge is undone.
        out = self.tmp_render("1.4.0")
        rendered = (out / "steps" / "test.sh").read_text(encoding="utf-8")
        self.assertIn('tests/extra-test.sh', rendered)
        self.assertNotIn("VITE_VERSION", rendered)
        rendered_1_3_3 = (self.tmp_render("1.3.3") / "steps" / "test.sh").read_text(encoding="utf-8")
        self.assertIn('tests/extra-test.sh', rendered_1_3_3)

    def tmp_render(self, version: str) -> Path:
        import tempfile

        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        out = Path(directory)
        subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts" / "render.py"),
                "--pkg",
                "rolldown",
                "--ver",
                version,
                "--out-dir",
                str(out),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        return out


if __name__ == "__main__":
    unittest.main()
