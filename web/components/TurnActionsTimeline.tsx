'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

import { Fragment, ReactNode, useCallback, useLayoutEffect, useRef, useState } from 'react';
import { ChevronRight } from 'lucide-react';
import { useTranslations } from 'next-intl';
import { AgentAvatar, type AvatarMode } from '@/components/AgentAvatar';
import { useIsMobile } from '@/hooks/useIsMobile';
import { cn } from '@/lib/utils';

// One entry on the timeline: the turn's thinking (first) followed by each tool call. `state`
// drives the rail dot colour (pending → gray, done → green, error → red) and which item the
// avatar "walks" to (the last pending one). `node` is the fully-wired card rendered by the parent
// (a ThinkingDetails for `think`, a ToolMessage for `tool`); this component only owns layout +
// the rail + the avatar walk, never the card internals.
export interface TimelineAction {
    key: string;
    kind: 'think' | 'tool' | 'say';
    state: 'pending' | 'done' | 'error';
    node: ReactNode;
}

interface Props {
    actions: TimelineAction[];
    avatarMode: AvatarMode;
    avatarDim?: boolean;
    /** latest turn while still generating; only then does the avatar walk the rail */
    isLive: boolean;
    expanded: boolean;
    onToggle: () => void;
    /** the answer bubble, rendered below the timeline (single shared avatar gutter) */
    children?: ReactNode;
}

// rail dot geometry (ported from the approved mockup): the dot sits `top:13px` inside its item and
// is 11px tall, so its centre is 13 + 11/2 = 18.5px below the item's top.
const RAIL_DOT_CENTER = 13 + 11 / 2;

// A wide tool scene (the web_search magnifier and its dust, the browse globe, ...) leans LEFT out of
// the gutter so its props land where they were drawn, and the widest of them needs this much room.
// Whether that room exists is a QUESTION, not a constant: on a roomy window the chat column has
// plenty of empty margin to the left and the full scene belongs there, which is where it ran for two
// months. It is only against a narrow column that the lean has nowhere to go and drags the agent off
// its rail. So the timeline measures instead of deciding once, and the compact in-place fallback is
// what a genuinely cramped row gets.
//
// It is measured when the row changes size. The free space can change without that (from a column
// of 1201 px on, the sidebar moves the row and does not resize it), but it is more than 110 px
// there, measured from 768 to 2600 px. It crosses this number at one width only, 1072 px, where
// the rows stop taking the left edge (`.vaf-msg-row` in globals.css), and there the row still
// grows with the column.
const SCENE_ROOM_PX = 80;

