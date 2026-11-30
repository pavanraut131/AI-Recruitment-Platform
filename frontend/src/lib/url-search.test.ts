import { describe, expect, it, vi } from "vitest"

import { setSearchParams } from "./url-search"

function fakeSetParams() {
  return vi.fn<(values: { q?: string | null; page?: number | null }, options?: object) => Promise<URLSearchParams>>(() =>
    Promise.resolve(new URLSearchParams()),
  )
}

describe("setSearchParams", () => {
  it("on the first page writes only q, debounced: no second write of an unchanged page", () => {
    const setParams = fakeSetParams()
    setSearchParams(setParams, "ada", 1, 300)
    expect(setParams).toHaveBeenCalledTimes(1)
    expect(setParams.mock.calls[0][0]).toEqual({ q: "ada" })
    expect(setParams.mock.calls[0][1]).toMatchObject({ limitUrlUpdates: { method: "debounce", timeMs: 300 } })
  })

  it("past the first page clears page at once, and debounces q on its own", () => {
    const setParams = fakeSetParams()
    setSearchParams(setParams, "ada", 3, 300)
    expect(setParams.mock.calls).toEqual([
      [{ page: null }],
      [{ q: "ada" }, { limitUrlUpdates: expect.objectContaining({ method: "debounce", timeMs: 300 }) }],
    ])
  })

  it("clearing the search applies at once", () => {
    const setParams = fakeSetParams()
    setSearchParams(setParams, "", 1, 300)
    expect(setParams.mock.calls).toEqual([[{ q: null }, { limitUrlUpdates: undefined }]])
  })
})
