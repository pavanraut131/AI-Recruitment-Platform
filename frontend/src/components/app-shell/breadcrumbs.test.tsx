import { screen, within } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"

import { queryKeys } from "@/lib/api/query-keys"
import { makeQueryClient } from "@/lib/query/query-client"
import { renderWithProviders } from "@/test/helpers"
import { makePerson } from "@/test/people"

import { Breadcrumbs } from "./breadcrumbs"

const pathname = vi.hoisted(() => ({ current: "/" }))
vi.mock("next/navigation", () => ({ usePathname: () => pathname.current }))

function renderAt(path: string, queryClient = makeQueryClient()) {
  pathname.current = path
  renderWithProviders(<Breadcrumbs />, { queryClient })
  return screen.getByRole("navigation", { name: "breadcrumb" })
}

describe("Breadcrumbs", () => {
  it("names a person's page after the Talent page that lists them, as the sidebar does (R3)", () => {
    const person = makePerson()
    const queryClient = makeQueryClient()
    queryClient.setQueryData(queryKeys.people.detail(person.id), person)

    const trail = renderAt(`/people/${person.id}`, queryClient)

    const talent = within(trail).getByRole("link", { name: "Talent" })
    expect(talent.getAttribute("href")).toBe("/talent")
    expect(within(trail).queryByText("People")).toBeNull()
    expect(within(trail).getByText("Ada Lovelace").getAttribute("aria-current")).toBe("page")
  })

  it("shows a short id until the person has loaded", () => {
    const trail = renderAt("/people/aaaaaaaa-0000-4000-8000-000000000009")

    expect(within(trail).getByRole("link", { name: "Talent" })).toBeTruthy()
    expect(within(trail).getByText("#aaaaaaaa")).toBeTruthy()
  })

  it("links Settings to its first section, not to the bare /settings redirect", () => {
    const trail = renderAt("/settings/team")

    expect(within(trail).getByRole("link", { name: "Settings" }).getAttribute("href")).toBe("/settings/profile")
  })

  it("has no trail on Home", () => {
    pathname.current = "/"
    renderWithProviders(<Breadcrumbs />)
    expect(screen.queryByRole("navigation")).toBeNull()
  })
})
