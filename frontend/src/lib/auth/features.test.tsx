import { QueryClientProvider } from "@tanstack/react-query"
import { renderHook } from "@testing-library/react"
import type { ReactNode } from "react"
import { describe, expect, it } from "vitest"

import { makeQueryClient } from "@/lib/query/query-client"
import { meAs, signInForTest } from "@/test/auth"

import { hasFeature, useFeature, type Feature } from "./features"
import type { Me } from "./session"

function renderUseFeature(feature: Feature, me: Me | null) {
  const queryClient = makeQueryClient()
  signInForTest(queryClient, me)
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  )
  return renderHook(() => useFeature(feature), { wrapper })
}

describe("hasFeature", () => {
  it("reads the active agency's flags from Me", () => {
    const me = meAs("viewer", { features: ["semantic_search"] })
    expect(hasFeature(me, "semantic_search")).toBe(true)
    expect(hasFeature(me, "talent_rediscovery")).toBe(false)
  })

  it("has nothing on without flags, or before /me has loaded", () => {
    expect(hasFeature(meAs("owner"), "semantic_search")).toBe(false)
    expect(hasFeature(undefined, "semantic_search")).toBe(false)
  })
})

describe("useFeature", () => {
  it("is on only for the flags the signed-in user's agency has", () => {
    const me = meAs("recruiter", { features: ["semantic_search", "talent_rediscovery"] })
    expect(renderUseFeature("semantic_search", me).result.current).toBe(true)
    expect(renderUseFeature("talent_rediscovery", me).result.current).toBe(true)
    expect(renderUseFeature("talent_rediscovery", meAs("owner", { features: ["semantic_search"] })).result.current).toBe(false)
  })

  it("is off when nobody is signed in", () => {
    expect(renderUseFeature("semantic_search", null).result.current).toBe(false)
  })
})
