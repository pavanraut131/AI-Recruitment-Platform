const DEFAULT_API_URL = "http://localhost:8000"

/**
 * The API's origin (`NEXT_PUBLIC_API_URL`, baked in at build time), without a trailing slash.
 *
 * `/` means **the page's own origin**: one origin with a proxy that routes `/api/*` to the
 * backend and everything else to Next (EPIC-02 spec §4.1; the release stack's Caddy, and E5's
 * load balancer). `API_URL` is then `""` and every API URL is relative (`/api/v2/...`), so one
 * build serves whichever domain it is deployed on.
 */
export const API_URL = (process.env.NEXT_PUBLIC_API_URL || DEFAULT_API_URL).replace(/\/+$/, "")

/** Whether the API is on the page's own origin (`NEXT_PUBLIC_API_URL=/`): its URLs are relative. */
export const API_SAME_ORIGIN = API_URL === ""

/**
 * Root of the `/api/v2` application (ADR 0008). The generated paths are
 * relative to it (`/campaigns`, …), as the document's `servers` entry says.
 */
export const API_V2_BASE_URL = `${API_URL}/api/v2`
