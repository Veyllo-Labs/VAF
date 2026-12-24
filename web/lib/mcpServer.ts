// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/** Why an MCP server is not connected, or '' when that is no failure: a server that is switched
 *  off or waits for a sign-in is not broken. The server's own text, as sent. */
export function mcpFailure(server: {
  enabled?: boolean; connected?: boolean; sign_in_required?: boolean; error?: string | null;
} | null | undefined): string {
  if (!server || !server.enabled || server.connected || server.sign_in_required) return '';
  return server.error || '';
}
