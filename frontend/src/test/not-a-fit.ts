import { fireEvent, screen, within } from "@testing-library/react"

/*
 * Answering the "Not a fit" form (E7-06) in tests: every way of marking a
 * candidate not a fit opens it first. Not used by product code.
 */

/** Pick `reason` (its label), optionally a note, and confirm. Returns the dialog. */
export async function giveNotAFitReason(
  reason = "Not enough experience",
  { note }: { note?: string } = {},
): Promise<HTMLElement> {
  const dialog = await screen.findByRole("dialog", { name: /^Not a fit: / })
  fireEvent.click(within(dialog).getByRole("radio", { name: reason }))
  if (note !== undefined) {
    fireEvent.change(within(dialog).getByRole("textbox", { name: /^Note/ }), { target: { value: note } })
  }
  fireEvent.click(within(dialog).getByRole("button", { name: /^Mark (\d+ )?not a fit$/ }))
  return dialog
}
