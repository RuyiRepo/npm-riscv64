"""A pinned digest has to be checked against the registry that published those bytes.

Three recipes fetch a package tarball and pin its digest for the reason given in
scripts/…/fetch: "a digest here is the only thing between a build and a different tarball".
All three also republish that same name+version, so the group registry answers with this
project's build - different bytes. Fetching the pinned tarball from the group therefore
fails the moment the recipe's own publish lands, which is exactly what happened to opencode:

    ERROR: @opencode/cli@2.6.3 tarball digest mismatch
      expected 1cf3c060...
      actual   541aa0c9...

lightningcss and rolldown had already learned this and fetch their wrapper from
RUYI_NPM_BASELINE. These tests keep the third one honest, and make a new recipe that pins a
digest state which registry it is willing to trust.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
FETCH_STEPS = sorted(REPO_ROOT.glob("packages/*/*/commands/fetch")) + sorted(
    REPO_ROOT.glob("packages/*/*/*/commands/fetch")
)

DIGEST_TOOL = re.compile(r"\b(sha512sum|sha256sum|shasum)\b")


def fetch_texts() -> list[tuple[str, str]]:
    return [(str(path.relative_to(REPO_ROOT)), path.read_text(encoding="utf-8")) for path in FETCH_STEPS]


class PinnedDigestTests(unittest.TestCase):
    def test_a_fetch_that_verifies_a_digest_names_the_baseline_registry(self) -> None:
        offenders = [
            name for name, text in fetch_texts() if DIGEST_TOOL.search(text) and "RUYI_NPM_BASELINE" not in text
        ]
        self.assertEqual(
            offenders,
            [],
            "these fetch steps verify a tarball digest but never name RUYI_NPM_BASELINE: a "
            "digest of upstream's bytes cannot be checked against the group, which answers "
            "with this project's own republish once the recipe has published.",
        )

    def test_opencode_downloads_the_wrapper_from_the_baseline(self) -> None:
        text = (REPO_ROOT / "packages/opencode/2.6.3/commands/fetch").read_text(encoding="utf-8")
        call = re.search(r'WRAPPER_TGZ="\$\(fetch_package [^)]*\)"', text)
        self.assertIsNotNone(call, "the wrapper fetch call is no longer recognisable")
        assert call is not None
        self.assertIn('"$BASELINE"', call.group(0))

    def test_fetch_package_defaults_to_the_group(self) -> None:
        """The payloads this recipe embeds are this project's builds, so they come from the
        group and not from npmjs - the default argument keeps that the common case."""
        text = (REPO_ROOT / "packages/opencode/2.6.3/commands/fetch").read_text(encoding="utf-8")
        self.assertIn('registry="${3:-$REGISTRY}"', text)


if __name__ == "__main__":
    unittest.main()
