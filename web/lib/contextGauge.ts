// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

// What a `stats` frame changes on the chat's context gauge: docs/web-ui/WEBUI_WEBSOCKET_FLOW.md,
// `stats`.

type StatsFrame = { sessionId?: unknown; roomId?: unknown; stats?: any };

// The gauge after `frame`, or `prev` when the frame carries no figures. A frame that names no
// chat with `used` 0 (after a settings save, on connect) tells the size of the window alone: how
// full the open chat is stays, as a share of the new window.
export function gaugeAfterStats(prev: any, frame: StatsFrame): any {
    const s = frame.stats;
    if (!s || typeof s.used !== 'number' || typeof s.total !== 'number') return prev;
    const windowOnly = !frame.sessionId && !frame.roomId && s.used === 0 && prev?.tokens > 0;
    const tokens = windowOnly ? prev.tokens : s.used;
    const share = s.total ? Math.round((tokens / s.total) * 1000) / 10 : 0;
    return {
        ...(prev || {}),
        tokens,
        max_tokens: s.total,
        percent: windowOnly ? Math.min(100, share) : s.percent ?? share,
        message_count: prev?.message_count ?? 0,
        ...(s.input_tokens != null && { input_tokens: s.input_tokens }),
        ...(s.output_tokens != null && { output_tokens: s.output_tokens }),
    };
}
