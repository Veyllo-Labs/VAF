// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
import { type ClassValue, clsx } from "clsx"
import { twMerge } from "tailwind-merge"

/**
 * Strip <think>...</think> blocks (and a trailing unclosed <think>) from an
 * assistant message. For views that show a transcript as the conversation the
 * user actually received: think content is never delivered to the channel.
 */
export function stripThinkBlocks(text: string): string {
  return text
    .replace(/<think>[\s\S]*?<\/think>/gi, "")
    .replace(/<think>[\s\S]*$/i, "")
    .trim();
}

/**
 * API base URL for fetch calls.
 * Returns empty string: the backend that serves the pages answers /api on the same origin
 * (the HTTPS proxy relays both alike), so there is no CORS and no second certificate.
 */
export function getApiBase(): string {
  return "";
}

/**
 * WebSocket base URL: the page's own host and port, which is the backend's.
 * The one exception is the development lane: `next dev` on port 3000 serves the pages, the
 * backend listens on 8001 (docs/web-ui/WEB_UI.md, Development).
 */
export function getWsBase(): string {
  if (typeof window !== "undefined") {
    const protocol = window.location.protocol === "https:" ? "wss" : "ws";
    const port = window.location.port === "3000" ? "8001" : (window.location.port || "8001");
    return `${protocol}://${window.location.hostname}:${port}`;
  }
  return "ws://localhost:8001";
}

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}
