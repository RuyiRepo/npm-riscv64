"""The attribution notice and the license inventory have to agree (OC10).

opencode is the first recipe that ships a notice, because it is a rebuild rather than a
republish: the binary is compiled from upstream's sources by a JIT-less bun port, links ICU
dynamically, and loads six native libraries published by this repository. A user who installs
`@opencode/cli` gets a tarball with none of that visible, so three things carry it:

  * `NOTICE-riscv64.md` inside both packages, for the user;
  * `licenses:` in `.stat`, for whoever gets asked "what is in this tarball and under what
    license";
  * this file, so the two cannot drift apart - and so the notice cannot quietly stop being
    shipped while it still exists in the recipe directory.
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
NOTICE = RECIPE / "NOTICE-riscv64.md"
REQUIRED_FIELDS = ("name", "version", "license", "source")


class NoticeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.stat = yaml.safe_load((RECIPE / ".stat").read_text(encoding="utf-8"))
        self.notice = NOTICE.read_text(encoding="utf-8")

    def test_the_inventory_is_complete(self) -> None:
        entries = self.stat.get("licenses") or []
        self.assertGreaterEqual(len(entries), 10, "the inventory shrank; a component lost its attribution")
        for entry in entries:
            for field in REQUIRED_FIELDS:
                self.assertTrue(entry.get(field), f"{entry.get('name')}: missing {field}")

    def test_every_component_reaches_the_notice(self) -> None:
        # A notice row may decorate the name ("ICU (`libicu*.so.74`, ...)", "bun runtime, ..."),
        # so the check is on the table cell's first word rather than on an exact string.
        missing = []
        for entry in self.stat["licenses"]:
            cell = re.compile(r"^\|\s*`?%s`?(?:\s|,|\(|$)" % re.escape(entry["name"]), re.IGNORECASE | re.M)
            if not cell.search(self.notice):
                missing.append(entry["name"])
        self.assertEqual(missing, [], "these components are inventoried but not named in NOTICE-riscv64.md")

    def test_the_notice_states_that_the_tui_is_not_shipped(self) -> None:
        # The one thing a user must not be surprised by: `opencode` starts, the TUI does not.
        self.assertIn("TUI", self.notice)
        self.assertRegex(self.notice, r"TUI[\s\S]{0,400}(not shipped|cannot run)")

    def test_the_payload_manifest_ships_the_notice(self) -> None:
        template = (RECIPE / "templates" / "platform-package.json").read_text(encoding="utf-8")
        files = re.search(r'"files": \[([^\]]*)\]', template)
        self.assertIsNotNone(files, "the payload template no longer lists its files")
        assert files is not None
        self.assertIn("NOTICE-riscv64.md", files.group(1))

    def test_the_build_copies_the_notice_into_both_packages(self) -> None:
        """npm only packs what is in the tree it is given, so the copy is the shipment."""
        build = (RECIPE / "commands" / "build").read_text(encoding="utf-8")
        for target in ("cli-linux-riscv64", "wrapper"):
            self.assertIn(f'"$OUT_DIR/{target}/NOTICE-riscv64.md"', build, f"no notice in the {target} package")

    def test_the_build_reaches_the_notice_without_recipe_dir(self) -> None:
        """The action exports RECIPE_DIR to fetch, patch and test - not to build.

        An earlier version of this step copied "$RECIPE_DIR/NOTICE-riscv64.md" and CI reported
        "RECIPE_DIR: unbound variable" on the first build. The workspace path is always there.
        """
        build = (RECIPE / "commands" / "build").read_text(encoding="utf-8")
        # The name may appear in prose ("build is not given RECIPE_DIR"); what must not appear
        # is an expansion of it. tests/test_step_env.py enforces the whole rule.
        self.assertNotIn("$RECIPE_DIR", build)
        self.assertNotIn("${RECIPE_DIR", build)
        self.assertIn('"$WORKSPACE/packages/opencode/2.6.3/NOTICE-riscv64.md"', build)


if __name__ == "__main__":
    unittest.main()
