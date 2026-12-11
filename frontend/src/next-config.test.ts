// @vitest-environment node
import type { NextConfig } from "next"
import { afterEach, describe, expect, it, vi } from "vitest"

/*
 * next.config.ts in its two modes (EPIC-05 §4.2): an absolute API URL
 * (development, the E2E stack) rewrites /api/* to it; same-origin mode
 * (NEXT_PUBLIC_API_URL=/, the production web image) has no rewrite, since the
 * proxy in front routes /api/* before Next sees it.
 */
async function configWith(apiUrl: string | undefined): Promise<NextConfig> {
  vi.stubEnv("NEXT_PUBLIC_API_URL", apiUrl)
  vi.resetModules()
  return (await import("../next.config")).default
}

async function rewritesOf(config: NextConfig) {
  return (await config.rewrites?.()) ?? []
}

afterEach(() => {
  vi.unstubAllEnvs()
  vi.resetModules()
})

describe("next.config.ts", () => {
  it("rewrites /api/* to the local backend by default (development unchanged)", async () => {
    const config = await configWith(undefined)
    expect(config.env?.NEXT_PUBLIC_API_URL).toBe("http://localhost:8000")
    expect(await rewritesOf(config)).toEqual([{ source: "/api/:path*", destination: "http://localhost:8000/api/:path*" }])
  })

  it("rewrites /api/* to an absolute API URL, without a doubled slash", async () => {
    const config = await configWith("https://api.hireflow.example/")
    expect(await rewritesOf(config)).toEqual([
      { source: "/api/:path*", destination: "https://api.hireflow.example/api/:path*" },
    ])
  })

  it("has no /api rewrite in same-origin mode (NEXT_PUBLIC_API_URL=/)", async () => {
    const config = await configWith("/")
    expect(config.env?.NEXT_PUBLIC_API_URL).toBe("/")
    expect(await rewritesOf(config)).toEqual([])
  })
})
