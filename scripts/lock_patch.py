#!/usr/bin/env python3
"""Reshape a consumer's lockfile so a republished wrapper resolves to this registry.

Why this exists: this repository republishes upstream wrapper packages under their own
name and version (`lightningcss`, `rolldown`, `@ff-labs/fff-bun`, ...), adding riscv64
platform packages to their `optionalDependencies`. The bytes therefore differ from the ones
upstream published, and every consumer lockfile contradicts that in two separate ways:

  * the entry pins upstream's tarball URL **and** its integrity - changing only one of them
    still fails, with "Integrity check failed for tarball: <name>";
  * an `optionalDependency` is installed only if the lockfile carries a resolution for it,
    so a republished wrapper whose riscv64 platform package is missing from the lock
    installs no riscv64 binding at all (measured: the tree came out empty while the wrapper
    itself was correct).

Both were paid for once in `packages/opencode/2.6.3/commands/patch`; this module is that
code, generalised, so the next consumer recipe does not rediscover them. Recipes call it as
a step and a gate (`--verify`), and the shape of what it writes is checked by
`tests/test_lock_patch.py`.

The lockfile shapes handled are bun's (`bun.lock`, JSONC: a `packages` object whose values
are one-line arrays `[name@version, url, {metadata}, integrity]`). Nothing here parses the
whole document: entries are matched and rewritten line by line, so formatting, ordering and
every unrelated entry stay byte-identical.

Usage:

    # record the digests of a republished wrapper and its platform packages
    lock_patch.py record --registry URL --package lightningcss@1.33.0 \
        --platform lightningcss-linux-riscv64-gnu@1.33.0:glibc \
        --platform lightningcss-linux-riscv64-musl@1.33.0:musl \
        --out out/lock-record.json

    # rewrite the consumer lockfile from that record
    lock_patch.py apply --lock bun.lock --record out/lock-record.json

    # gate: every recorded entry is present, consistent, and names this registry
    lock_patch.py verify --lock bun.lock --record out/lock-record.json
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
import urllib.request

# npm's `libc` field speaks glibc/musl; a Rust target triple spells the same distinction
# `gnu`/`musl`. A package named `-linux-riscv64-gnu` carries `"libc": ["glibc"]`.
NPM_LIBC = {"glibc": "glibc", "gnu": "glibc", "musl": "musl"}


class LockPatchError(RuntimeError):
    """A lockfile that cannot be reshaped without guessing."""


def tarball_url(registry: str, name: str, version: str) -> str:
    """The tarball URL npm serves for one package version.

    A scoped package keeps the scope in the *path* but not in the file name:
    ``@opencode/pty-linux-riscv64-gnu`` is served as
    ``<registry>/@opencode/pty-linux-riscv64-gnu/-/pty-linux-riscv64-gnu-0.6.1.tgz``.
    Spelling the full name there 404s, which is what the first recorded platform package did.
    """
    return f"{registry.rstrip('/')}/{name}/-/{name.split('/')[-1]}-{version}.tgz"


def fetch_integrity(url: str) -> dict:
    """Download a tarball and describe it the way a lockfile does."""
    with urllib.request.urlopen(url, timeout=300) as response:
        body = response.read()
    return {
        "url": url,
        "integrity": "sha512-" + base64.b64encode(hashlib.sha512(body).digest()).decode(),
        "bytes": len(body),
    }


def build_record(registry: str, package: str, platforms: list[tuple[str, str]]) -> dict:
    """Describe one republished package and, if it has any, its platform packages.

    A wrapper whose payload lives inside its own tarball (bun-pty) has no platform package:
    the record then carries one entry and the lockfile only gets its url and integrity
    rewritten.
    """
    registry = registry.rstrip("/")

    def split(spec: str) -> tuple[str, str]:
        name, _, version = spec.rpartition("@")
        if not name or not version:
            raise LockPatchError(f"expected name@version, got {spec!r}")
        return name, version

    name, version = split(package)

    # Validate every spec before downloading anything: a typo should fail in milliseconds,
    # not after pulling a hundred megabytes.
    resolved: list[tuple[str, str]] = []
    for spec in platforms:
        platform_spec, _, libc = spec.partition(":")
        platform_name, platform_version = split(platform_spec)
        if not libc:
            raise LockPatchError(f"{spec!r} does not name its libc (expected :glibc or :musl)")
        if platform_version != version:
            raise LockPatchError(
                f"platform package {platform_name}@{platform_version} does not match {name}@{version}; "
                "a wrapper's platform packages are always the same version"
            )
        if libc not in NPM_LIBC:
            raise LockPatchError(f"unknown libc {libc!r} (expected glibc, gnu or musl)")
        resolved.append((platform_name, NPM_LIBC[libc]))

    entries = [dict(name=name, version=version, **fetch_integrity(tarball_url(registry, name, version)))]
    for platform_name, libc in resolved:
        entries.append(
            dict(
                name=platform_name,
                version=version,
                libc=libc,
                **fetch_integrity(tarball_url(registry, platform_name, version)),
            )
        )
    return {"package": name, "version": version, "registry": registry, "entries": entries}


# --- the lockfile ------------------------------------------------------------------------


def _packages_section(lines: list[str]) -> int:
    """Index of the lockfile's top-level `"packages": {` line, or -1."""
    for index, line in enumerate(lines):
        if line.rstrip() == '  "packages": {':
            return index
    return -1


