// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/**
 * Keyboard focus for modal dialogs: moved in when a dialog opens, held inside while it is
 * open, given back when it closes. `aria-modal="true"` promises exactly that to assistive
 * technology, so an overlay claims the attribute only together with a registration here.
 *
 * DOM only, no React, so a browser test can load this file alone; the React side is
 * web/hooks/useDialogFocus.ts.
 *
 * Who owns the keyboard. The registered, connected container that contains no other
 * registered container; among several such, the one registered last. DOM nesting decides,
 * not mount order: React runs a child's effect before its parent's, so a parent that mounts
 * with a nested dialog already open registers after it, and "last registered" alone would
 * hand the keyboard to the outer one. Settings and the editors and wizards it opens nest in
 * the DOM, so containment needs no explicit level (unlike web/hooks/useEscapeLayer.ts).
 *
 * Another dialog. An element whose closest `[role="dialog"]` or `[role="alertdialog"]` is
 * neither the owner, nor inside it, nor around it. Focus there is never pulled back and Tab
 * there is never wrapped: that keeps two holders from fighting over one press and leaves a
 * dialog that registers nothing usable.
 *
 * Focus moved in before the registration (a component's own focus effect ran first): the opener
 * is what held focus before that move, as the dialog holding the keyboard saw it. Named
 * boundary: with no dialog registered around it nothing saw the move, so there is no opener and
 * closing leaves focus where it is. So the dialogs here call the hook above any effect of
 * their own that focuses (pinned in tests/test_dialog_focus_web.py).
 *
 * Tab whose default another handler already prevented is not touched: the spreadsheet grid
 * and the code editor move their own selection or insert a tab with it.
 *
 * Opting out is not registering. With no dialog registered the document carries neither
 * listener, the same rule as the Escape registry.
 */

export type FocusTarget = HTMLElement | null | undefined | (() => HTMLElement | null | undefined);

export type DialogFocusOptions = {
    /** Where focus goes when the dialog opens and nothing inside it holds focus yet. Default:
     *  the container itself, which therefore carries `tabIndex={-1}`. */
    initialFocus?: FocusTarget;
    /** Where focus goes when the dialog closes, when the element focused before it opened has
     *  left the DOM (a toggle button rendered anew, for instance). */
    returnFocus?: FocusTarget;
};

type Entry = {
    el: HTMLElement;
    seq: number;
    /** The last element focused inside, where focus comes back to from outside. */
    last: HTMLElement | null;
    /** The elements focused inside lately, newest last (TRAIL_LENGTH at most). */
    trail: HTMLElement[];
    /** The element focused before the dialog opened. */
    opener: HTMLElement | null;
    options: DialogFocusOptions;
};

export const FOCUSABLE_SELECTOR = [
    'a[href]',
    'area[href]',
    'button',
    'input:not([type="hidden"])',
    'select',
    'textarea',
    'iframe',
    '[contenteditable]:not([contenteditable="false"])',
    '[tabindex]',
].join(', ');

const DIALOG_ROLE_SELECTOR = '[role="dialog"], [role="alertdialog"]';
// Enough to see past the few focus moves a dialog makes into itself before it registers.
const TRAIL_LENGTH = 8;

const entries: Entry[] = [];
let seq = 0;
let bound = false;

function resolve(target: FocusTarget): HTMLElement | null {
    const el = typeof target === 'function' ? target() : target;
    return el ?? null;
}

function focusQuietly(el: HTMLElement) {
    el.focus({ preventScroll: true });
}

/** Focus `el` and say whether it took focus: an element still in the page can refuse it (a
 *  button disabled after it was remembered, one hidden since). */
function focusTaken(el: HTMLElement | null | undefined): boolean {
    if (!el || !el.isConnected) return false;
    focusQuietly(el);
    return document.activeElement === el;
}

/** The elements Tab reaches inside a container, in document order: not disabled, not
 *  `tabindex="-1"`, rendered. */
export function focusableIn(container: HTMLElement): HTMLElement[] {
    return Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(el =>
        !el.matches(':disabled')
        && el.getAttribute('tabindex') !== '-1'
        && el.getClientRects().length > 0);
}

function owner(): Entry | null {
    let best: Entry | null = null;
    for (const entry of entries) {
        if (!entry.el.isConnected) continue;
        const holdsAnother = entries.some(other => other !== entry && other.el !== entry.el
            && other.el.isConnected && entry.el.contains(other.el));
        if (holdsAnother) continue;
        if (!best || entry.seq > best.seq) best = entry;
    }
    return best;
}

function inAnotherDialog(node: Element, own: HTMLElement): boolean {
    const dialog = node.closest(DIALOG_ROLE_SELECTOR);
    if (!dialog) return false;
    return !(dialog === own || own.contains(dialog) || dialog.contains(own));
}

function asElement(node: EventTarget | Element | null | undefined): Element | null {
    return node && typeof (node as Element).closest === 'function' ? node as Element : null;
}

function onKeyDown(e: KeyboardEvent) {
    if (e.key !== 'Tab' || e.ctrlKey || e.altKey || e.metaKey || e.defaultPrevented) return;
    const own = owner();
    if (!own) return;
    const active = asElement(document.activeElement);
    const inside = !!active && own.el.contains(active);
    if (!inside && active && active !== document.body && inAnotherDialog(active, own.el)) return;
    const items = focusableIn(own.el);
    if (!inside) {
        e.preventDefault();
        if (items.length === 0) focusQuietly(own.el);
        else focusQuietly(e.shiftKey ? items[items.length - 1] : items[0]);
        return;
    }
    if (items.length === 0) {
        e.preventDefault();
        focusQuietly(own.el);
        return;
    }
    const first = items[0];
    const last = items[items.length - 1];
    if (active === own.el) {
        // The container itself: Tab reaches its first element by itself, Shift+Tab would leave.
        if (e.shiftKey) {
            e.preventDefault();
            focusQuietly(last);
        }
        return;
    }
    const index = items.indexOf(active as HTMLElement);
    if (index >= 0) {
        if (e.shiftKey && index === 0) {
            e.preventDefault();
            focusQuietly(last);
        } else if (!e.shiftKey && index === items.length - 1) {
            e.preventDefault();
            focusQuietly(first);
        }
        return;
    }
    // Focus on something Tab does not reach (a `tabindex="-1"` element): the browser moves to
    // the next reachable one in document order, which leaves the dialog past either end.
    const follows = (el: HTMLElement) =>
        !!(active!.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING);
    if (!e.shiftKey && !items.some(follows)) {
        e.preventDefault();
        focusQuietly(first);
    } else if (e.shiftKey && items.every(follows)) {
        e.preventDefault();
        focusQuietly(last);
    }
}

function onFocusIn(e: FocusEvent) {
    const own = owner();
    if (!own) return;
    const target = asElement(e.target);
    if (!target) return;
    if (own.el.contains(target)) {
        own.last = target as HTMLElement;
        own.trail.push(own.last);
        if (own.trail.length > TRAIL_LENGTH) own.trail.shift();
        return;
    }
    if (inAnotherDialog(target, own.el)) return;
    if (!(own.last && own.el.contains(own.last) && focusTaken(own.last))) focusQuietly(own.el);
}

function bind() {
    if (bound || typeof document === 'undefined') return;
    document.addEventListener('keydown', onKeyDown);
    document.addEventListener('focusin', onFocusIn);
    bound = true;
}

function unbindIfIdle() {
    if (!bound || entries.length > 0 || typeof document === 'undefined') return;
    document.removeEventListener('keydown', onKeyDown);
    document.removeEventListener('focusin', onFocusIn);
    bound = false;
}

/** Hold focus in `container` until the returned function is called. */
export function registerDialog(container: HTMLElement, options: DialogFocusOptions = {}): () => void {
    const held = owner();
    const before = asElement(document.activeElement) as HTMLElement | null;
    let opener = before && before !== document.body ? before : null;
    if (opener && container.contains(opener)) {
        // Focus moved in before the dialog registered: its own focus effect or an `autoFocus`
        // field ran first (a component's effects run in order, a child's before its parent's).
        // What opened it is what held focus before that move, as far as the dialog holding
        // the keyboard saw it; that dialog's place to come back to is rewound with it, since
        // the element inside this one goes when this one closes.
        opener = null;
        // A dialog nested in this one registered first (this one mounted with it already open:
        // a child's effect runs before its parent's) took the opener from outside. It belongs
        // to this one, the outermost, so closing the inner one keeps focus in here and closing
        // this one gives it back.
        const nestedFirst = entries.find(other => other.el !== container && container.contains(other.el)
            && other.opener && !container.contains(other.opener));
        if (nestedFirst) {
            opener = nestedFirst.opener;
            nestedFirst.opener = null;
        } else if (held) {
            opener = [...held.trail].reverse().find(el => el.isConnected && !container.contains(el)) ?? null;
            held.last = opener;
        }
    }
    const entry: Entry = {
        el: container,
        seq: ++seq,
        last: null,
        trail: [],
        opener,
        options,
    };
    const inNested = (el: HTMLElement) => entries.some(other => other.el !== container
        && container.contains(other.el) && other.el.contains(el));
    if (before && before !== document.body && container.contains(before) && !inNested(before)) {
        // The field it focused before registering is its own place: no focusin reports it now,
        // and a dialog opened from here finds its opener in this trail. Focus inside a dialog
        // nested in this one and registered first (a parent's effect runs after its child's)
        // belongs to that dialog, not here.
        entry.last = before;
        entry.trail.push(before);
    }
    entries.push(entry);
    bind();
    const active = asElement(document.activeElement);
    // Move in only when this dialog owns the keyboard and nothing inside already holds focus
    // (an `autoFocus` field or the component's own focus effect wins).
    if (owner() === entry && !(active && container.contains(active))) {
        const initial = resolve(options.initialFocus);
        if (!(initial && container.contains(initial) && focusTaken(initial))) focusQuietly(container);
    }
    let done = false;
    return () => {
        if (done) return;
        done = true;
        const i = entries.indexOf(entry);
        if (i >= 0) entries.splice(i, 1);
        unbindIfIdle();
        const now = asElement(document.activeElement);
        const lost = !now || now === document.body || !now.isConnected || container.contains(now);
        // Focus the person put somewhere else outside stays where it is.
        if (!lost) return;
        // Focus has landed when it is somewhere in the page outside this dialog (a candidate
        // that refuses it, or one pulled into the dialog holding the keyboard, ends the same).
        const landed = () => {
            const at = asElement(document.activeElement);
            return !!at && at !== document.body && at.isConnected && !container.contains(at);
        };
        for (const candidate of [resolve(options.returnFocus), entry.opener]) {
            if (candidate && candidate.isConnected) {
                focusQuietly(candidate);
                if (landed()) return;
            }
        }
        // Nothing took it: hand it to the dialog that holds the keyboard now.
        const next = owner();
        if (next && !focusTaken(next.last)) focusQuietly(next.el);
    };
}
