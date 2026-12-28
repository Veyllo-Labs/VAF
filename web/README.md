# VAF Web Interface

This directory contains the source code for the VAF Web UI, a modern dashboard built with Next.js and Tailwind CSS.

## Technology Stack

- **Frontend Framework**: Next.js (App Router, React)
- **Styling**: Tailwind CSS
- **Communication**: Native WebSocket API
- **Icons**: Lucide React

## Structure

- **app/**: Next.js App Router pages and layouts.
- **components/**: Reusable React components.
- **components/ui/**: Low-level UI primitives (buttons, inputs, etc.).
- **hooks/**: Reusable React hooks (e.g. `useIsMobile`).
- **lib/**: Utility functions and helper modules.
- **messages/**: `next-intl` translation catalogs (`en.json`, `de.json`).
- **scripts/**: Build and locale-generation helpers (e.g. `generate-locales.js`).
- **public/**: Static assets (logo, PDF worker, the microphone worklet). The notification sounds come from the backend (`/sounds/`).
- **certificates/**: Local TLS certificates for HTTPS development.

## Getting Started

`npm run build` writes a static export into `web/out`. VAF's own server serves that folder on its own address (`http://127.0.0.1:8001`, or `:8005` for the desktop window while HTTPS is on), with the sign-in gate, a script nonce per page and the security headers (`vaf/harness/ui_bundle.py`). There is no Node.js server at runtime: VAF builds `web/out` itself at its first start when the folder is missing.

To work on the Web UI with live reload, start VAF's backend with your dev server's origin admitted, then the dev server. Only a new process reads the variable, so stop a running VAF first:

```bash
vaf stop
VAF_WEB_UI_DEV_ORIGIN=http://localhost:3000 vaf start --no-watch   # or the tray
cd web
npm ci
npm run dev
```

`next dev` relays `/api` and `/sounds` to `VAF_DEV_BACKEND` (default `http://127.0.0.1:8001`); the WebSocket goes to the backend's port directly. It listens on this machine only, on purpose: what it relays counts as this machine's own and needs no sign-in, so never start it with `-H 0.0.0.0`. See [WEB_UI.md](../docs/web-ui/WEB_UI.md#development).

## Serving your own web interface

`vaf server ui set <folder>` makes VAF serve a folder you built yourself (with an `index.html`) on its own address instead of `web/out`; `vaf server ui reset` goes back. See [WEB_UI.md](../docs/web-ui/WEB_UI.md#serving-your-own-web-interface).

## Dependencies

- Node.js 20.9+
- npm or yarn
- See `package.json` for the full list of dependencies.
