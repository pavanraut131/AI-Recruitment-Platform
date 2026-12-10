import { existsSync, readFileSync, writeFileSync } from "node:fs"
import path from "node:path"

import { FINDINGS_FILE, RESULTS_DIR, SCREENS_FILE } from "./support"

type Screen = { name: string; title: string; theme: string; file: string; who: string; path: string }
type Finding = Record<string, unknown> & { kind: string }

function lines<T>(file: string): T[] {
  if (!existsSync(file)) return []
  return readFileSync(file, "utf-8")
    .split("\n")
    .filter(Boolean)
    .map((line) => JSON.parse(line) as T)
}

const escape = (text: string) =>
  text.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c] ?? c)

/**
 * walkthrough-results/index.html: every screen of the run, light and dark side
 * by side, in the checklist's order, then what the browser reported (axe,
 * console errors, failed requests), for the owner's review.
 */
export default function globalTeardown(): void {
  const screens = lines<Screen>(SCREENS_FILE)
  const findings = lines<Finding>(FINDINGS_FILE)
  const byName = new Map<string, Screen[]>()
  for (const screen of screens) byName.set(screen.name, [...(byName.get(screen.name) ?? []), screen])

  const rows = [...byName.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([name, shots]) => {
      const first = shots[0]
      const images = shots
        .map((s) => `<figure><a href="screenshots/${s.file}"><img src="screenshots/${s.file}" loading="lazy" alt="${escape(`${s.title} (${s.theme})`)}"></a><figcaption>${s.theme}</figcaption></figure>`)
        .join("")
      return `<section><h2>${escape(name)} · ${escape(first.title)}</h2><p>${escape(first.who || "signed out")} · <code>${escape(first.path)}</code></p><div class="shots">${images}</div></section>`
    })
    .join("\n")

  const axe = new Map<string, { impact: string; help: string; screens: Set<string> }>()
  for (const f of findings.filter((f) => f.kind === "axe")) {
    const key = String(f.id)
    const entry = axe.get(key) ?? { impact: String(f.impact), help: String(f.help), screens: new Set<string>() }
    entry.screens.add(`${f.screen} (${f.theme})`)
    axe.set(key, entry)
  }
  const axeRows = [...axe.entries()]
    .map(([id, e]) => `<tr><td>${escape(e.impact)}</td><td>${escape(id)}</td><td>${escape(e.help)}</td><td>${escape([...e.screens].join(", "))}</td></tr>`)
    .join("")
  const other = findings
    .filter((f) => f.kind !== "axe")
    .map((f) => `<li><code>${escape(JSON.stringify(f))}</code></li>`)
    .join("")

  writeFileSync(
    path.join(RESULTS_DIR, "index.html"),
    `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>HireFlow AI release walkthrough</title>
<style>body{font:14px system-ui,sans-serif;margin:24px;color:#18181b}h2{font-size:15px;margin:32px 0 4px}p{margin:0 0 8px;color:#66666d}
.shots{display:flex;gap:12px;flex-wrap:wrap}figure{margin:0}img{max-width:640px;max-height:520px;border:1px solid #e6e5e1}figcaption{color:#66666d;font-size:12px}
table{border-collapse:collapse}td{border-top:1px solid #e6e5e1;padding:4px 8px;vertical-align:top}</style></head><body>
<h1>Release walkthrough · ${new Date().toISOString().slice(0, 16).replace("T", " ")} UTC</h1>
<p>${byName.size} screens. The checklist: docs/release/walkthrough.md.</p>
<h2>Axe (every impact)</h2><table>${axeRows || "<tr><td>none</td></tr>"}</table>
<h2>Console errors and failed requests</h2><ul>${other || "<li>none</li>"}</ul>
${rows}
</body></html>
`,
  )
}
