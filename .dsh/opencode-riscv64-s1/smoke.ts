// S1 smoke: the smallest thing that proves the riscv64 libopentui.so talks to the JS renderer.
// Requires a TTY: run it under `script -qec "..." /dev/null` so the renderer has a real terminal.
import { BoxRenderable, TextRenderable, createCliRenderer } from "@opentui/core"

const renderer = await createCliRenderer({ exitOnCtrlC: false, targetFps: 30, useMouse: false })

const box = new BoxRenderable(renderer, {
  id: "smoke-box",
  border: true,
  borderStyle: "rounded",
  title: "riscv64",
  titleAlignment: "center",
  width: 46,
  height: 7,
  padding: 1,
})

box.add(
  new TextRenderable(renderer, {
    id: "smoke-text",
    content: "opencode/riscv64 smoke\nlibopentui.so is native riscv64",
  }),
)

renderer.root.add(box)
renderer.start()

await new Promise((resolve) => setTimeout(resolve, 800))

const stats = renderer.getStats?.()
renderer.destroy()
console.log("SMOKE_OK", JSON.stringify({ frames: stats?.frameCount ?? null }))
