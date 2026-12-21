// S1 scratch: give @opentui/core's JS a riscv64 path.
// Upstream hard-codes arm64/x64 in node-asset-target.ts and the runtime-assets loaders, so the
// published dist throws before it ever reaches OPENTUI_LIB_PATH. These two edits are the JS half
// of upstream_increments entry #other (the .so half lives in build.zig / build-ffmpeg.ts).
import { readFileSync, writeFileSync, readdirSync } from "node:fs"
import { join } from "node:path"

const root = process.argv[2]
if (!root) throw new Error("usage: patch-core.mjs <@opentui/core package dir>")

const GUARD =
  'target.arch !== "arm64" && target.arch !== "x64") {'
const GUARD_PATCHED =
  'target.arch !== "arm64" && target.arch !== "x64" && target.arch !== "riscv64") {'

const ARM64_LINUX =
  '      return (await import("@opentui/core-linux-arm64")).default;\n    }\n'
const ARM64_LINUX_PATCHED =
  ARM64_LINUX +
  '    if (process.arch === "riscv64") {\n' +
  '      return (await import("@opentui/core-linux-riscv64")).default;\n' +
  '    }\n'

let touched = 0
for (const file of readdirSync(root)) {
  if (!/^chunk-(bun|node)-.*\.js$/.test(file)) continue
  const path = join(root, file)
  let text = readFileSync(path, "utf8")
  const before = text
  if (text.includes(GUARD)) text = text.replace(GUARD, GUARD_PATCHED)
  if (text.includes(ARM64_LINUX) && !text.includes("core-linux-riscv64")) {
    text = text.replace(ARM64_LINUX, ARM64_LINUX_PATCHED)
  }
  if (text !== before) {
    writeFileSync(path, text)
    touched += 1
    console.log("patched", file)
  }
}
if (!touched) throw new Error("no chunk matched; the dist layout changed")
console.log("patched files:", touched)
