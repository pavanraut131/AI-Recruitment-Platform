import { fireEvent, screen, within } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"

import { installDomPolyfills, renderWithProviders } from "@/test/helpers"

import { CommandPaletteProvider } from "./command-palette"

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }))

function renderPalette() {
  return renderWithProviders(
    <CommandPaletteProvider>
      <main>The page</main>
    </CommandPaletteProvider>,
  )
}

function openPalette() {
  fireEvent.keyDown(document, { key: "k", ctrlKey: true })
  return screen.findByRole("dialog")
}

describe("the command palette (R3 walkthrough: its accessibility)", () => {
  beforeEach(() => installDomPolyfills())

  it("keeps its hidden title inside the dialog, so nothing of it sits in the page while closed", async () => {
    renderPalette()
    expect(screen.queryByText("Command palette")).toBeNull()

    const dialog = await openPalette()
    expect(screen.getByRole("dialog", { name: "Command palette", description: "Go to a page or run an action" })).toBe(dialog)
    expect(within(dialog).getByText("Command palette")).toBeTruthy()
  })

  it("has only groups and options in its listbox (the hairline between groups is decorative)", async () => {
    renderPalette()
    const dialog = await openPalette()
    const listbox = within(dialog).getByRole("listbox")

    expect(within(listbox).queryAllByRole("separator")).toEqual([])
    expect(listbox.querySelector("[data-slot='command-separator']")?.getAttribute("aria-hidden")).toBe("true")
    expect(within(listbox).getAllByRole("group")).toHaveLength(2)
    expect(within(dialog).getByRole("combobox", { name: "Go to a page or run an action" })).toBeTruthy()
  })

  it("hides the hairline while searching, as cmdk's own separator did", async () => {
    renderPalette()
    const dialog = await openPalette()
    fireEvent.change(within(dialog).getByRole("combobox"), { target: { value: "campaigns" } })

    expect(await within(dialog).findByRole("option", { name: "Go to Campaigns" })).toBeTruthy()
    expect(dialog.querySelector("[data-slot='command-separator']")).toBeNull()
  })
})
