'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

import { isValidElement, memo, type ComponentProps } from 'react';
import { Markdown } from '@/components/Markdown';

type Components = NonNullable<ComponentProps<typeof Markdown>['components']>;

// Built once per colour scheme, never in the render: the wrapper keeps its own link component
// for as long as this object stays the same one, and a new object made every link of every
// message a new component, taken down and set up again on each render of the page.
const chatComponents = (dark: boolean): Components => {
    const linkClass = dark
        ? 'text-indigo-200 underline break-all hover:text-white'
        : 'text-gray-700 underline break-all hover:text-gray-900';
    return {
        a: ({ href, children: linkChildren }) => (
            <a href={href} target="_blank" rel="noopener noreferrer" className={linkClass}>
                {linkChildren}
            </a>
        ),
        p: ({ children: pChildren }) => <p className="mb-2 last:mb-0">{pChildren}</p>,
        strong: ({ children: sChildren }) => <strong className="font-semibold">{sChildren}</strong>,
        ul: ({ children: ulChildren }) => <ul className="list-disc list-inside mb-2 space-y-0.5">{ulChildren}</ul>,
        ol: ({ children: olChildren }) => <ol className="list-decimal list-inside mb-2 space-y-0.5">{olChildren}</ol>,
        li: ({ children: liChildren }) => <li className="ml-0">{liChildren}</li>,
        h1: ({ children: c }) => <h1 className="text-lg font-bold mt-3 mb-1 first:mt-0">{c}</h1>,
        h2: ({ children: c }) => <h2 className="text-base font-bold mt-3 mb-1 first:mt-0">{c}</h2>,
        h3: ({ children: c }) => <h3 className="text-sm font-bold mt-2 mb-1 first:mt-0">{c}</h3>,
        h4: ({ children: c }) => <h4 className="text-sm font-semibold mt-2 mb-0.5 first:mt-0">{c}</h4>,
        h5: ({ children: c }) => <h5 className="text-sm font-semibold mt-1 mb-0.5 first:mt-0">{c}</h5>,
        h6: ({ children: c }) => <h6 className="text-sm font-medium mt-1 first:mt-0">{c}</h6>,
        // A fence that names a language is code: its lines stay whole and the box scrolls. One that
        // names none is mostly text to copy (a drafted message), often one long line: it wraps.
        pre: ({ children: block }) => {
            const named = isValidElement<{ className?: string }>(block) && !!block.props.className?.includes('language-');
            const box = dark ? 'bg-gray-700 text-gray-200' : 'bg-gray-100 text-gray-800';
            const lines = named ? 'overflow-x-auto' : 'whitespace-pre-wrap break-words';
            return <pre className={`${box} ${lines} rounded p-2 text-xs my-2 [&>code]:bg-transparent [&>code]:p-0`}>{block}</pre>;
        },
        code: ({ children: codeChildren }) => {
            const codeClass = dark ? 'bg-gray-700 text-gray-200 px-1 rounded text-xs' : 'bg-gray-100 text-gray-800 px-1 rounded text-xs';
            return <code className={codeClass}>{codeChildren}</code>;
        },
        // Wider than the bubble: the table scrolls, not the page.
        table: ({ children: rows }) => <div className="overflow-x-auto"><table>{rows}</table></div>,
    };
};
const LIGHT = chatComponents(false);
const DARK = chatComponents(true);

/** Renders markdown in chat bubbles (headings, lists, bold, links, code). A link to a sandbox, host or Windows path goes to the file lane through the wrapper (web/components/Markdown.tsx); images follow the rule of web/lib/markdownImages.ts (only this server's file lane loads). User messages (dark): single line breaks are preserved as sent.
 *  A memo: parsing is the dearest part of drawing a chat, and a message that did not change is not parsed again. */
export const ChatMarkdown = memo(function ChatMarkdown({ children, dark = false }: { children: string; dark?: boolean }) {
    return <Markdown components={dark ? DARK : LIGHT}>{dark ? children.replace(/\n/g, "  \n") : children}</Markdown>;
});
