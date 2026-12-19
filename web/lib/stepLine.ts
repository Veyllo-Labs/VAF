// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

// The chat's live step line: which narration lines (`new_log`) it shows, and the speaker label
// and text of a line it shows. The speakers are the registry's (vaf/harness/ws_protocol.py,
// generated into ./wsProtocol), never a list typed here: docs/web-ui/WEBUI_WEBSOCKET_FLOW.md,
// "The web UI's side".

// Relative, not '@/lib/wsProtocol': tests/test_step_line_web.py runs this module in node.
import { STEP_LIST_SOURCE_WORDS } from './wsProtocol';

// True when a `new_log` source names a step-list speaker: it CONTAINS one of the registered
// words, so `Step 2/3`, `Router Debug`, `Document Agent` and `Sub-Agent` count as well.
export function isStepListSource(source: string): boolean {
    return STEP_LIST_SOURCE_WORDS.some((word) => source.includes(word));
}

// The longest head taken as a speaker. Every speaker VAF names fits the terminal's
// 14-character column (tests/test_narration_port.py); a longer head is a sentence of another
// system row, such as a file name with `Info` in it before a colon, and the label is never
// shrunk, so on a phone a long one would push the text out of the line.
export const MAX_SPEAKER_LENGTH = 24;

// A stored step line (`<source>: <text>`) as its speaker and its text. The head before the
// first `:` or `|` is the speaker when it is a step-list source of at most MAX_SPEAKER_LENGTH
// characters; otherwise the whole line is System's, as it always showed. A linear scan, never
// a backtracking pattern: a line can be a tool's output of any length.
export function stepLineParts(content: string): { source: string; text: string } {
    const colon = content.indexOf(':');
    const bar = content.indexOf('|');
    const cut = colon === -1 ? bar : bar === -1 ? colon : Math.min(colon, bar);
    if (cut !== -1) {
        const head = content.slice(0, cut).trim();
        if (head && head.length <= MAX_SPEAKER_LENGTH && isStepListSource(head)) {
            return { source: head, text: content.slice(cut + 1).trimStart() };
        }
    }
    return { source: 'System', text: content };
}
