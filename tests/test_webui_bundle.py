"""The web UI bundle's identity: version, digests, and where the manifest may live.

S6a established the shape of the bundle (82 MB, 330 files, four required assets, no digest
file of its own). This file pins the consequences, because every one of them fails silently
if it regresses:

  * a bundle of the wrong version embeds fine and then calls an API the binary does not
    have - so `check --expect-version` has to refuse;
  * a manifest written *inside* the directory would be embedded into the binary and served
    from `/`, so `stamp` has to refuse that too;
  * the digest list has to cover exactly what the archive embeds - `.br` sidecars, `.map`
    files and `SHA256SUMS` are skipped by `app-assets.ts`, and a list that includes them
    fails on a rebuild that only touched a sidecar.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import webui_bundle as wb  # noqa: E402


def make_bundle(root: Path, version_note: str = "v1") -> None:
    """A minimal bundle: the four required assets plus a sidecar and a declaration file."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "index.html").write_text(f"<html>{version_note}</html>", encoding="utf-8")
    (root / "boot.js").write_text("// boot", encoding="utf-8")
    (root / "app.js").write_text("// app", encoding="utf-8")
    (root / "app_bg.wasm").write_bytes(b"\0asm" + version_note.encode())
    (root / "app.js.br").write_bytes(b"compressed")
    (root / "app.d.ts").write_text("export {};", encoding="utf-8")
    (root / "assets").mkdir(exist_ok=True)
    (root / "assets" / "icon.svg").write_text("<svg/>", encoding="utf-8")


class WebuiBundleTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.bundle = self.root / "web"
        make_bundle(self.bundle)

    def run_tool(self, *argv: str) -> int:
        return wb.main(list(argv))

    def test_carried_files_skip_exactly_what_the_archive_skips(self) -> None:
        carried = [path.as_posix() for path in wb.carried_files(self.bundle)]
        self.assertEqual(
            carried,
            ["app.d.ts", "app.js", "app_bg.wasm", "assets/icon.svg", "boot.js", "index.html"],
        )
        self.assertNotIn("app.js.br", carried)

    def test_stamp_writes_beside_the_bundle_and_check_accepts_it(self) -> None:
        self.assertEqual(
            self.run_tool("stamp", "--dir", str(self.bundle), "--version", "2.6.3", "--source", "ci"),
            0,
        )
        manifest = self.root / wb.MANIFEST_NAME
        self.assertTrue(manifest.is_file())
        document = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual(document["opencodeVersion"], "2.6.3")
        self.assertEqual(document["fileCount"], 6)
        self.assertTrue(document["fingerprint"].startswith("sha256:"))
        self.assertEqual(self.run_tool("check", "--dir", str(self.bundle), "--expect-version", "2.6.3"), 0)

    def test_stamp_refuses_to_write_inside_the_bundle(self) -> None:
        # Every file in the directory is embedded and served from `/`: our own metadata
        # would become part of the product.
        with self.assertRaises(SystemExit) as caught:
            self.run_tool(
                "stamp",
                "--dir",
                str(self.bundle),
                "--version",
                "2.6.3",
                "--out",
                str(self.bundle / wb.MANIFEST_NAME),
            )
        self.assertEqual(caught.exception.code, 1)

    def test_check_refuses_a_version_mismatch(self) -> None:
        self.run_tool("stamp", "--dir", str(self.bundle), "--version", "2.6.3")
        with self.assertRaises(SystemExit) as caught:
            self.run_tool("check", "--dir", str(self.bundle), "--expect-version", "2.7.0")
        self.assertEqual(caught.exception.code, 1)

    def test_check_refuses_a_changed_asset(self) -> None:
        self.run_tool("stamp", "--dir", str(self.bundle), "--version", "2.6.3")
        (self.bundle / "boot.js").write_text("// boot, but different", encoding="utf-8")
        with self.assertRaises(SystemExit) as caught:
            self.run_tool("check", "--dir", str(self.bundle), "--expect-version", "2.6.3")
        self.assertEqual(caught.exception.code, 1)

    def test_check_refuses_a_bundle_without_a_manifest(self) -> None:
        with self.assertRaises(SystemExit) as caught:
            self.run_tool("check", "--dir", str(self.bundle), "--expect-version", "2.6.3")
        self.assertEqual(caught.exception.code, 1)

    def test_check_refuses_an_incomplete_bundle(self) -> None:
        self.run_tool("stamp", "--dir", str(self.bundle), "--version", "2.6.3")
        (self.bundle / "app_bg.wasm").unlink()
        with self.assertRaises(SystemExit) as caught:
            self.run_tool("check", "--dir", str(self.bundle), "--expect-version", "2.6.3")
        self.assertEqual(caught.exception.code, 1)

    def test_the_stamp_is_byte_identical_for_the_same_tree(self) -> None:
        # The build key includes this fingerprint: re-stamping the same bundle must not
        # invalidate a cache entry.
        self.run_tool("stamp", "--dir", str(self.bundle), "--version", "2.6.3")
        first = (self.root / wb.MANIFEST_NAME).read_text(encoding="utf-8")
        self.run_tool("stamp", "--dir", str(self.bundle), "--version", "2.6.3")
        self.assertEqual(first, (self.root / wb.MANIFEST_NAME).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