def _entry_prefix(name: str, version: str) -> str:
    return f'"{name}": ["{name}@{version}", '


def _find_line(lines: list[str], name: str, version: str) -> int:
    prefix = _entry_prefix(name, version)
    for index, line in enumerate(lines):
        if line.lstrip().startswith(prefix):
            return index
    return -1


def _split_entry(line: str, name: str, version: str) -> tuple[str, str, str]:
    """-> (prefix before the array, the array's contents after the URL field, the suffix).

    The URL field is either `""` (resolve through the registry) or a tarball URL; which one
    it is depends on whether a previous install already resolved this entry, so both are
    accepted and both are replaced.
    """
    prefix = _entry_prefix(name, version)
    head, separator, rest = line.partition(prefix)
    if not separator:
        raise LockPatchError(f"cannot find {name}@{version}'s entry in the lockfile")
    url_end = rest.find('", ')
    if url_end == -1:
        raise LockPatchError(f"{name}@{version}'s entry has no parsable URL field: {line[:120]!r}")
    return head, rest[url_end + 2 :], line


def _replace_url_and_integrity(line: str, name: str, version: str, entry: dict) -> str:
    head, rest, _ = _split_entry(line, name, version)
    body = f'{head}{_entry_prefix(name, version)}"{entry["url"]}",{rest}'
    cut = body.rfind('"sha512-')
    if cut == -1:
        raise LockPatchError(
            f"{name}@{version}'s entry carries no sha512 integrity; a shasum-only registry "
            "cannot be described by this tool"
        )
    tail = body[cut:]
    return body[:cut] + f'"{entry["integrity"]}"' + tail[tail.find('"', 7) + 1 :]


def _add_optional_dependencies(line: str, name: str, version: str, platforms: list[dict]) -> tuple[str, bool]:
    """List the platform packages in the wrapper's own optionalDependencies map."""
    missing = [p["name"] for p in platforms if f'"{p["name"]}"' not in line]
    if not missing:
        return line, False
    for platform in platforms:
        if f'"{platform["name"]}"' in line:
            continue
        anchor = '"optionalDependencies": { '
        position = line.find(anchor)
        if position == -1:
            raise LockPatchError(
                f"{name}@{version}'s entry has no optionalDependencies map, so the platform "
                f"packages ({', '.join(missing)}) cannot be declared through the lockfile"
            )
        insert_at = position + len(anchor)
        line = line[:insert_at] + f'"{platform["name"]}": "{version}", ' + line[insert_at:]
    return line, True


def _platform_line(entry: dict) -> str:
    name = entry["name"]
    metadata = f'{{ "os": "linux", "cpu": "riscv64", "libc": "{entry["libc"]}" }}'
    return f'    "{name}": ["{name}@{entry["version"]}", "{entry["url"]}", {metadata}, "{entry["integrity"]}"],\n'


