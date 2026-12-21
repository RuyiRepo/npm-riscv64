# Sourced by recipe snippets. Not executable on its own.
#
# Two things differ between the steps of one action, and both have to be normalised here.
#
# 1. The working directory. fetch and the patch step start at the workspace root (/w), but
#    build and test start inside the source tree ("-w /w/{{src.dir}}/{{upstream.subdir}}",
#    i.e. /w/src here). The relative "src" therefore resolved to /w/src/src - measured: all
#    six native recipes died with "cd: /w/src/src: No such file or directory", and the
#    watcher recipe with "binding.gyp not found (cwd: /w/src/src)".
# 2. Where artifacts go. The publish step resolves every artifact under the source tree
#    (§6.1: `dir: out/x` is read as `src/out/x`), so the build output is <src>/out - which is
#    exactly what `$PWD/out` already is for a build step, and what codex's
#    `ROOT="$PWD"; VENDOR="$ROOT/out/..."` has been doing all along.
#
# After this file: WORKSPACE is the repository root, SRC_DIR is the source tree and OUT_DIR is
# where the artifacts belong, all absolute - in every step.
: "${SRC_DIR:=src}"

# The *outermost* such directory, not the nearest: upstream trees carry a packages/ and a
# scripts/ of their own (fff is a monorepo), and stopping at the first match resolved the
# workspace to /w/src - which sent the build back to /w/src/src.
WORKSPACE="$PWD"
while :; do
  parent="$(cd "$WORKSPACE/.." && pwd)"
  if [ "$parent" != "/" ] && [ -d "$parent/packages" ] && [ -f "$parent/scripts/step_dirs.sh" ]; then
    WORKSPACE="$parent"
  else
    break
  fi
done
if [ ! -d "$WORKSPACE/packages" ] || [ ! -f "$WORKSPACE/scripts/step_dirs.sh" ]; then
  echo "ERROR: no workspace root above $PWD (a directory with packages/ and scripts/step_dirs.sh)" >&2
  exit 1
fi

# The source tree always hangs off the workspace root - that is the same path whether the
# step starts at the root (fetch, patch) or inside the tree (build, test). Sniffing $PWD
# instead produced /w/src/src the moment a stray directory of that name existed.
case "$SRC_DIR" in
  /*) ;;
  *) SRC_DIR="$WORKSPACE/$SRC_DIR" ;;
esac
OUT_DIR="$SRC_DIR/out"
