// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
/**
 * The github-markdown-css sheet an attached Markdown document is drawn with, as a path of this
 * web build: the light file, which the Document Viewer forces so a page stays white whatever the
 * system's colour scheme. The bundler emits the file unchanged under `/_next/static/media/`, so
 * a document opens without a connection to the internet. During a server prerender the URL is a
 * `file://` one and its path lies in the build directory, which the shape check in
 * `markdownImages.ts` refuses.
 *
 * Its own module because `import.meta` does not exist in a CommonJS transpile, which is how the
 * tests run `markdownImages.ts`.
 */
export const MARKDOWN_SHEET_LIGHT = new URL('github-markdown-css/github-markdown-light.css', import.meta.url).pathname;
