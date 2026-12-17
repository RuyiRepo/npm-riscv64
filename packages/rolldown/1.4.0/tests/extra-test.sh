# Release-specific checks for rolldown 1.4.0, sourced by
# packages/rolldown/common/commands/test (not run on its own): it uses that step's
# variables ($work, $version, $BINDING_PKG, $BINDING_NAME, $recipe_dir) and its `fail`.
# 1.3.3 has no such fragment, which is how the shared step stays one file for both.

# Vite is why this version exists: vite@8.4.2 depends on rolldown ~1.4.0, and with
# upstream's rolldown it stops on riscv64 before it bundles anything ("Cannot find native
# binding", measured on the K3). The check below installs that vite with the rolldown
# packed above in place of upstream's and runs both of vite's paths: a production build, which is rolldown
# bundling, and the dev server, which transforms TypeScript per request through the same
# binding.
#
# The fixture has no CSS on purpose. vite minifies CSS with lightningcss, which is a
# separate native package (packages/lightningcss) and not what this step tests; a
# TypeScript-only app needs nothing native but rolldown (measured: the build succeeds
# with lightningcss's riscv64 binding absent). The hardware verify step runs the CSS
# path too, against the registry, where both packages are published.
VITE_VERSION="8.4.2"
echo "== vite $VITE_VERSION on this rolldown"
vite_dir="$work/vite"
rm -rf "$vite_dir"
cp -r "$recipe_dir/tests/vite" "$vite_dir"
node - "$vite_dir/package.json" "$VITE_VERSION" "$work/app/rolldown-$version.tgz" \
  "$work/app/rolldown-binding-linux-riscv64-$ABI-$version.tgz" "$BINDING_PKG" <<'JS'
const fs = require("node:fs");
const [, , file, vite, wrapperTgz, bindingTgz, bindingPkg] = process.argv;
fs.writeFileSync(file, JSON.stringify({
  name: "rolldown-riscv64-vite",
  private: true,
  type: "module",
  devDependencies: { vite, rolldown: `file:${wrapperTgz}`, [bindingPkg]: `file:${bindingTgz}` },
}, null, 2) + "\n");
JS
(
  cd "$vite_dir"
  npm install --no-audit --no-fund --no-package-lock --ignore-scripts >/dev/null
)
# The packed rolldown is a direct dependency of the app, and vite's "~1.4.0" is satisfied
# by it, so npm hoists that one copy. Not an "overrides" entry with a file: spec: npm 9,
# which the glibc test image ships, rejects that ("Invalid comparator: file:...",
# measured with 9.2.0). A second copy under vite would mean vite is not using ours.
[ ! -e "$vite_dir/node_modules/vite/node_modules/rolldown" ] \
  || fail "vite got its own copy of rolldown instead of the packed one"
resolved="$(cd "$vite_dir" && node -p 'require("rolldown/package.json").version')"
[ "$resolved" = "$version" ] || fail "vite resolved rolldown@$resolved, expected the packed $version"
[ -f "$vite_dir/node_modules/$BINDING_PKG/$BINDING_NAME" ] || fail "the vite app has no $BINDING_PKG"
echo "[test] vite@$(cd "$vite_dir" && node -p 'require("vite/package.json").version') with rolldown@$resolved and $BINDING_PKG"

(cd "$vite_dir" && ./node_modules/.bin/vite build --logLevel warn)
node - "$vite_dir/dist" <<'JS'
const fs = require("node:fs");
const path = require("node:path");
const dist = process.argv[2];
const assets = fs.readdirSync(path.join(dist, "assets")).filter((f) => f.endsWith(".js"));
if (assets.length !== 1) {
  console.error(`[test] vite build emitted ${assets.length} JS assets, expected 1`);
  process.exit(1);
}
const code = fs.readFileSync(path.join(dist, "assets", assets[0]), "utf8");
// The string survives bundling; the type annotation does not survive the TS transform.
if (!code.includes("hello from ") || code.includes(": string")) {
  console.error(`[test] the bundle is not what vite should produce:\n${code}`);
  process.exit(1);
}
const html = fs.readFileSync(path.join(dist, "index.html"), "utf8");
if (!html.includes(`/assets/${assets[0]}`)) {
  console.error(`[test] index.html does not reference ${assets[0]}:\n${html}`);
  process.exit(1);
}
console.log(`[test] vite build: index.html -> assets/${assets[0]} (${code.length} bytes)`);
JS

# The dev server answers module requests by transforming the file on demand. It is run
# from node directly so its PID is the server's, and stopped whatever the outcome.
port=$((20000 + RANDOM % 20000))
(cd "$vite_dir" && exec node node_modules/vite/bin/vite.js --host 127.0.0.1 --port "$port" --strictPort \
  --logLevel warn) > "$work/vite-dev.log" 2>&1 &
dev_pid=$!
trap 'kill "$dev_pid" 2>/dev/null || true' EXIT
served=""
for _ in $(seq 60); do
  if served="$(node -e '
    fetch(process.argv[1]).then(async (r) => {
      if (!r.ok) process.exit(1);
      process.stdout.write(await r.text());
    }).catch(() => process.exit(1));
  ' "http://127.0.0.1:$port/src/lib.ts" 2>/dev/null)"; then
    break
  fi
  kill -0 "$dev_pid" 2>/dev/null || break
  sleep 1
done
kill "$dev_pid" 2>/dev/null || true
wait "$dev_pid" 2>/dev/null || true
trap - EXIT
if [ -z "$served" ]; then
  sed -e 's/^/  /' "$work/vite-dev.log" >&2
  fail "the vite dev server did not serve /src/lib.ts"
fi
case "$served" in
  *"export const greet = (name) =>"*) ;;
  *) printf '%s\n' "$served" >&2; fail "the dev server did not strip the TypeScript types" ;;
esac
echo "[test] vite dev server: /src/lib.ts transformed on request"
