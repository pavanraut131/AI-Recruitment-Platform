/** Phone punctuation the backend strips before counting digits (`talent.service._PHONE_PUNCTUATION`). */
const PHONE_PUNCTUATION = /[\s()+./-]/g

/**
 * Whether a search looks like an email address or a phone number: it contains
 * `@`, or it has five digits or more that make up most of it (spec EPIC-06-08
 * §9). The backend's `talent.service.is_contact_query`, kept in step (the tests
 * share its cases): such a search keeps today's name and contact search (§4.1),
 * because the talent index holds no contact details.
 */
export function isContactQuery(query: string): boolean {
  if (query.includes("@")) return true
  const compact = query.replace(PHONE_PUNCTUATION, "")
  const digits = [...compact].filter((ch) => ch >= "0" && ch <= "9").length
  return digits >= 5 && digits * 2 > compact.length
}
