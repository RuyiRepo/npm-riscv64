#!/usr/bin/env python3
"""Identity for the Rune Web bundle: what it is, which version it belongs to, and its bytes.

Why this exists: opencode's CLI embeds a browser app ("Rune", a Rust/WebGPU crate compiled
to wasm) at build time, and that bundle is architecture independent - it is built once on an
x64 host and embedded into every platform's payload. Two things go wrong without a
provenance file, and both of them are silent:

  * **the bundle is the wrong version.** The page talks to the CLI's own HTTP API. A bundle
    from another tag serves happily and then calls endpoints this binary does not have. The
    recipe refuses to embed, and that refusal needs a version to compare against - which the
    bundle directory does not carry (it is only `index.html`, `boot.js`, `app.js`, wasm and
    assets).
  * **the bundle is not the bundle that was verified.** It travels as an npm tarball through
    the same group registry as everything else, so a name+version can answer with different
    bytes (this repository does exactly that when it republishes). A digest pinned in the
    recipe proves the tarball; a per-asset manifest proves what came out of it, and it is
    the only thing that can be checked *after* unpacking.

The file has to live **beside** the bundle directory, not inside it: `app-assets.ts` packs
every file in the directory into the archive it embeds (it skips only `.br`, `.map` and
`SHA256SUMS`), so anything we put in there ships to the user and is served from `/`.

Usage:

    # what the x64 job runs after `web.ps1 -NoServe`
    webui_bundle.py stamp --dir target/web --version 2.6.3 --source ci \\
        --tool rustup=1.99.1 --tool wasm-bindgen=0.2.129 --tool zig=0.17.1

    # what fetch/build run before embedding
    webui_bundle.py check --dir out/work/webui --expect-version 2.6.3

    # a human looking at what arrived
    webui_bundle.py describe --dir out/work/webui
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

#: The files `packages/cli/script/app-assets.ts` refuses to build without, in its order.
REQUIRED_ASSETS = ("index.html", "boot.js", "app.js", "app_bg.wasm")

#: The name of the provenance file, written next to the bundle directory.
MANIFEST_NAME = "web-bundle.json"

#: Suffixes and names the archive skips. Kept identical to `app-assets.ts`'s filter: a digest
#: list that covers files npm never embeds would fail on a rebuild that only touched a sidecar.
SKIPPED_SUFFIXES = (".br", ".map")
SKIPPED_NAMES = ("SHA256SUMS",)


def carried_files(root: Path) -> list[Path]:
    """The files the archive will actually embed, sorted, as paths relative to ``root``."""
    files: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if rel.name in SKIPPED_NAMES or path.name.endswith(SKIPPED_SUFFIXES):
            continue
        files.append(rel)
    return files


def digest_of(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            sha.update(chunk)
    return sha.hexdigest()


def fingerprint(root: Path) -> tuple[list[dict[str, object]], str]:
    """Per-asset digests plus one digest over the whole set.

    The set digest is not the digest of a tarball - npm computes that itself and the recipe
    pins it. This one answers the other question: did the *tree* change, in any file, in any
    order-independent way. The build cache keys off it, so re-stamping the same bundle twice
    has to produce the same answer.
    """
    assets: list[dict[str, object]] = []
    rolling = hashlib.sha256()
    for rel in carried_files(root):
        digest = digest_of(root / rel)
        assets.append({"path": rel.as_posix(), "bytes": (root / rel).stat().st_size, "sha256": digest})
        rolling.update(rel.as_posix().encode())
        rolling.update(b"\0")
        rolling.update(digest.encode())
        rolling.update(b"\0")
    return assets, "sha256:" + rolling.hexdigest()


def missing_assets(root: Path) -> list[str]:
    return [name for name in REQUIRED_ASSETS if not (root / name).is_file()]


def _fail(message: str) -> "NoReturn":  # noqa: F821 - py3.8 has no NoReturn at runtime here
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(1)


def cmd_stamp(args: argparse.Namespace) -> int:
    root = Path(args.dir).resolve()
    if not root.is_dir():
        _fail(f"{root} is not a directory")
    missing = missing_assets(root)
    if missing:
        _fail(
            f"{root} is not a complete Rune Web bundle (missing {', '.join(missing)}); "
            "app-assets.ts would refuse it too"
        )
    assets, fingerprint_value = fingerprint(root)
    document = {
        "bundle": "rune-web",
        "opencodeVersion": args.version,
        "source": args.source,
        **({"tag": args.tag} if args.tag else {}),
        **({"commit": args.commit} if args.commit else {}),
        "tools": dict(sorted(item.split("=", 1) for item in (args.tool or []))),
        "assets": assets,
        "fingerprint": fingerprint_value,
        "fileCount": len(assets),
        "bytes": sum(int(asset["bytes"]) for asset in assets),
    }
    out = Path(args.out).resolve() if args.out else root.parent / MANIFEST_NAME
    if out.name == MANIFEST_NAME and out.parent == root:
        _fail(
            f"{out} would sit inside the bundle, and every file there is embedded into the "
            "binary and served from /; write it beside the directory"
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(document, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    print(
        f"stamped {out}: opencode {args.version}, {document['fileCount']} asset(s), "
        f"{document['bytes'] / 1048576:.1f} MB, {fingerprint_value}"
    )
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    root = Path(args.dir).resolve()
    if not root.is_dir():
        _fail(f"{root} is not a directory - the bundle was not fetched")
    missing = missing_assets(root)
    if missing:
        _fail(
            f"{root} is not a complete Rune Web bundle (missing {', '.join(missing)}). "
            "app-assets.ts would refuse it, so the build must not try."
        )
    manifest_path = Path(args.file).resolve() if args.file else root.parent / MANIFEST_NAME
    if not manifest_path.is_file():
        _fail(
            f"no {manifest_path.name} beside {root}. Without it the bundle has no version and "
            "no digest list, and embedding it would be a guess."
        )
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        _fail(f"{manifest_path} is not JSON ({exc})")
    version = str(manifest.get("opencodeVersion") or "")
    if not version:
        _fail(f"{manifest_path} names no opencodeVersion")
    if args.expect_version and version != args.expect_version:
        _fail(
            f"the bundle belongs to opencode {version}, this recipe builds {args.expect_version}. "
            "The page talks to this binary's own API, so the versions must match - rebuild the "
            f"bundle from v{args.expect_version} instead of embedding this one."
        )
    recorded = {str(asset["path"]): str(asset["sha256"]) for asset in manifest.get("assets") or []}
    assets, fingerprint_value = fingerprint(root)
    actual = {str(asset["path"]): str(asset["sha256"]) for asset in assets}
    if recorded != actual:
        missing_now = sorted(set(recorded) - set(actual))
        added_now = sorted(set(actual) - set(recorded))
        changed = sorted(path for path in set(recorded) & set(actual) if recorded[path] != actual[path])
        detail = []
        if missing_now:
            detail.append(f"missing {len(missing_now)}: {', '.join(missing_now[:3])}")
        if added_now:
            detail.append(f"unexpected {len(added_now)}: {', '.join(added_now[:3])}")
        if changed:
            detail.append(f"changed {len(changed)}: {', '.join(changed[:3])}")
        _fail(f"{root} does not match {manifest_path.name} ({'; '.join(detail)})")
    expected = manifest.get("fingerprint")
    if expected and expected != fingerprint_value:
        _fail(f"{root} fingerprints as {fingerprint_value}, {manifest_path.name} says {expected}")
    print(
        f"web UI bundle: opencode {version}, {len(assets)} asset(s), {fingerprint_value}"
        + (f" (source {manifest['source']})" if manifest.get("source") else "")
    )
    return 0


def cmd_describe(args: argparse.Namespace) -> int:
    root = Path(args.dir).resolve()
    if not root.is_dir():
        _fail(f"{root} is not a directory")
    missing = missing_assets(root)
    assets, fingerprint_value = fingerprint(root)
    total = sum(int(asset["bytes"]) for asset in assets)
    print(f"bundle      {root}")
    print(f"assets      {len(assets)} file(s), {total / 1048576:.1f} MB carried into the archive")
    print(f"fingerprint {fingerprint_value}")
    if missing:
        print(f"incomplete  missing {', '.join(missing)}")
    for name in REQUIRED_ASSETS:
        path = root / name
        size = f"{path.stat().st_size} B" if path.is_file() else "MISSING"
        print(f"  {name:<13} {size}")
    manifest_path = root.parent / MANIFEST_NAME
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        print(f"manifest    {manifest_path} (opencode {manifest.get('opencodeVersion')})")
    return 0 if not missing else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    stamp = sub.add_parser("stamp", help="write web-bundle.json beside a built bundle")
    stamp.add_argument("--dir", required=True, help="the bundle directory (target/web)")
    stamp.add_argument("--version", required=True, help="the opencode version the bundle belongs to")
    stamp.add_argument("--source", choices=("ci", "npm", "local"), default="ci")
    stamp.add_argument("--tag", default="", help="the upstream tag it was built from")
    stamp.add_argument("--commit", default="", help="the upstream commit it was built from")
    stamp.add_argument("--tool", action="append", metavar="NAME=VERSION", help="a toolchain pin")
    stamp.add_argument("--out", default="", help=f"where to write it (default: <dir>/../{MANIFEST_NAME})")
    stamp.set_defaults(func=cmd_stamp)

    check = sub.add_parser("check", help="validate a bundle against its manifest and a version")
    check.add_argument("--dir", required=True)
    check.add_argument("--expect-version", default="", help="the version this recipe builds")
    check.add_argument("--file", default="", help=f"manifest path (default: <dir>/../{MANIFEST_NAME})")
    check.set_defaults(func=cmd_check)

    describe = sub.add_parser("describe", help="print what a bundle contains")
    describe.add_argument("--dir", required=True)
    describe.set_defaults(func=cmd_describe)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
