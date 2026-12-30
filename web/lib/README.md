# Utilities and Helpers

This directory contains utility functions, shared logic, and helper modules used across the Web UI.

## Key Files

- **utils.ts**: General-purpose helpers - `cn` (Tailwind class merging with `clsx` and `tailwind-merge`) plus `getApiBase` / `getWsBase` for resolving the API and WebSocket base URLs.
- **changelog.ts**: The product changelog data shown in the announcement modal; entries are versioned and ordered newest-first.
- **composerStore.ts**: Zustand store for the text in the chat's message box and the grey suggestion behind it. Only the box subscribes, so a letter does not draw the page; handlers use `composerText()` and `setComposerText()`.
- **cursorStore.ts**: Zustand store for the custom-cursor preference (VAF's dot cursor vs. the system mouse), persisted in `localStorage`.
- **docxNative.ts**: Type definitions for the native DOCX document model (paragraphs, runs, tables, images, warnings) used by the document editor.
- **editHistory.ts**: A bounded undo/redo history over immutable snapshots (record, undo, redo, coalescing of typing bursts) plus the shared Ctrl+Z / Ctrl+Y shortcut convention; the native DOCX editor's history is built on it.
- **languages.ts**: Single source of truth for supported UI locales, plus helpers to validate and resolve a locale from the browser language.
- **licenses_data.ts**: Static list of third-party dependencies and their licenses, shown in the about/licenses view.
- **localeStore.ts**: Zustand store for the active UI locale, read from `localStorage` (or browser language) and persisted on change.
- **authTab.ts**: `reserveAuthTab()` for a sign-in whose address the backend produces first: called in the click, before the first await, it takes the tab while the browser still allows one and sends it to the address later (or closes it); `open()` answers whether a tab got it, so the caller can offer a link instead. Used by the mail, calendar, cloud and MCP sign-ins.
- **oauth_defaults.ts**: Built-in OAuth client IDs and a helper to hide the default value in the UI when the user hasn't set their own.
- **sessionCache.ts**: bounds of the in-memory per-chat message cache, and the removal of the `localStorage` copy older versions wrote (chat messages are never written to browser storage).
- **veyllo.ts**: `veylloDashboardUrl(locale)`, the veyllo.app dashboard in the UI's language, where a Veyllo API key is created; the first-run wizard and Settings link to it.
- **version.ts**: Helpers to parse and format the app version (`formatVersion` for the version badge, `fullVersion` for texts, `compareVersions` for changelog gating).

## Usage

Import utilities and stores from this directory to avoid code duplication and keep logic consistent - for example resolving the API base with `getApiBase()` from `utils.ts`, or reading the active locale via `useLocaleStore()` from `localeStore.ts`.

## Conventions

- Keep functions pure and well-tested where possible.
- Use descriptive names for helpers.
- Group related utilities into separate files as the library grows.
