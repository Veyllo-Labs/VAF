// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/**
 * Which account a chat socket belongs to, decided from the socket itself.
 *
 * The server's first frame on every connect is `auth_state` with `accountId`, the account its
 * ownership checks use (vaf/harness/web_server.py). A page remembers the account of its FIRST
 * connect. A later connect (a reconnect after a restart or a network drop) with the same
 * account goes on as before. With another account, or without an account after one that had
 * one, the page reloads before it applies any other frame: everything it shows and keeps
 * belongs to the first account, and a reload is the one way to drop all of it at once instead
 * of clearing state by hand, piece by piece. Both answers come from the same source (the
 * socket), so a reload cannot loop: after it, the new account is the first one.
 *
 * One more case: the page load's first socket closed before its `auth_state` arrived, so
 * there is no account to compare a later socket with, and the account may have changed in
 * between. Such a later socket reloads the page once; a flag in sessionStorage (it survives
 * the reload) keeps that from repeating, and every adopted account clears it. Once a page
 * has an account to compare with, the flag holds back no reload for a change of account. It
 * leaves one window: in the page load right after such a reload, if the first socket again
 * closes before its greeting, a later socket's account is taken without a comparison. When
 * the flag cannot be written (storage blocked), there is no reload for a missing baseline at
 * all (a reload without the flag could repeat forever); a reload for a KNOWN other account
 * never depends on it.
 *
 * The same first frame names the /ws protocol's version (`protocolVersion`,
 * vaf/harness/ws_protocol.py), and the page compares it with the version it was built for
 * (`WS_PROTOCOL_VERSION`, web/lib/wsProtocol.ts) before the account. A server NEWER than the
 * page is the one case a reload fixes (it fetches the bundle that matches the server), so the
 * page reloads once per server version, marked in sessionStorage like the reload above and
 * never without the mark. Every other difference (an older server, a server that names no
 * version, or a reload for that version already done) is reported in the console and the page
 * goes on: a reload cannot help there, and a loop would be worse than a stale tab.
 */

export type ConnectVerdict = 'adopt' | 'same' | 'reload';

export type ConnectContext = {
    /** This is the first socket this page load opened. */
    firstSocket: boolean;
    /** This tab already reloaded once because a socket came without a baseline. */
    reloadedForMissingBaseline: boolean;
};

/** The sessionStorage key of that one reload. */
export const MISSING_BASELINE_RELOAD_KEY = 'vaf_socket_baseline_reload';

/** The sessionStorage key of the one reload for a newer server; its value is that version. */
export const PROTOCOL_RELOAD_KEY = 'vaf_ws_protocol_reload';

type MarkStorage = { setItem: (k: string, v: string) => void } | null | undefined;

/** One reload mark written; false when storage refuses it (then the page must not reload). */
function writeMark(storage: MarkStorage, key: string, value: string): boolean {
    try {
        if (!storage) return false;
        storage.setItem(key, value);
        return true;
    } catch {
        return false;
    }
}

/** Write the one-reload flag; false when storage refuses it (then the page must not reload). */
export function markMissingBaselineReload(storage: MarkStorage): boolean {
    return writeMark(storage, MISSING_BASELINE_RELOAD_KEY, '1');
}

/** Mark the one reload for server version `server`; false when storage refuses it. */
export function markProtocolReload(storage: MarkStorage, server: number): boolean {
    return writeMark(storage, PROTOCOL_RELOAD_KEY, String(server));
}

export type ProtocolVerdict = 'same' | 'reload' | 'differs';

/**
 * The server's protocol version against the page's. `reloadedFor`: the mark's value, the
 * server version this tab already reloaded for (null when none).
 * - `same`: equal.
 * - `reload`: the server's is an integer greater than the page's and this tab has not reloaded
 *   for it yet (a tab with older code than its server: a reload fetches the matching bundle).
 * - `differs`: anything else (an older server, no or a malformed version, or the one reload
 *   for that version already done): a reload cannot help.
 */
export function protocolVerdict(server: unknown, client: number, reloadedFor: string | null): ProtocolVerdict {
    if (server === client) return 'same';
    if (typeof server === 'number' && Number.isInteger(server) && server > client
        && reloadedFor !== String(server)) {
        return 'reload';
    }
    return 'differs';
}

/** `first`: the account of this page load's first `auth_state`, `undefined` before one came. */
export function connectAccount(first: string | null | undefined, incoming: unknown,
                               ctx: ConnectContext = { firstSocket: true, reloadedForMissingBaseline: false }): ConnectVerdict {
    const id = typeof incoming === 'string' && incoming ? incoming : null;
    if (first === undefined) {
        return (ctx.firstSocket || ctx.reloadedForMissingBaseline) ? 'adopt' : 'reload';
    }
    return id === first ? 'same' : 'reload';
}

let protocolWarned = false;

/**
 * Report a protocol difference the page goes on with, once per page load and only in the
 * console: nothing visible changes. Returns whether it reported.
 */
export function warnProtocolOnce(server: unknown, client: number,
                                 log: (message: string) => void = (m) => console.warn(m)): boolean {
    if (protocolWarned) return false;
    protocolWarned = true;
    log(`VAF: the server speaks WebSocket protocol ${String(server)}, this page was built for ${client}. `
        + 'Reload the page after an update if something does not work.');
    return true;
}
