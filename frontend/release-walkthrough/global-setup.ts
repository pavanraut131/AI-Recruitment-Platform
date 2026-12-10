import { rmSync } from "node:fs"
import path from "node:path"

import { RESULTS_DIR } from "./support"

/**
 * Starts each walkthrough from empty results, so the index shows this run only. Lighthouse's
 * reports (walkthrough-results/lighthouse/, make release-lighthouse) are kept.
 */
export default function globalSetup(): void {
  for (const entry of ["screenshots", "artifacts", "report", "screens.jsonl", "findings.jsonl", "index.html"]) {
    rmSync(path.join(RESULTS_DIR, entry), { recursive: true, force: true })
  }
}
