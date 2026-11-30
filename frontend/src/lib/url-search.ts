import { debounce, type Options } from "nuqs"

/**
 * A list's search box in the URL (`?q=…`, ADR 0007): what the lists' `setSearch` does with
 * nuqs's `setParams` for `{ q, page }`.
 *
 * - The search term is written to the URL debounced (`debounceMs`), so typing does not rewrite
 *   the URL on every key; the request follows its own debounced value.
 * - A new search goes back to the first page, but `page` is cleared only when the list is past
 *   page 1, and then at once, never debounced with `q`.
 *
 * Why not `setParams({ q, page: null }, { debounce })`: nuqs debounces each key on its own, so
 * `page` reached the URL in a second write about 150 ms after `q`, even when it was not set
 * (a write that changes nothing). Every such write is an external `history.replaceState` for
 * Next.js, which answers it with a router "restore" that takes priority over a navigation in
 * flight. A click on a result in that window (a Talent row's name, as soon as the results
 * appeared) started a navigation that the late write then undid: the URL went back, or the
 * page never rendered (sprint 9, R1; the E2E hero flow's step 8).
 */
export function setSearchParams(
  setParams: (
    values: { q?: string | null; page?: number | null },
    options?: Options,
  ) => Promise<URLSearchParams>,
  value: string,
  page: number,
  debounceMs: number,
): void {
  if (page > 1) void setParams({ page: null })
  void setParams({ q: value || null }, { limitUrlUpdates: value ? debounce(debounceMs) : undefined })
}