def apply_record(lock_path: str, record: dict) -> list[str]:
    """Rewrite the lockfile in place. Idempotent; returns the steps it took (empty if none)."""
    name = record["package"]
    version = record["version"]
    entries = record["entries"]
    wrapper = next(entry for entry in entries if entry["name"] == name)
    platforms = [entry for entry in entries if entry["name"] != name]

    lines = open(lock_path, encoding="utf-8").read().splitlines(keepends=True)
    steps: list[str] = []

    index = _find_line(lines, name, version)
    if index == -1:
        raise LockPatchError(
            f"the lockfile has no {name}@{version} entry. Either the consumer does not depend "
            "on it, or it depends on a different version - in both cases there is nothing to "
            "reshape and the record does not apply."
        )

    line = lines[index]
    if wrapper["url"] not in line or wrapper["integrity"] not in line:
        lines[index] = _replace_url_and_integrity(line, name, version, wrapper)
        steps.append(f"{name}@{version}: url + integrity -> {wrapper['url']}")
    if platforms:
        lines[index], changed = _add_optional_dependencies(lines[index], name, version, platforms)
    else:
        changed = False
    if changed:
        steps.append(
            f"{name}@{version}: optionalDependencies += {', '.join(p['name'] for p in platforms)}"
        )

    # The platform packages need resolutions of their own, otherwise an optional dependency
    # is declared and never installed - and the resolution has to go into the lockfile's
    # `packages` map. Inserting it next to a line that merely *looks* like a sibling put a
    # four-element array inside a workspace's dependency map, and bun then refused the whole
    # file ("error: Expected a string / InvalidLockfile"), silently resolving from scratch -
    # which passed the integrity check by ignoring the lockfile altogether.
    insert_at = _packages_section(lines) + 1
    if insert_at == 0:
        raise LockPatchError(
            "the lockfile has no top-level \"packages\" map, so a platform package cannot be "
            "resolved; bun.lock format changed?"
        )

    for platform in platforms:
        if _find_line(lines, platform["name"], version) != -1:
            continue
        lines.insert(insert_at, _platform_line(platform))
        steps.append(f"{platform['name']}@{version}: added a resolution")
        insert_at += 1

    if steps:
        open(lock_path, "w", encoding="utf-8").write("".join(lines))
    return steps


def verify_record(lock_path: str, record: dict) -> list[str]:
    """Return every way the lockfile and the record disagree (empty means consistent)."""
    problems: list[str] = []
    name = record["package"]
    version = record["version"]
    lines = open(lock_path, encoding="utf-8").read().splitlines(keepends=True)

    for entry in record["entries"]:
        index = _find_line(lines, entry["name"], version)
        if index == -1:
            problems.append(f"{entry['name']}@{version}: no resolution in the lockfile")
            continue
        line = lines[index]
        if entry["url"] not in line:
            problems.append(f"{entry['name']}@{version}: entry does not name {entry['url']}")
        if entry["integrity"] not in line:
            problems.append(f"{entry['name']}@{version}: entry does not carry the recorded integrity")
        if entry["name"] != name:
            for field in ('"os": "linux"', '"cpu": "riscv64"', f'"libc": "{entry["libc"]}"'):
                if field not in line:
                    problems.append(f"{entry['name']}@{version}: entry is missing {field}")

    wrapper = next((line for line in lines if line.lstrip().startswith(_entry_prefix(name, version))), "")
    for entry in record["entries"]:
        if entry["name"] == name:
            continue
        if f'"{entry["name"]}"' not in wrapper:
            problems.append(f"{name}@{version}: optionalDependencies does not list {entry['name']}")
    return problems


# --- command line ------------------------------------------------------------------------


def _record(args: argparse.Namespace) -> int:
    record = build_record(args.registry, args.package, args.platform or [])
    text = json.dumps(record, indent=2) + "\n"
    if args.out:
        parent = os.path.dirname(os.path.abspath(args.out))
        os.makedirs(parent, exist_ok=True)
        open(args.out, "w", encoding="utf-8").write(text)
        for entry in record["entries"]:
            print(f"recorded {entry['name']}@{record['version']}: {entry['bytes']} bytes, {entry['integrity'][:24]}...")
    else:
        sys.stdout.write(text)
    return 0


def _load(record_path: str) -> dict:
    return json.load(open(record_path, encoding="utf-8"))


def _apply(args: argparse.Namespace) -> int:
    steps = apply_record(args.lock, _load(args.record))
    if not steps:
        print("lockfile already consistent with the record")
    for step in steps:
        print(step)
    return 0


def _verify(args: argparse.Namespace) -> int:
    problems = verify_record(args.lock, _load(args.record))
    if problems:
        for problem in problems:
            print(f"FAIL {problem}", file=sys.stderr)
        return 1
    print("lockfile consistent with the record")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    record = sub.add_parser("record", help="download the tarballs and record their digests")
    record.add_argument("--registry", required=True)
    record.add_argument("--package", required=True, help="the republished wrapper, name@version")
    record.add_argument(
        "--platform",
        action="append",
        metavar="NAME@VERSION:LIBс",
        help="a platform package and its npm libc value (glibc or musl)",
    )
    record.add_argument("--out")
    record.set_defaults(func=_record)

    apply = sub.add_parser("apply", help="reshape a lockfile from a record")
    apply.add_argument("--lock", required=True)
    apply.add_argument("--record", required=True)
    apply.set_defaults(func=_apply)

    verify = sub.add_parser("verify", help="check a lockfile against a record")
    verify.add_argument("--lock", required=True)
    verify.add_argument("--record", required=True)
    verify.set_defaults(func=_verify)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except LockPatchError as error:
        print(f"lock_patch: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
