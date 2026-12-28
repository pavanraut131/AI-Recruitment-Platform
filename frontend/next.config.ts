import type { NextConfig } from "next";

// Where the browser calls the API (src/lib/api/base-url.ts), read at build time:
// - an origin (development: http://localhost:8000, the default; the E2E stack): the client calls
//   it directly, and /api/* on Next's own port is rewritten to it as well;
// - "/" (same-origin mode, the production web image's default, frontend/Dockerfile.e2e): the API
//   is on the page's own origin behind a proxy that routes /api/* to the backend (the release
//   stack's Caddy, E5). Every API URL in the bundle is relative and there is no rewrite, so one
//   image serves any hostname ("build once, deploy anywhere", EPIC-05 §4.2).
const apiUrl = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const apiOrigin = apiUrl.replace(/\/+$/, "");
const apiSameOrigin = apiOrigin === "";

// Security headers on every page and static file (the API sets its own, app.platform
// .security_headers). They travel with the app, so the release stack's Caddy and E5's load
// balancer need no header configuration. Browsers ignore Strict-Transport-Security over plain
// http (development), and apply it once a page came over https. A Content-Security-Policy needs
// nonces for Next's inline scripts: backlog.
const SECURITY_HEADERS = [
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "Strict-Transport-Security", value: "max-age=31536000" },
];

const nextConfig: NextConfig = {
  output: "standalone",
  // No "X-Powered-By: Next.js".
  poweredByHeader: false,
  env: {
    NEXT_PUBLIC_API_URL: apiUrl,
  },
  async redirects() {
    // `/settings` opens its first section, which every member has. Here rather than a page that
    // calls redirect(): that one logged "cannot have a negative time stamp" in development
    // (walkthrough 2026-12-28, B4). Not permanent, so the first section can change.
    return [{ source: "/settings", destination: "/settings/profile", permanent: false }];
  },
  async headers() {
    return [{ source: "/:path*", headers: SECURITY_HEADERS }];
  },
  async rewrites() {
    // Only for an absolute API URL. On one origin the proxy in front sends /api/* to the backend
    // before Next sees it; a rewrite to the same path would only loop.
    if (apiSameOrigin) return [];
    return [
      {
        source: "/api/:path*",
        destination: `${apiOrigin}/api/:path*`,
      },
    ];
  },
};

export default nextConfig;
