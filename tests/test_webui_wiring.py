"""How the web UI bundle travels from the x64 build to the riscv64 payload (S6b).

The mechanism has three parts and each one has a way of going quiet if it is edited wrong:

  * the bundle arrives by a **file convention** (`/w/webui` beside the source tree), not by an
    environment variable - so `commands/build` must not grow a second way in;
  * it is **verified** (version and digests) before the eleven-minute compile, not after;
  * `WEBUI_REQUIRED` is one switch in **two** files, and a payload without the page is only
    acceptable while that switch is 0 - it is flipped after the CI job has run green, so the
    two constants disagreeing is how "no UI" silently becomes permanent.

This file is about the wiring, not about the bundle format: `tests/test_webui_bundle.py`
covers the tool that does the verifying.
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import yaml  # noqa: E402

RECIPE = REPO_ROOT / "packages" / "opencode" / "2.6.3"
FETCH = RECIPE / "commands" / "fetch"
BUILD = RECIPE / "commands" / "build"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "build.yml"
WORKFLOW_PUBLISH = REPO_ROOT / ".github" / "workflows" / "webui-publish.yml"
DRIVER = REPO_ROOT / "scripts" / "build_webui.sh"
PUBLISH_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "webui-publish.yml"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def required_switch(text: str) -> str:
    match = re.search(r"^WEBUI_REQUIRED=(\d+)$", text, re.MULTILINE)
    assert match, "no WEBUI_REQUIRED constant"
    return match.group(1)


class WebUiWiringTests(unittest.TestCase):
    def test_the_bundle_arrives_by_a_file_convention_not_an_environment_variable(self) -> None:
        for path in (FETCH, BUILD):
            text = read(path)
            for name in ("OPENCODE_WEB_DIR", "OPENCODE_WEBUI_DIR", "OPENCODE_WEBUI_REQUIRED"):
                self.assertNotIn(
                    f"${{{name}",
                    text,
                    f"{path.name} expands {name}: the second way in is a second thing to keep right",
                )
                self.assertNotIn(f'"${name}"', text, f"{path.name} expands {name}")
        self.assertIn('dropped="$SRC_DIR/../webui"', read(FETCH))
        self.assertIn('WEBUI_DIR="$OUT_DIR/work/webui"', read(BUILD))

    def test_the_bundle_is_verified_against_the_recipe_version(self) -> None:
        for path in (FETCH, BUILD):
            text = read(path)
            self.assertIn("scripts/webui_bundle.py", text)
            self.assertIn('--expect-version "$VERSION"', text, f"{path.name} does not check the version")

    def test_the_skip_switch_is_one_value_in_two_files_and_on(self) -> None:
        # 0 = a headless payload is acceptable and says so; 1 = no bundle, no build. Both files
        # read it, so letting them drift would either fail a build that should pass or, worse,
        # publish a payload whose only UI is a 404 without anyone deciding that.
        #
        # It was 0 for exactly one pipeline run, and that run published a headless payload: the
        # artifact had been downloaded into src/, which fetch deletes. Measured lesson - the
        # switch is 1, so the next such mistake fails the build instead of shipping a 404.
        self.assertEqual(required_switch(read(FETCH)), required_switch(read(BUILD)))
        self.assertEqual(required_switch(read(BUILD)), "1", "a headless payload must fail the build, not pass quietly")

    def test_the_bundle_is_a_package_now_not_a_job(self) -> None:
        """The hand-off job is gone because the bundle is pinned by digest.

        While it existed, `needs` is per job, so *every* recipe waited 20-35 minutes for an x64
        job that only opencode's leg needed. The pin is what removes that wait: fetch pulls the
        package from the group in seconds (measured: 0.8 s for 40.5 MB).
        """
        workflow = yaml.safe_load(read(WORKFLOW))
        self.assertNotIn("webui", workflow["jobs"], "the x64 hand-off job should be gone")
        build = workflow["jobs"]["build"]
        self.assertEqual(build["needs"], ["detect"], "no job to wait for any more")
        names = [step.get("name", "") for step in build["steps"]]
        for gone in ("Require the web UI bundle", "Provide the web UI bundle",
                     "Check the web UI bundle arrived"):
            self.assertNotIn(gone, names, "the hand-off steps have nothing to hand over any more")
        runs = "\n".join(str(step.get("run", "")) for step in build["steps"])
        self.assertNotIn("--install-tools", runs, "the bundle is no longer built in this workflow")

    def test_removing_the_hand_off_did_not_remove_the_work(self) -> None:
        """A removal test that only asserts what disappeared cannot see collateral damage.

        Measured: the edit that dropped the three hand-off steps also swallowed "Run composite
        action" and "Upload build artifact". Every remaining step succeeded, so the job reported
        success after building nothing, and the only symptom was the pack step failing on a
        missing src/. So this one names what has to stay, and in which order relative to the
        `src/` the pack step tars.
        """
        build = yaml.safe_load(read(WORKFLOW))["jobs"]["build"]
        names = [step.get("name") or step.get("uses") for step in build["steps"]]
        order = ["Render composite action", "Run composite action", "Upload build artifact",
                 "Pack build tree", "Upload build tree"]
        positions = []
        for name in order:
            self.assertIn(name, names, f"{name} vanished: the job would pass while doing nothing")
            positions.append(names.index(name))
        self.assertEqual(positions, sorted(positions), f"order changed: {positions}")
        # The pack step tars src/, which only exists because the action ran fetch into it.
        pack = next(step for step in build["steps"] if step.get("name") == "Pack build tree")
        self.assertIn("-C src", pack["run"])
        # Both jobs still hand their recipe to the same rendered action.
        action_steps = [
            step for job in yaml.safe_load(read(WORKFLOW))["jobs"].values()
            for step in (job.get("steps") or []) if step.get("uses") == "./.rendered/action"
        ]
        self.assertGreaterEqual(len(action_steps), 2, "the build and publish jobs both run the action")

    def test_the_pin_is_a_digest_of_the_package_the_registry_serves(self) -> None:
        fetch = read(FETCH)
        pin = re.search(r'^WEBUI_INTEGRITY="([^"]*)"', fetch, re.M).group(1)
        self.assertRegex(pin, r"^sha512-[A-Za-z0-9+/]{86}==$", "the pin is a sha512 SRI, base64")
        self.assertIn('WEBUI_VERSION="$VERSION"', fetch)
        self.assertIn("WEBUI_PACKAGE=\"opencode-web-archive\"", fetch)
        self.assertIn("WEBUI_REQUIRED=1", fetch)
        # fetch verifies it two ways: the tarball digest, and the per-asset manifest inside.
        self.assertIn('if [ "$tarball_digest" != "$WEBUI_INTEGRITY" ]', fetch)
        self.assertIn("webui_bundle.py", fetch)
        # And the hand-delivered bundle still wins over the pin, which keeps the local path.
        self.assertIn('if [ -d "$dropped" ]', fetch)

    def test_a_missing_bundle_is_said_out_loud(self) -> None:
        self.assertIn("this payload will answer / with 404", read(FETCH))
        self.assertIn("the payload will answer / with 404", read(BUILD))

    def test_the_publish_workflow_still_builds_a_new_version(self) -> None:
        """build.yml no longer builds the bundle, so this file is the only place that does."""
        workflow = yaml.safe_load(read(PUBLISH_WORKFLOW))
        job = workflow["jobs"]["publish"]
        self.assertIn("WEBUI_RUNNER", job["runs-on"])
        runs = "\n".join(str(step.get("run", "")) for step in job["steps"])
        self.assertIn("scripts/build_webui.sh", runs)
        self.assertIn("--install-tools", runs)
        self.assertNotIn("packages/desktop", runs, "the workflow reads a path that is not in this repository")

    def test_staged_but_not_embedded_is_a_failure(self) -> None:
        # The dangerous state: a bundle was there, the embed silently did not happen, and the
        # server still answers - just with 404. Both probes have to see it, and the emulated
        # one can, because it can compare the served page with what was staged.
        test_step = read(RECIPE / "commands" / "test")
        self.assertIn('if [ -d "$OUT_DIR/work/webui" ]; then webui_staged=1; fi', test_step)
        self.assertIn("a bundle was staged in $OUT_DIR/work/webui but GET / answers 404", test_step)
        for asset in ("boot.js", "app.js", "app_bg.wasm"):
            self.assertIn(asset, test_step)
        # On hardware there is no build tree to compare with, so the claim is only that a
        # served page is a complete one.
        verify_step = read(RECIPE / "commands" / "verify")
        self.assertIn("physical_check web_ui_shell", verify_step)
        # The check names are built in the loop, so the loop is what is pinned.
        self.assertIn("for asset in boot.js app.js app_bg.wasm", verify_step)
        self.assertIn("physical_check \"web_ui_${asset//./_}\" fail", verify_step)

    def test_the_workflow_never_reads_upstreams_tree(self) -> None:
        """This repository does not contain packages/desktop; only the clone does.

        Measured failure: the first version of the webui job had an "Install the wasm
        toolchain" step that read packages/desktop/rust-toolchain.toml from the checkout, and
        CI died with "sed: can't read packages/desktop/rust-toolchain.toml". The pins belong in
        the driver, which reads them *after* cloning - `--install-tools` is how a workflow asks
        for them to be installed. The job moved to webui-publish.yml; the rule did not.
        """
        for workflow in (WORKFLOW, PUBLISH_WORKFLOW):
            runs = "\n".join(
                str(step.get("run", "")) for job in yaml.safe_load(read(workflow))["jobs"].values()
                for step in job.get("steps", [])
            )
            self.assertNotIn("packages/desktop", runs, f"{workflow.name} reads a path that is not in this repository")
        # And the install has to be the driver's, not a second copy in YAML.
        self.assertIn("--install-tools", read(DRIVER))

    def test_the_driver_installs_only_what_it_can_pin(self) -> None:
        text = read(DRIVER)
        # The channel and the wasm-bindgen version come from the clone; the target has to be
        # added to *that* toolchain, or cargo builds the pinned one without a std.
        self.assertIn('rustup toolchain install "$rust_channel"', text)
        self.assertIn('rustup target add wasm32-unknown-unknown --toolchain "$rust_channel"', text)
        self.assertIn('cargo install wasm-bindgen-cli --locked --root "$OUT/.toolchain/wasm-bindgen"', text)
        # pwsh and node are not installed here, they are named in a message.
        self.assertNotIn("apt-get", text)
        self.assertIn("no pwsh;", text)

    def test_the_publish_workflow_is_manual_and_defaults_to_a_dry_run(self) -> None:
        """Publishing is an act, not a side effect of a merge.

        build.yml follows the same rule for recipes (a push publishes; a pull request never
        does). A bundle is an *input* to a build, so its package is published by hand - and the
        default is a dry run, because the first thing anyone does with a new button is press it.
        """
        workflow = yaml.safe_load(read(WORKFLOW_PUBLISH))
        triggers = workflow.get(True) or workflow.get("on")
        self.assertEqual(list(triggers.keys()), ["workflow_dispatch"], "a push trigger would publish on merge")
        self.assertEqual(triggers["workflow_dispatch"]["inputs"]["dry_run"]["default"], True)
        job = workflow["jobs"]["publish"]
        env = next(step for step in job["steps"] if step.get("name") == "Build, stamp and publish")["env"]
        self.assertEqual(env["NODE_AUTH_TOKEN"], "${{ secrets.NPM_PUBLISH_TOKEN }}")
        # The registry arrives as a variable (empty by default), so the workflow never names a
        # host: the driver reads mirrors.yml.
        self.assertEqual(env["RUYI_NPM_PUBLISH"], "${{ vars.PUBLISH_REGISTRY }}")

    def test_no_registry_host_is_written_into_the_tooling(self) -> None:
        for path in (WORKFLOW_PUBLISH, DRIVER):
            text = read(path)
            for host in ("forgestash", "ruyicommunity", "registry.npmjs.org"):
                self.assertNotIn(host, text, f"{path.name} names {host}; that belongs in mirrors.yml")
        self.assertIn("mirrors.py", read(DRIVER))
        # The credential is read from the environment through the shared helper, not re-derived.
        self.assertIn("scripts/auth_function.sh", read(DRIVER))
        self.assertIn("setup_auth", read(DRIVER))

    def test_the_driver_can_republish_an_existing_bundle(self) -> None:
        """--from-dir exists so publishing does not have to rebuild for 30 minutes first.

        It re-checks the version and digests, because "it was verified earlier" is not a property
        of the directory - and it stamps `source local` unless told otherwise, so a bundle built
        on a laptop cannot claim to have come from CI.
        """
        text = read(DRIVER)
        self.assertIn("--from-dir", text)
        self.assertIn("--dry-run", text)
        self.assertIn('--source) SOURCE="${2:?--source needs ci or local}"', text)
        # Reuse verifies rather than trusts: the branch marks the source local and then runs
        # the same version+digest check a fresh build would have run.
        src_local = text.index('SOURCE="local"')
        check_at = text.index("check --dir")
        self.assertGreater(check_at, src_local)
        self.assertLess(check_at, text.index("--expect-version"))
        self.assertIn("--expect-version \"$VERSION\"", text)

    def test_a_dry_run_cannot_be_mistaken_for_a_publish(self) -> None:
        """Measured: a dry run's digest was copied into a "pin this" message once already.

        The number looked identical to a real one, so the tooling now differs in three places:
        the file name, the sentence, and (for real publishes) a readback that proves the
        registry serves the digest before anyone is told to pin it.
        """
        text = read(DRIVER)
        self.assertIn("webui-integrity-dry-run.txt", text)
        self.assertIn('webui-integrity.txt"', text)
        self.assertIn("DRY RUN: nothing was published", text)
        # The readback: publish is not done until the registry reports the same digest.
        self.assertIn('npm view "$PACKAGE_NAME@$VERSION" dist.integrity', text)
        self.assertIn("registry reports: $served", text)
        # And the "pin this" line lives inside the published branch only: the value pinned is
        # whatever the registry reports, and it is printed after the readback.
        self.assertIn('echo "$served" > "$OUT/webui-integrity.txt"', text)
        published = text[text.index('echo "$served" > "$OUT/webui-integrity.txt"'):]
        self.assertIn("pin this in packages/opencode", published)
        dry = text[text.index('echo "$local_integrity" > "$OUT/webui-integrity-dry-run.txt"'):text.index('echo "$served" > "$OUT/webui-integrity.txt"')]
        self.assertNotIn("pin this in packages/opencode", dry)

    def test_the_workflow_summary_states_the_status(self) -> None:
        job = yaml.safe_load(read(WORKFLOW_PUBLISH))["jobs"]["publish"]
        summary = next(step for step in job["steps"] if step.get("name") == "Record the digest")["run"]
        self.assertIn("**Published.**", summary)
        self.assertIn("DRY RUN - nothing was published", summary)
        self.assertIn("do not pin it", summary)
        upload = next(step for step in job["steps"] if step.get("name", "").startswith("Upload"))
        self.assertIn("dry-run", upload["with"]["name"], "the artifact name has to say which one it is")

    def test_the_publish_uses_the_form_the_recipes_proved(self) -> None:
        """Publish the directory, not a tarball path.

        scripts/publish_template.sh has published every package in this repository with
        `npm publish <dir>`; the bundle job failed with ENEEDAUTH doing it from a tarball path.
        Whatever the difference is inside npm, the fix is not to be the second way.
        """
        driver = read(DRIVER)
        publish_calls = [line for line in driver.splitlines() if "npm publish" in line and "--dry-run" not in line]
        self.assertTrue(publish_calls, "no publish call found")
        for line in publish_calls:
            self.assertNotIn("$tgz", line, "the tarball path is the route that failed")
        self.assertIn('( cd "$stage" && npm publish --registry "$registry"', driver)
        proven = (REPO_ROOT / "scripts" / "publish_template.sh").read_text(encoding="utf-8")
        self.assertIn('npm publish "$abs_dir"', proven, "the proven form changed; re-check the driver against it")

    def test_the_publish_does_not_depend_on_npm_reading_a_file(self) -> None:
        """The credential is also passed as an explicit npm config override.

        Measured: with no npmrc and no token in the environment, `npm publish
        --//host/repo/:_auth=<base64>` still sends Basic auth. Two CI runs failed with npm's
        "need auth" while every file it was supposed to read had the line, and that message is
        what npm also prints when the registry rejects a credential - so the command line is the
        one channel whose failure cannot be mistaken for the other.
        """
        driver = read(DRIVER)
        self.assertIn('auth_override="--$(auth_dart "$registry"):${auth_field}=${!token_env}"', driver)
        for call in ['npm publish --registry "$registry" --dry-run', 'npm whoami --registry "$registry"',
                     'npm publish --registry "$registry" --access public', 'npm view "$PACKAGE_NAME@$VERSION"']:
            line = next((ln for ln in driver.splitlines() if call in ln), None)
            self.assertIsNotNone(line, f"no call found: {call}")
        self.assertEqual(driver.count('"$auth_override"'), 4, "every registry call carries the override")
        # One place knows the nerf-dart rule; the driver asks it rather than repeating it.
        self.assertIn("auth_dart()", read(REPO_ROOT / "scripts" / "auth_function.sh"))

    def test_a_refused_npm_publish_falls_back_to_the_registry_itself(self) -> None:
        """npm's "need auth" is the same output for two different causes, and it says nothing
        about the request. curl says what the registry says - "authentication required", "not
        allowed", "version already exists" - so a failure the fourth time is not a fourth
        guess. Measured against a probe registry: the fallback PUT carries Basic auth and the
        readback then pins the digest the registry serves.
        """
        driver = read(DRIVER)
        self.assertIn("publish_with_curl() {", driver)
        self.assertIn("publish_with_curl \"$registry\" \"$tgz\"", driver)
        # CouchDB-style document: the tarball travels in _attachments, base64, exactly as
        # `npm publish` sends it.
        self.assertIn('"_attachments"', driver)
        self.assertIn('"dist-tags"', driver)
        self.assertIn("Authorization: Basic", driver)
        # The fallback is a fallback: npm publishes first, and a fallback that died silently
        # would be worse than none.
        self.assertLess(driver.index("npm publish --registry"), driver.index("publish_with_curl \"$registry\""))
        self.assertIn("die \"the registry refused the upload", driver)

    def test_the_publish_workflow_can_publish_a_bundle_a_run_already_built(self) -> None:
        workflow = read(PUBLISH_WORKFLOW)
        self.assertIn("reuse_run_id", workflow)
        self.assertIn("actions/download-artifact@v4", workflow)
        self.assertIn("run-id: ${{ inputs.reuse_run_id }}", workflow)
        self.assertIn("merge-multiple: true", workflow)
        # The reused path must not install a toolchain it will not use.
        reuse_branch = workflow[workflow.index('if [ -n "${{ inputs.reuse_run_id }}" ]; then'):]
        reuse_branch = reuse_branch[: reuse_branch.index("\n          else\n")]
        self.assertIn("--from-dir", reuse_branch)
        self.assertNotIn("--install-tools", reuse_branch)
        # A downloaded artifact holds the old run's digest file, which decides the summary's
        # verdict; it has to go before this run can claim anything.
        self.assertIn('"$RUNNER_TEMP"/webui/webui-integrity*.txt', workflow)

    def test_the_publish_carries_auth_twice_and_can_explain_a_failure(self) -> None:
        driver = read(DRIVER)
        # userconfig and the publish directory's own .npmrc: npm always reads the latter.
        self.assertIn('NPM_CONFIG_USERCONFIG="$stage/.npmrc" setup_auth', driver)
        self.assertIn(': > "$stage/.npmrc"', driver)
        # When it fails, the log has to say which side of the ambiguity it is: npm's own "need
        # auth" means either "credential refused" or "npm never read the config".
        self.assertIn("/-/whoami", driver)
        self.assertIn("npm $(npm --version)", driver)
        self.assertIn("userconfig ${NPM_CONFIG_USERCONFIG", driver)

    def test_the_driver_reads_its_pins_from_the_tree(self) -> None:
        text = read(DRIVER)
        # A second copy of a version is a version that will disagree with Cargo.lock one day.
        self.assertNotIn("0.2.129", text)
        self.assertIn('sed -n \'/^name = "wasm-bindgen"$/{n;', text)
        self.assertIn("rust-toolchain.toml", text)
        # Zig is the terminal emulator's build tool and only 0.17.x is accepted.
        self.assertIn("0.17.", text)


if __name__ == "__main__":
    unittest.main()
