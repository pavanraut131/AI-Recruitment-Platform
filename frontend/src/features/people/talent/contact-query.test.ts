import { describe, expect, it } from "vitest"

import { isContactQuery } from "./contact-query"

// The backend's cases (tests/talent/test_search.py, test_contact_queries): both sides must agree,
// or a query would go to the search the backend then answers in the other mode.
describe("isContactQuery", () => {
  it.each([
    ["jane@example.com", true],
    ["@acme", true],
    ["+91 98765 43210", true],
    ["98765-43210", true],
    ["(020) 7946 0958", true],
    ["Go developer", false],
    ["Python 3.12", false],
    ["12345 payments", false],
  ])("%s → %s", (query, contact) => {
    expect(isContactQuery(query)).toBe(contact)
  })
})
