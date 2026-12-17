set -euo pipefail

# This build installs from the group registry, which used to serve an incomplete copy of
# yargs 17.7.3 (mocha's CLI dependency) and of several esbuild versions - the pin that
# stood here is gone because those entries are no longer served (verified 2026-12-15 with
# `scripts/check_registry_holes.py --verify`). If a test step dies on a file missing
# inside a dependency, run that detector before adding anything back.

# Install the JS side without running upstream lifecycle scripts: node-gyp-build
# would only look for a prebuilt binary, and we want a from-source build.
npm install --ignore-scripts --no-audit --no-fund

# Build with node-gyp from npm, never with the image's copy. Debian's node-gyp package
# patches addon.gypi to link *every* Linux addon against the distribution's shared node
# library (-lnode), so the .node file it produces needs libnode.so.<abi> on the machine
# that loads it - which an official, monolithic node (the one a consumer installs) does
# not provide, and which disappears when the distro package is upgraded. Measured on a
# Debian node: the same sources built with /usr/bin/node-gyp carry
# "NEEDED libnode.so.<abi>", built with upstream node-gyp they carry only "NEEDED
# libc.so.6", and the latter loads under both a distro node and an official one.
GYP_HOME="${HOME:-$PWD}/.node-gyp-upstream"
npm install -g --prefix "$GYP_HOME" node-gyp --no-audit --no-fund --loglevel error
GYP="$GYP_HOME/bin/node-gyp"
# node-gyp wants a directory holding include/node; Debian keeps the headers in /usr,
# an official node tarball next to its bin/. Probing beats downloading a matching
# header tarball, which is what node-gyp would otherwise do.
nodedir=""
for candidate in /usr "$(dirname "$(dirname "$(command -v node)")")"; do
  [ -f "$candidate/include/node/node.h" ] && { nodedir="$candidate"; break; }
done
if [ -n "$nodedir" ]; then
  "$GYP" rebuild --nodedir="$nodedir"
else
  "$GYP" rebuild
fi

# Which C library this job builds for. The prebuild's *file name* carries it
# (bufferutil.glibc.node / bufferutil.musl.node): node-gyp-build resolves the libc from
# the name tags, and an untagged file would match both libcs - a musl consumer would
# load a glibc binary and fail at load time (D43/V4).
libc="${RISCV_LIBC:-glibc}"
case "$libc" in
  # The markers are prefixes of nothing they could also match: glibc's loader path
  # contains "libc.so.6", musl's "libc.musl". A looser marker would accept both and
  # defeat the check (that is how a glibc binary ends up under a musl name).
  glibc) loader_marker="libc.so.6" ;;
  musl) loader_marker="libc.musl" ;;
  *) echo "ERROR: RISCV_LIBC=$libc is not a known ABI" >&2; exit 1 ;;
esac

mkdir -p prebuilds/linux-riscv64
artifact="prebuilds/linux-riscv64/bufferutil.$libc.node"
cp build/Release/bufferutil.node "$artifact"

# The consumer's node is not the distro's node, so the artifact must not depend on the
# distro's libnode: assert the link line rather than trusting the build above to have
# avoided it (an image that ships the patched node-gyp would otherwise publish an addon
# that only loads on the machine that built it).
if readelf -d "$artifact" | grep -q 'NEEDED.*libnode'; then
  echo "ERROR: $artifact links against libnode ($libc)" >&2
  readelf -d "$artifact" | grep NEEDED >&2
  echo "  the addon was linked against the distribution's shared node library" >&2
  exit 1
fi

# The build image and the ABI have to agree, and this is the cheapest place to notice
# that they do not: a glibc toolchain asked to build for musl would otherwise ship the
# glibc binary under a musl name, which fails only on a consumer's machine.
links="$(ldd "$artifact" 2>/dev/null || true)"
case "$links" in
  *"statically linked"*|*"Not a dynamic executable"*)
    echo "[build] $artifact is statically linked (no C library dependency)" ;;
  *)
    printf '%s' "$links" | grep -q "$loader_marker" \
      || { echo "ERROR: $artifact does not link against $loader_marker" >&2
           printf '%s\n' "$links" >&2
           echo "  the build image is not a $libc image (RISCV_LIBC=$libc)" >&2
           exit 1; } ;;
esac

ls -l prebuilds/linux-riscv64/
file "$artifact"
