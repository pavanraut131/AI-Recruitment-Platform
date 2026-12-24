"use client"

import * as React from "react"
import { parseAsInteger, parseAsString, parseAsStringLiteral, useQueryStates } from "nuqs"

import type { PeopleListParams, TalentSearchParams } from "@/lib/api/query-keys"
import { setSearchParams } from "@/lib/url-search"
import { useDebouncedValue } from "@/lib/use-debounced-value"

import { isContactQuery } from "./contact-query"

export const TALENT_PAGE_SIZE = 20
/** Typing in the search box updates the URL, and fetches, at most this often. */
export const SEARCH_DEBOUNCE_MS = 300
/** The search by meaning answers with this many people at most (the API's maximum), best first, on one page. */
export const TALENT_SEARCH_LIMIT = 50
/** The search by meaning needs this many characters (the API's minimum); a shorter one searches names. */
const SEARCH_MIN_LENGTH = 2

/**
 * The Talent list's URL state (ADR 0007): `?q=ada&page=2`, and `by=name` when an
 * agency with talent search (E6-06) searches names and emails instead. Defaults
 * are left out, so `/talent` is the first page of everyone.
 */
export const talentSearchParams = {
  q: parseAsString.withDefault(""),
  page: parseAsInteger.withDefault(1),
  by: parseAsStringLiteral(["name"] as const),
}

/**
 * Which request answers the search box:
 * - `semantic`: `GET /talent/search`, by meaning and words, best first (E6-06). Only with the
 *   agency's `semantic_search` flag, a search of two characters or more, not `by=name`, and not
 *   an email address or a phone number (those keep the name and contact search, spec §4.1).
 * - `list`: `GET /people`, everyone, or a search on name or email, most recently updated first,
 *   in pages: the page as it was before talent search, and as it stays without the flag.
 */
export type TalentSearchMode = "semantic" | "list"

export function useTalentParams({ semanticSearch }: { semanticSearch: boolean }) {
  const [{ q, page, by }, setParams] = useQueryStates(talentSearchParams)

  // nuqs returns the typed value at once and debounces only the URL, so the
  // request (keyed by these params) follows the debounced value. A new search
  // also goes back to page 1: the request follows the search and its page as
  // one debounced value, so it never fetches page 1 of the old search first
  // (the URL is written by setSearchParams, see there). Paging on its own, and
  // clearing the search, apply at once.
  const currentPage = Math.max(1, page)
  const typed = React.useMemo(() => ({ q, page: currentPage }), [q, currentPage])
  const settled = useDebouncedValue(typed, SEARCH_DEBOUNCE_MS)
  const typing = q.trim() !== "" && q !== settled.q
  const search = q.trim() === "" ? "" : settled.q.trim()
  const requestPage = typing ? settled.page : currentPage

  // The mode follows the settled search too, so typing never switches it on every key.
  const byName = semanticSearch && by === "name"
  const mode: TalentSearchMode =
    semanticSearch && !byName && search.length >= SEARCH_MIN_LENGTH && !isContactQuery(search) ? "semantic" : "list"

  const apiParams = React.useMemo<PeopleListParams>(
    () => ({ ...(search && { q: search }), page: requestPage, page_size: TALENT_PAGE_SIZE }),
    [search, requestPage],
  )
  const searchParams = React.useMemo<TalentSearchParams>(() => ({ q: search, limit: TALENT_SEARCH_LIMIT }), [search])

  return {
    q,
    page: currentPage,
    mode,
    /** Searching names and emails although the agency has talent search (`?by=name`). */
    byName,
    apiParams,
    searchParams,
    hasSearch: q.trim() !== "",
    setSearch: (value: string) => setSearchParams(setParams, value, currentPage, SEARCH_DEBOUNCE_MS),
    setPage: (value: number) => void setParams({ page: value <= 1 ? null : value }),
    setByName: (value: boolean) => void setParams({ by: value ? "name" : null, page: null }),
    clearSearch: () => void setParams({ q: null, page: null }),
  }
}
