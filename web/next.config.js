// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
// The value of PHASE_DEVELOPMENT_SERVER in next/constants, written out so the config also
// evaluates where node_modules is not installed (tests/test_web_build_gates.py).
const PHASE_DEVELOPMENT_SERVER = 'phase-development-server'

/** @type {import('next').NextConfig} */
const shared = {
  reactStrictMode: false,
  // The static export has no image optimizer, and the backend serves every file of the
  // export as it is (vaf/harness/ui_bundle.py), so /_next/image would be nothing but a 404.
  images: {
    unoptimized: true,
  },
  experimental: {
    // Next.js 16.4's upgrade reminder fetches the npm advisory list during `next build`
    // and, under a coding agent's environment (CLAUDECODE, CURSOR_AGENT, AI_AGENT and
    // others), stops the build with exit 1 on its first run while the installed Next.js
    // has an open advisory. VAF builds the web interface at start with the environment it
    // was started from, so that stop would leave the web UI down. Advisories reach this
    // repository through Dependabot instead.
    agentUpgrade: false,
  },
  // Disable the Next.js dev indicator
  devIndicators: false,
}

module.exports = (phase) => {
  if (phase === PHASE_DEVELOPMENT_SERVER) {
    // `next dev`, the development lane: the pages come from the dev server, the API, the
    // sounds and the sockets from a running VAF backend (VAF_DEV_BACKEND, default the plain
    // 8001). The backend admits this page's origin cross-origin only when it was started with
    // VAF_WEB_UI_DEV_ORIGIN naming it (docs/web-ui/WEB_UI.md, Development). To the backend all
    // that these rewrites pass on comes from this machine, whose requests need no sign-in, so the
    // server listens on 127.0.0.1 only (package.json, "dev"): on the network it would hand VAF to
    // everybody who reaches it.
    const backend = (process.env.VAF_DEV_BACKEND || 'http://127.0.0.1:8001').replace(/\/+$/, '')
    return {
      ...shared,
      async rewrites() {
        return [
          { source: '/api/:path*', destination: `${backend}/api/:path*` },
          { source: '/sounds/:path*', destination: `${backend}/sounds/:path*` },
        ]
      },
    }
  }
  // `next build`: a static export into web/out, which VAF's own server serves with the page
  // gate, the per-page script nonce and the security headers (vaf/harness/ui_bundle.py).
  return {
    ...shared,
    output: 'export',
  }
}