export function TurnActionsTimeline({ actions, avatarMode, avatarDim, isLive, expanded, onToggle, children }: Props) {
    const isMobile = useIsMobile();
    const tMain = useTranslations('main');
    const [roomForScene, setRoomForScene] = useState(false);
    const rowRef = useRef<HTMLDivElement | null>(null);
    const avaRef = useRef<HTMLDivElement | null>(null);
    const railRef = useRef<HTMLSpanElement | null>(null);
    const itemRefs = useRef<(HTMLDivElement | null)[]>([]);

    // The avatar walks to the active action = the last not-yet-done item (the run is sequential),
    // only on the live turn while expanded. BETWEEN steps (a tool just finished, the next think/tool
    // not added yet) nothing is pending, so keep the avatar at the LAST point instead of snapping back
    // up. It only returns to the top when collapsed or on a finished/historical turn.
    let activeIdx = -1;
    if (isLive && expanded && actions.length) {
        for (let k = actions.length - 1; k >= 0; k--) {
            if (actions[k].state === 'pending') { activeIdx = k; break; }
        }
        if (activeIdx < 0) activeIdx = actions.length - 1;
    }

    // Position the avatar (centre on the active dot) + grow the rail to the last dot. Runs when
    // the steps change and on size changes (the thinking text streams, tool cards expand), so the
    // avatar stays glued to the active point and the line follows. Never on every render: it
    // reads and writes the layout, once per turn on screen.
    const reflow = useCallback(() => {
        const row = rowRef.current, ava = avaRef.current, rail = railRef.current;
        if (!row) return;
        // Measured against the chat COLUMN, not the viewport: the sidebar owns everything left of
        // it, and a scene that leans over the sidebar is worse than no scene. Setting the same
        // boolean is a no-op in React, so this is safe to run on every reflow.
        const col = row.closest('.vaf-chat-col') as HTMLElement | null;
        setRoomForScene(!!col
            && row.getBoundingClientRect().left - col.getBoundingClientRect().left >= SCENE_ROOM_PX);
        const items = itemRefs.current.filter(Boolean) as HTMLDivElement[];
        if (rail) {
            rail.style.height = expanded && items.length
                ? Math.max(0, items[items.length - 1].offsetTop) + 'px'
                : '0px';
        }
        if (ava) {
            if (expanded && activeIdx >= 0 && items[activeIdx]) {
                const dotCenter = items[activeIdx].getBoundingClientRect().top + RAIL_DOT_CENTER;
                const y = dotCenter - row.getBoundingClientRect().top - (ava.offsetHeight || 36) / 2;
                ava.style.transform = `translateY(${Math.max(0, Math.round(y))}px)`;
            } else {
                ava.style.transform = 'translateY(0)';
            }
        }
    }, [expanded, activeIdx]);

    useLayoutEffect(reflow, [reflow, actions.length]);

    useLayoutEffect(() => {
        const el = rowRef.current;
        if (!el || typeof ResizeObserver === 'undefined') return;
        const ro = new ResizeObserver(() => reflow());
        ro.observe(el);
        return () => ro.disconnect();
    }, [reflow]);

    // Black/white circle scheme: thinking = solid black; a tool is a hollow ring while running or on
    // error, and fills solid gray once it completes successfully. An intermediate spoken line ('say',
    // the agent talks between tool calls) is a hollow black ring: in the agent's own "black" voice
    // family like think, but distinct from think (solid) and from a running tool (gray ring).
    // Dark mode: gray-900 (#111827) and bg-white (flips to #202020) both vanish on the #181818
    // page, so the step dots get explicit dark: variants. Active/content steps go BRIGHT, done
    // stays a clear mid-gray, pending is a faint near-bg ring.
    const circleClass = (a: TimelineAction) =>
        a.kind === 'think' ? 'bg-gray-900 border-gray-900 dark:bg-[#e6e6e6] dark:border-[#e6e6e6]'
            : a.kind === 'say' ? 'bg-white border-gray-900 dark:bg-transparent dark:border-[#e6e6e6]'
                : a.state === 'done' ? 'bg-gray-400 border-gray-400 dark:bg-[#6b6b6b] dark:border-[#6b6b6b]'
                    : 'bg-transparent border-gray-400 dark:border-[#4a4a4a]';

    const label = tMain('turnActions', { count: actions.length });

    // The collapsed row is one dot per step and a long agentic turn has no natural
    // ceiling, so at ~90 steps it ran to ~1350px, overflowed the bubble and put the
    // whole chat into horizontal scroll. Cap it at the first ten and the last three,
    // with an elision between: the head shows how the turn started, the tail what it
    // is doing now, and the count in the label already carries the total, so nothing
    // the row was telling the reader is lost. The threshold is HEAD+TAIL+1 - a turn
    // of exactly thirteen renders whole rather than eliding a single dot.
    const HEAD = 10, TAIL = 3;
    const elided = actions.length > HEAD + TAIL + 1;
    const shownActions = elided
        ? [...actions.slice(0, HEAD), ...actions.slice(-TAIL)]
        : actions;
    const hiddenCount = actions.length - shownActions.length;

    return (
        <div className="flex flex-col">
        <div ref={rowRef} className="flex gap-4 max-md:gap-2">
            <div
                ref={avaRef}
                className="shrink-0 self-start transition-transform duration-300 ease-out will-change-transform"
            >
                {/* The wide scenes are allowed here whenever the column has room to the left for
                    their lean - measured above. That is the normal case on a desktop window, and
                    it is how web_search looked for the two months before the room was assumed
                    away rather than measured. A cramped column falls back to the compact
                    in-place motion instead of a clipped scene. */}
                <AgentAvatar mode={avatarMode} dim={avatarDim} noScene={!roomForScene} />
            </div>

            <div className="flex min-w-0 flex-1 flex-col">
                {/* toggle, ALWAYS present so an expanded turn can be collapsed again. Collapsed: the
                    circle-row (black = thinking, gray = done tool, ring = running/error). Expanded: a
                    compact header with a down chevron. */}
                <button
                    type="button"
                    onClick={onToggle}
                    className="group flex w-fit items-center gap-2 self-start rounded-lg px-2 py-1.5 text-xs text-gray-500 transition-colors hover:bg-gray-100"
                >
                    {!expanded && (
                        <span className="flex items-center gap-1.5">
                            {shownActions.map((a, i) => (
                                <Fragment key={a.key}>
                                    {elided && i === HEAD && (
                                        <span
                                            aria-label={tMain('turnActionsMore', { count: hiddenCount })}
                                            title={tMain('turnActionsMore', { count: hiddenCount })}
                                            className="px-0.5 text-[11px] leading-none text-gray-400 dark:text-[#6b6b6b]"
                                        >
                                            &hellip;
                                        </span>
                                    )}
                                    <span
                                        className={cn('inline-block h-[9px] w-[9px] rounded-full border-[1.8px]', circleClass(a))}
                                    />
                                </Fragment>
                            ))}
                        </span>
                    )}
                    <span>{label}</span>
                    <ChevronRight size={13} className={cn('text-gray-400 transition-transform', expanded ? 'rotate-90' : 'group-hover:translate-x-0.5')} />
                </button>

                {/* expanded: the actions with a left rail that grows down to the active dot. The
                    open/close uses ONE smooth animation, a grid-rows fold (1fr⇄0fr) animating the
                    real content height (no max-height guesswork, no second easing). */}
                <div
                    className="grid transition-[grid-template-rows] duration-300 ease-out"
                    style={{ gridTemplateRows: expanded ? '1fr' : '0fr' }}
                    aria-hidden={!expanded}
                >
                    <div className="overflow-hidden">
                        <div className="relative pl-[26px]">
                            <span
                                ref={railRef}
                                className="absolute left-[9px] top-[13px] w-[2px] bg-gray-200 transition-[height] duration-300 ease-out"
                                style={{ height: 0 }}
                            />
                            <div className="flex flex-col gap-[9px]">
                                {actions.map((a, idx) => (
                                    <div
                                        key={a.key}
                                        ref={(el) => { itemRefs.current[idx] = el; }}
                                        className="relative"
                                    >
                                        <span
                                            className={cn(
                                                'absolute left-[-21px] top-[13px] z-[1] h-[11px] w-[11px] rounded-full border-2 transition-colors duration-300',
                                                circleClass(a),
                                            )}
                                            style={{ boxShadow: '0 0 0 3px hsl(var(--background))' }}
                                        />
                                        {a.node}
                                    </div>
                                ))}
                            </div>
                        </div>
                    </div>
                </div>

                {/* desktop: the answer stays in the indented content column, unchanged */}
                {!isMobile && children}
            </div>
        </div>
        {/* mobile: the answer drops below the avatar row at full width, no left gutter and no
            negative-margin hack (the −ml hack clipped the avatar's top). */}
        {isMobile && children}
        </div>
    );
}
