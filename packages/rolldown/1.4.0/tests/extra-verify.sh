# Release-specific hardware checks for rolldown 1.4.0, sourced by
# packages/rolldown/common/commands/verify: it runs after the base checks, uses
# $pkg_dir / $pkg / $PHYSICAL_* and reports through physical_check.

# Vite, the consumer this version exists for: vite@8.4.2 depends on rolldown ~1.4.0, and
# on riscv64 it cannot bundle anything without the binding above. The check installs
# vite from the same registry and builds a small app with it - TypeScript (rolldown's
# path) and CSS (lightningcss's path, a separate recipe). rolldown is pinned to the
# version under test, so a newer 1.4.x arriving through the group cannot stand in for it.
#
# Only the TypeScript build can fail this run. The CSS half depends on lightningcss's
# riscv64 binding, which another recipe publishes; when that is missing the check says
# so as "unknown" instead of blaming rolldown.
VITE_VERSION="8.4.2"
vite_dir="$PHYSICAL_WORK/vite"
rm -rf "$vite_dir"
mkdir -p "$vite_dir/src"
rolldown_version="$(node -p "require('$pkg_dir/package.json').version")"
cat >"$vite_dir/package.json" <<JSON
{
  "name": "rolldown-physical-vite",
  "private": true,
  "type": "module",
  "devDependencies": { "vite": "$VITE_VERSION" },
  "overrides": { "rolldown": "$rolldown_version" }
}
JSON
cat >"$vite_dir/index.html" <<'HTML'
<!doctype html>
<html>
  <body>
    <div id="app"></div>
    <script type="module" src="/src/main.ts"></script>
  </body>
</html>
HTML
printf 'export const greet = (name: string): string => `hello from ${name}`;\n' >"$vite_dir/src/lib.ts"
printf 'import { greet } from "./lib";\ndocument.querySelector("#app")!.textContent = greet("riscv64");\n' >"$vite_dir/src/main.ts"

if ! (cd "$vite_dir" && npm install --no-audit --no-fund --no-package-lock --ignore-scripts \
       --registry "${PHYSICAL_REGISTRY:?}" >"$PHYSICAL_WORK/vite-install.log" 2>&1); then
  sed -e 's/^/  /' "$PHYSICAL_WORK/vite-install.log" | tail -20 >&2
  physical_check vite-build unknown "vite@$VITE_VERSION could not be installed from the registry"
  exit 0
fi

if ! (cd "$vite_dir" && ./node_modules/.bin/vite build --logLevel warn) >"$PHYSICAL_WORK/vite-build.log" 2>&1; then
  sed -e 's/^/  /' "$PHYSICAL_WORK/vite-build.log" >&2
  physical_check vite-build error "vite@$VITE_VERSION cannot build a TypeScript app with rolldown@$rolldown_version"
  exit 14
fi
if ! grep -qs "hello from " "$vite_dir"/dist/assets/*.js; then
  physical_check vite-build error "the vite bundle lost the source string"
  exit 14
fi
physical_check vite-build ok "vite@$VITE_VERSION bundled TypeScript with rolldown@$rolldown_version"

# The CSS half: vite minifies CSS with lightningcss, and the prefix it adds for older
# Safari is lightningcss's own output, so its presence means the binding really ran.
printf '.a { display: flex; user-select: none }\n' >"$vite_dir/src/style.css"
printf 'import "./style.css";\n' >>"$vite_dir/src/main.ts"
rm -rf "$vite_dir/dist"
if (cd "$vite_dir" && ./node_modules/.bin/vite build --logLevel warn) >"$PHYSICAL_WORK/vite-css.log" 2>&1 \
   && grep -qs -- "-webkit-user-select:none" "$vite_dir"/dist/assets/*.css; then
  physical_check vite-css ok "vite minified CSS through lightningcss"
elif grep -qs "lightningcss" "$PHYSICAL_WORK/vite-css.log"; then
  physical_check vite-css unknown "lightningcss has no usable riscv64 binding in this registry (packages/lightningcss publishes it)"
else
  sed -e 's/^/  /' "$PHYSICAL_WORK/vite-css.log" >&2
  physical_check vite-css error "vite failed on CSS for a reason other than lightningcss"
  exit 14
fi
