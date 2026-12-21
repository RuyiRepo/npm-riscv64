"""Executable tests for scripts/step_dirs.sh.

The resolver is the one place that knows what a step's working directory means, and both
bugs it exists for were silent until CI: a relative "src" read from inside the tree produced
/w/src/src, and the first-match workspace walk stopped at an *upstream* monorepo's own
packages/ + scripts/ and resolved the workspace to /w/src. A static check cannot see either,
so the tests build the two directory layouts and run the script.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
RESOLVER = REPO_ROOT / "scripts" / "step_dirs.sh"


def run(cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
    environment = {**os.environ, "SRC_DIR": "src", **env}
    return subprocess.run(
        ["bash", "-c", f'. "{RESOLVER}"; printf "%s\\n%s\\n%s\\n" "$WORKSPACE" "$SRC_DIR" "$OUT_DIR"'],
        cwd=cwd,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


class StepDirsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workspace = Path(tempfile.mkdtemp(prefix="step-dirs-"))
        (self.workspace / "packages").mkdir()
        (self.workspace / "scripts").mkdir()
        shutil.copy(RESOLVER, self.workspace / "scripts" / "step_dirs.sh")
        (self.workspace / "src").mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.workspace, ignore_errors=True)

    def test_from_the_workspace_root_the_tree_hangs_below_it(self) -> None:
        done = run(self.workspace)
        self.assertEqual(done.returncode, 0, done.stderr)
        workspace, src, out = done.stdout.split("\n")[:3]
        self.assertEqual(src, f"{self.workspace}/src")
        self.assertEqual(out, f"{self.workspace}/src/out")

    def test_from_inside_the_tree_the_answer_is_the_same(self) -> None:
        done = run(self.workspace / "src")
        self.assertEqual(done.returncode, 0, done.stderr)
        _, src, out = done.stdout.split("\n")[:3]
        self.assertEqual(src, f"{self.workspace}/src")
        self.assertEqual(out, f"{self.workspace}/src/out")

    def test_an_upstream_monorepo_inside_the_tree_does_not_capture_the_root(self) -> None:
        """fff-bun ships packages/ and scripts/ of its own: the walk must keep going up."""
        (self.workspace / "src" / "packages").mkdir()
        (self.workspace / "src" / "scripts").mkdir()
        done = run(self.workspace / "src")
        self.assertEqual(done.returncode, 0, done.stderr)
        workspace, src, _ = done.stdout.split("\n")[:3]
        self.assertEqual(workspace, str(self.workspace))
        self.assertEqual(src, f"{self.workspace}/src")

    def test_a_source_subdir_is_honoured(self) -> None:
        done = run(self.workspace / "src", SRC_DIR="src/sub")
        self.assertEqual(done.returncode, 0, done.stderr)
        _, src, out = done.stdout.split("\n")[:3]
        self.assertEqual(src, f"{self.workspace}/src/sub")
        self.assertEqual(out, f"{self.workspace}/src/sub/out")

    def test_an_absolute_src_dir_is_taken_as_given(self) -> None:
        done = run(self.workspace, SRC_DIR=str(self.workspace / "elsewhere"))
        self.assertEqual(done.returncode, 0, done.stderr)
        _, src, _ = done.stdout.split("\n")[:3]
        self.assertEqual(src, f"{self.workspace}/elsewhere")

    def test_outside_a_workspace_it_refuses_rather_than_guessing(self) -> None:
        orphan = Path(tempfile.mkdtemp(prefix="step-dirs-orphan-"))
        self.addCleanup(shutil.rmtree, orphan, True)
        done = run(orphan)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("no workspace root", done.stderr)


if __name__ == "__main__":
    unittest.main()
