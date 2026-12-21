'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

import React, { useState, useRef, useEffect } from 'react';
import { useTranslations } from 'next-intl';
import dynamic from 'next/dynamic';
import mammoth from 'mammoth';
import { X, FileText, Plus, Trash2, ChevronRight, ChevronLeft, List, Loader2, GraduationCap, Check } from 'lucide-react';
import { cn } from '@/lib/utils';
import { markdownFramePolicy, markdownSheetLink, renderMarkdownDocument } from '@/lib/markdownImages';
import { isSpreadsheetFile, sheetCardHeightPx, spreadsheetPath } from '@/lib/workbookGrid';
import SpreadsheetViewer from '@/components/SpreadsheetViewer';

const PdfWithHighlights = dynamic(() => import('@/components/PdfWithHighlights'), { ssr: false });

/** Check if document is DOCX with raw data for client-side conversion. */
function isDocxWithData(doc: DocumentViewerDocument): boolean {
    if (!doc.data) return false;
    const name = (doc.name || '').toLowerCase();
    return name.endsWith('.docx');
}

const AUTO_COLLAPSE_MS = 3000;
// What surrounds a workbook card inside the measured content area, so the card is exactly one
// panel high: the area's vertical padding (dock py-4, overlay py-6), the name line with its
// margin (24 px) and the card's bottom padding (p-2, 8 px).
const SHEET_CARD_CHROME_DOCK_PX = 32 + 24 + 8;
const SHEET_CARD_CHROME_OVERLAY_PX = 48 + 24 + 8;

/** How long an attached workbook waits for the server's answer that carries its path
 *  before the card shows what it has (the socket can be down, or the chat refused). */
export const WORKBOOK_PENDING_MS = 15000;

/** An attached workbook between the upload and the server's answer that carries its saved
 *  path: the grid follows, so the card says so instead of flashing the extracted text. An
 *  answer that does not come in `WORKBOOK_PENDING_MS` ends the wait: the text is shown. */
function WorkbookPending({ fallback }: { fallback: React.ReactNode }) {
    const t = useTranslations('spreadsheet');
    const [expired, setExpired] = useState(false);
    useEffect(() => {
        const timer = setTimeout(() => setExpired(true), WORKBOOK_PENDING_MS);
        return () => clearTimeout(timer);
    }, []);
    // The document's own text view, with its identity: selecting in it attaches to the chat.
    if (expired) return <>{fallback}</>;
    return (
        <div className="flex flex-1 min-h-[200px] items-center justify-center gap-2 text-gray-500">
            <Loader2 size={18} className="animate-spin" />
            <span className="text-sm">{t('loading')}</span>
        </div>
    );
}

/** Still waiting for the server's answer: a workbook with its bytes but no `path` yet. */
function isWorkbookPending(doc: DocumentViewerDocument): boolean {
    return doc.path === undefined && !!doc.data && isSpreadsheetFile(doc.name || '');
}

export type DocumentViewerDocument = {
    id: string;
    name: string;
    mimeType?: string;
    content?: string;
    /** Base64 or data-URL for raw file; used to display original PDF. */
    data?: string;
    /** Pre-rendered HTML for Office docs (docx/xlsx/pptx) from backend. */
    htmlContent?: string;
    /** The file the server persisted for this attachment; a workbook with one is drawn by
     *  the spreadsheet viewer from it. Without a saved file it holds the server's "no local
     *  path" sentence, which is not a path. */
    path?: string;
};

/** One inserted selection: text plus range in a specific document, for persistent highlight. */
export type InsertedSelectionRange = {
    text: string;
    start: number;
    end: number;
    documentId: string;
    /** PDF page number (1-based) where selection was made; used for per-page highlight matching. */
    pageNumber?: number;
    /** Exact PDF text item indices for precise highlighting; avoids text-search issues. */
    itemIndices?: number[];
};

export type DocumentViewerProps = {
    isOpen: boolean;
    onClose: () => void;
    canClose?: boolean;
    title?: string;
    mode?: 'overlay' | 'dock';
    documents: DocumentViewerDocument[];
    onAddFiles: (files: File[]) => void;
    onRemoveDocument: (id: string) => void;
    /** Called when user selects text; range is used to keep highlight visible in the document. */
    onInsertSelection?: (text: string, range: { start: number; end: number; documentId: string; pageNumber?: number; itemIndices?: number[] }) => void;
    /** Number of selections already inserted; used for next selection color when selecting. */
    insertedSelectionsCount?: number;
    /** All inserted selections; used to render persistent highlights in the current document. */
    insertedSelections?: InsertedSelectionRange[];
    /** Attachment RAG indexing status, shown in the header (undefined = idle). */
    indexStatus?: 'indexing' | 'ready' | 'error';
    /** Start the batched learn job for one document (by NAME - the server resolves
     *  the persisted file itself; a client-supplied path is never trusted). The
     *  button appears once indexing is ready; the click is the confirmation. */
    onLearnDocument?: (name: string) => void;
    /** Per-document learn state (keyed by name), driven by learn_state frames. */
    learnStates?: Record<string, 'learning' | 'learned' | 'error' | undefined>;
    /** DURABLE "indexing finished this session": the transient indexStatus
     *  auto-clears after seconds (header back to neutral), which re-locked the
     *  button right after it unlocked. */
    learnReady?: boolean;
    /** The preview's place in line while an Office document waits for its conversion
     *  ("Waiting for the preview: place 2, about 1 s"), already translated. Shown in
     *  the header status instead of the index label while set. */
    previewNotice?: string;
    /** The page's binary download lane, for an attached workbook's Download button. */
    onDownload?: (path: string, name: string) => void;
    /** Opens an attached workbook in the grid editor (its Edit button). Its first save makes
     *  the chat's copy; the attachment stays as it was. */
    onEditSpreadsheet?: (path: string, name: string) => void;
};

const FILE_ACCEPT = '.pdf,.docx,.xlsx,.xlsm,.pptx,.txt,.md,.json,.csv,.html,.htm';

/** Extract raw HTML from content (librarian wraps in ``` or content may be raw HTML). */
function extractHtmlContent(content: string): string | null {
    if (!content || typeof content !== 'string') return null;
    const s = content.trim();
    if (/<!doctype\s+html/i.test(s) || /<html[\s>]/i.test(s)) {
        const start = s.search(/<!doctype\s+html|<html[\s>]/i);
        if (start >= 0) {
            const endMatch = s.slice(start).match(/<\/html\s*>/i);
            return endMatch
                ? s.slice(start, start + endMatch.index! + endMatch[0].length)
                : s.slice(start);
        }
    }
    const codeBlock = s.match(/```\n?([\s\S]*?)\n?```/);
    if (codeBlock) {
        const inner = codeBlock[1].trim();
        if (/<!doctype\s+html|<html[\s>]/i.test(inner)) return inner;
    }
    return null;
}

/** Check if document is HTML (by name or content). */
function isHtmlDocument(doc: DocumentViewerDocument): boolean {
    const name = (doc.name || '').toLowerCase();
    if (name.endsWith('.html') || name.endsWith('.htm')) return true;
    // A Markdown file is Markdown even when it holds a whole HTML document: it is rendered as
    // Markdown in a frame with the Markdown policy, never as an HTML document without it.
    if (isMarkdownDocument(doc)) return false;
    return !!extractHtmlContent(doc.content ?? '');
}

/** Check if document is a PDF with raw data for original display. */
function isPdfWithData(doc: DocumentViewerDocument): boolean {
    if (!doc.data) return false;
    const name = (doc.name || '').toLowerCase();
    const mime = (doc.mimeType || '').toLowerCase();
    return name.endsWith('.pdf') || mime === 'application/pdf';
}

/** Check if document has pre-rendered HTML (docx/xlsx/pptx from backend). */
function isOfficeWithHtml(doc: DocumentViewerDocument): boolean {
    if (!doc.htmlContent) return false;
    const name = (doc.name || '').toLowerCase();
    return name.endsWith('.docx') || name.endsWith('.xlsx') || name.endsWith('.pptx');
}

/**
 * The policy a Markdown frame carries first in its head: images only from this server's file
 * lane (web/lib/markdownImages.ts). It also covers raw HTML in the file, which the Markdown
 * rewrite does not see.
 */
function markdownFrameHead(): string {
    return markdownFramePolicy(typeof window === 'undefined' ? '' : window.location.origin);
}

/**
 * The github-markdown-css sheet of a Markdown frame, served by this server from the web build;
 * the frame's policy allows exactly these two files.
 */
function markdownFrameSheet(sheet: 'light' | 'auto'): string {
    return markdownSheetLink(typeof window === 'undefined' ? '' : window.location.origin, sheet);
}

/** Check if document is Markdown. */
function isMarkdownDocument(doc: DocumentViewerDocument): boolean {
    const name = (doc.name || '').toLowerCase();
    return name.endsWith('.md') || name.endsWith('.markdown');
}

/** Build data URL for PDF from base64 or existing data URL. */
function pdfDataUrl(doc: DocumentViewerDocument): string {
    const d = doc.data || '';
    if (d.startsWith('data:')) return d;
    return `data:application/pdf;base64,${d}`;
}

/** Selection (and chip) color cycle: dark, orange, pink, blue, emerald. Export for use in chip styling. */
export const INSERTION_COLOR_CLASSES = [
    'selection:bg-gray-800 selection:text-white',
    'selection:bg-orange-500 selection:text-white',
    'selection:bg-pink-500 selection:text-white',
    'selection:bg-blue-500 selection:text-white',
    'selection:bg-emerald-600 selection:text-white',
] as const;
export const CHIP_BG_CLASSES = [
    'bg-gray-800 text-white',
    'bg-orange-500 text-white',
    'bg-pink-500 text-white',
    'bg-blue-500 text-white',
    'bg-emerald-600 text-white',
] as const;

/** Hex colors for inline highlight spans in iframe (matches CHIP_BG_CLASSES). */
const INSERTION_HIGHLIGHT_COLORS: { bg: string; text: string }[] = [
    { bg: '#1f2937', text: '#ffffff' },
    { bg: '#f97316', text: '#ffffff' },
    { bg: '#ec4899', text: '#ffffff' },
    { bg: '#3b82f6', text: '#ffffff' },
    { bg: '#059669', text: '#ffffff' },
];

function getTextNodesInOrder(root: Node): { node: Text; start: number; end: number }[] {
    const result: { node: Text; start: number; end: number }[] = [];
    let offset = 0;
    const walk = (node: Node) => {
        if (node.nodeType === Node.TEXT_NODE) {
            const len = (node.textContent || '').length;
            if (len > 0) {
                result.push({ node: node as Text, start: offset, end: offset + len });
                offset += len;
            }
        } else {
            for (let i = 0; i < node.childNodes.length; i++) walk(node.childNodes[i]);
        }
    };
    walk(root);
    return result;
}

function injectHighlightsInBody(
    body: HTMLElement,
    segments: { start: number; end: number; colorIndex: number }[],
    doc: Document
): void {
    const existing = body.querySelectorAll('span[data-highlight]');
    existing.forEach((span) => {
        const parent = span.parentNode;
        if (!parent) return;
        while (span.firstChild) parent.insertBefore(span.firstChild, span);
        parent.removeChild(span);
    });
    if (segments.length === 0) return;
    const textNodes = getTextNodesInOrder(body);
    const totalLen = textNodes.length ? textNodes[textNodes.length - 1].end : 0;
    if (totalLen === 0) return;
    for (const seg of segments) {
        const segStart = Math.max(0, seg.start);
        const segEnd = Math.min(totalLen, seg.end);
        if (segEnd <= segStart) continue;
        const overlapping: { node: Text; localStart: number; localEnd: number }[] = [];
        for (const { node, start, end } of textNodes) {
            const overlapStart = Math.max(segStart, start);
            const overlapEnd = Math.min(segEnd, end);
            if (overlapEnd <= overlapStart) continue;
            overlapping.push({
                node,
                localStart: overlapStart - start,
                localEnd: overlapEnd - start,
            });
        }
        for (const { node, localStart, localEnd } of overlapping.reverse()) {
            const range = doc.createRange();
            try {
                range.setStart(node, localStart);
                range.setEnd(node, localEnd);
            } catch {
                continue;
            }
            let fragment: DocumentFragment | null = null;
            try {
                fragment = range.extractContents();
                if (!fragment || fragment.childNodes.length === 0) {
                    if (fragment) range.insertNode(fragment);
                    continue;
                }
                const span = doc.createElement('span');
                span.setAttribute('data-highlight', String(seg.colorIndex));
                const colors = INSERTION_HIGHLIGHT_COLORS[seg.colorIndex % INSERTION_HIGHLIGHT_COLORS.length];
                span.style.setProperty('background-color', colors.bg, 'important');
                span.style.setProperty('color', colors.text, 'important');
                span.style.setProperty('padding', '0 2px', 'important');
                span.appendChild(fragment);
                range.insertNode(span);
            } catch {
                if (fragment) try { range.insertNode(fragment); } catch { /* restore */ }
            }
        }
    }
}

function buildHighlightSegments(
    contentLength: number,
    ranges: { start: number; end: number; colorIndex: number }[]
): { start: number; end: number; colorIndex: number }[] {
    type Event = { pos: number; type: 'start' | 'end'; colorIndex: number };
    const events: Event[] = [];
    for (const r of ranges) {
        const start = Math.max(0, Math.min(r.start, contentLength));
        const end = Math.max(0, Math.min(r.end, contentLength));
        if (start >= end) continue;
        events.push({ pos: start, type: 'start', colorIndex: r.colorIndex });
        events.push({ pos: end, type: 'end', colorIndex: r.colorIndex });
    }
    events.sort((a, b) => (a.pos !== b.pos ? a.pos - b.pos : (a.type === 'end' ? 0 : 1) - (b.type === 'end' ? 0 : 1)));
    const stack: number[] = [];
    const segments: { start: number; end: number; colorIndex: number }[] = [];
    let prevPos = 0;
    for (const e of events) {
        if (e.pos > prevPos && stack.length > 0)
            segments.push({ start: prevPos, end: e.pos, colorIndex: stack[stack.length - 1] });
        if (e.type === 'start') stack.push(e.colorIndex);
        else stack.pop();
        prevPos = e.pos;
    }
    return segments;
}

/** Selection colors for ::selection in iframe (matches CHIP_BG_CLASSES). */
const IFRAME_SELECTION_COLORS = [
    { bg: '#1f2937', text: '#ffffff' },
    { bg: '#f97316', text: '#ffffff' },
    { bg: '#ec4899', text: '#ffffff' },
    { bg: '#3b82f6', text: '#ffffff' },
    { bg: '#059669', text: '#ffffff' },
];

/** HTML document in iframe: selection → onInsertSelection + persistent highlight injection (from Editor). */
function HtmlDocumentIframe({
    doc,
    htmlContent,
    onInsertSelection,
    insertedSelections,
    insertedSelectionsCount = 0,
}: {
    doc: DocumentViewerDocument;
    htmlContent: string;
    onInsertSelection?: (text: string, range: { start: number; end: number; documentId: string }) => void;
    insertedSelections: InsertedSelectionRange[];
    insertedSelectionsCount?: number;
}) {
    const iframeRef = React.useRef<HTMLIFrameElement>(null);
    const [iframeLoaded, setIframeLoaded] = React.useState(false);

    const applyHighlights = React.useCallback(() => {
        const iframe = iframeRef.current;
        const body = iframe?.contentDocument?.body;
        if (!body) return;
        const rangesForDoc = insertedSelections
            .map((s, i) => ({ start: s.start, end: s.end, colorIndex: i, documentId: s.documentId }))
            .filter((s) => s.documentId === doc.id)
            .map(({ start, end, colorIndex }) => ({ start, end, colorIndex }));
        const textLen = (body.textContent || '').length;
        const segments = buildHighlightSegments(textLen, rangesForDoc);
        injectHighlightsInBody(body, segments, body.ownerDocument);
    }, [doc.id, insertedSelections]);

    React.useEffect(() => {
        if (iframeLoaded) applyHighlights();
    }, [iframeLoaded, applyHighlights]);

    React.useEffect(() => {
        if (!iframeLoaded) return;
        const iframe = iframeRef.current;
        const iframeDoc = iframe?.contentDocument;
        if (!iframeDoc?.head) return;
        let styleEl = iframeDoc.querySelector('style[data-selection-colors]');
        if (!styleEl) {
            styleEl = iframeDoc.createElement('style');
            styleEl.setAttribute('data-selection-colors', '1');
            iframeDoc.head.appendChild(styleEl);
        }
        const colors = IFRAME_SELECTION_COLORS[insertedSelectionsCount % IFRAME_SELECTION_COLORS.length];
        styleEl.textContent = `*::selection { background-color: ${colors.bg} !important; color: ${colors.text} !important; }`;
    }, [iframeLoaded, insertedSelectionsCount]);

    React.useEffect(() => {
        if (!iframeLoaded || !onInsertSelection) return;
        const iframe = iframeRef.current;
        const body = iframe?.contentDocument?.body;
        if (!body) return;

        const handleMouseUp = () => {
            const iframeDoc = body.ownerDocument;
            const sel = iframeDoc.getSelection();
            if (!sel || sel.isCollapsed) return;
            const r = sel.getRangeAt(0);
            const text = r.toString().trim();
            if (!text) return;
            const startRange = iframeDoc.createRange();
            startRange.selectNodeContents(body);
            startRange.setEnd(r.startContainer, r.startOffset);
            const start = startRange.toString().length;
            const end = start + text.length;
            onInsertSelection(text, { start, end, documentId: doc.id });
            sel.removeAllRanges();
        };

        body.addEventListener('mouseup', handleMouseUp);
        return () => body.removeEventListener('mouseup', handleMouseUp);
    }, [iframeLoaded, doc.id, onInsertSelection]);

    const handleIframeLoad = React.useCallback(() => setIframeLoaded(true), []);

    return (
        <iframe
            ref={iframeRef}
            srcDoc={htmlContent}
            title={doc.name}
            className="w-full flex-1 min-h-[400px] border-0 rounded"
            sandbox="allow-same-origin"
            onLoad={handleIframeLoad}
        />
    );
}

/** Extract whole blocks in order. Tables, p, h1-h6, ul, ol, div stay intact (never split). */
function extractDocxBlocks(html: string): string[] {
    const s = (html || '').trim();
    if (!s) return [];
    const re = /<table[\s\S]*?<\/table>|<p[\s\S]*?<\/p>|<h[1-6][^>]*>[\s\S]*?<\/h[1-6]>|<ul[\s\S]*?<\/ul>|<ol[\s\S]*?<\/ol>/gi;
    const blocks: string[] = [];
    let match;
    let lastEnd = 0;
    while ((match = re.exec(s)) !== null) {
        const before = s.slice(lastEnd, match.index).trim();
        if (before) blocks.push(before);
        blocks.push(match[0]);
        lastEnd = re.lastIndex;
    }
    const rest = s.slice(lastEnd).trim();
    if (rest) blocks.push(rest);
    return blocks;
}

const DOCX_BLOCKS_PER_PAGE = 28;

/** Paginate DOCX into DIN A4 pages. Tables stay whole. Document-like styling. */
function wrapDocxAsDocument(bodyHtml: string): string {
    const blocks = extractDocxBlocks((bodyHtml || '').trim());
    const style = `
        html,body,*{box-sizing:border-box !important;}
        body{margin:0;padding:16px 0;min-height:100%;background:#d1d5db !important;
            font-family:'Times New Roman',Times,serif;font-size:11pt;line-height:1.35;color:#000;}
        .docx-doc{display:flex;flex-direction:column;align-items:center;gap:24px;width:210mm;margin:0 auto;}
        .docx-page-wrap{display:flex;flex-direction:column;align-items:flex-start;width:210mm;}
        .docx-page{width:210mm;min-height:297mm;background:#fff;box-shadow:0 2px 10px rgba(0,0,0,0.12);padding:25mm;}
        .docx-page-label{font-size:11px;color:#6b7280;margin-bottom:6px;}
        h1{font-size:18pt;margin:0 0 12pt;font-weight:bold;}
        h2,h3{font-size:12pt;margin:12pt 0 6pt;font-weight:bold;}
        p{margin:0 0 6pt;}
        table{border-collapse:collapse;width:100%;margin:6pt 0;}td,th{border:1px solid #333;padding:4pt 6pt;vertical-align:top;}
        ul,ol{margin:0 0 6pt;padding-left:20pt;}
        .docx-page u,.docx-placeholder{text-decoration:underline;text-underline-offset:1px;}
    `;
    if (blocks.length === 0) {
        return `<!DOCTYPE html><html><head><meta charset="utf-8"/><style>${style}</style></head><body><div class="docx-doc"><div class="docx-page-wrap"><span class="docx-page-label">Page 1 of 1</span><div class="docx-page"><p></p></div></div></div></body></html>`;
    }
    const pageCount = Math.max(1, Math.ceil(blocks.length / DOCX_BLOCKS_PER_PAGE));
    const pages: string[] = [];
    for (let p = 0; p < pageCount; p++) {
        let chunk = blocks.slice(p * DOCX_BLOCKS_PER_PAGE, (p + 1) * DOCX_BLOCKS_PER_PAGE).join('');
        chunk = chunk.replace(/\[([^\]]+)\]/g, '<u class="docx-placeholder">[$1]</u>');
        pages.push(`<div class="docx-page-wrap"><span class="docx-page-label">Page ${p + 1} of ${pageCount}</span><div class="docx-page">${chunk}</div></div>`);
    }
    return `<!DOCTYPE html><html><head><meta charset="utf-8"/><style>${style}</style></head><body><div class="docx-doc">${pages.join('')}</div></body></html>`;
}

/** DOCX viewer using mammoth.js (BSD-2-Clause) – converts in browser, no backend needed. */
function DocxMammothViewer({
    doc,
    onInsertSelection,
    insertedSelections,
    insertedSelectionsCount = 0,
}: {
    doc: DocumentViewerDocument;
    onInsertSelection?: (text: string, range: { start: number; end: number; documentId: string }) => void;
    insertedSelections: InsertedSelectionRange[];
    insertedSelectionsCount?: number;
}) {
    const [htmlContent, setHtmlContent] = React.useState<string | null>(doc.htmlContent || null);
    const [error, setError] = React.useState<string | null>(null);
    const [loading, setLoading] = React.useState(!doc.htmlContent && !!doc.data);

    React.useEffect(() => {
        if (doc.htmlContent) {
            setHtmlContent(doc.htmlContent);
            setLoading(false);
            setError(null);
            return;
        }
        if (!doc.data) {
            setLoading(false);
            setError('No file data');
            return;
        }
        let cancelled = false;
        setLoading(true);
        setError(null);
        const base64 = doc.data.startsWith('data:') ? doc.data.split(',', 2)[1] || '' : doc.data;
        const binary = atob(base64);
        const bytes = new Uint8Array(binary.length);
        for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
        mammoth
            .convertToHtml({ arrayBuffer: bytes.buffer })
            .then((result) => {
                if (cancelled) return;
                const fullHtml = wrapDocxAsDocument(result.value);
                setHtmlContent(fullHtml);
                setLoading(false);
            })
            .catch((err) => {
                if (cancelled) return;
                setError(err?.message || 'Conversion failed');
                setLoading(false);
                setHtmlContent(null);
            });
        return () => { cancelled = true; };
    }, [doc.id, doc.data, doc.htmlContent]);

    if (loading) {
        return (
            <div className="flex flex-1 min-h-[300px] items-center justify-center gap-2 text-gray-500">
                <Loader2 size={20} className="animate-spin" />
                <span className="text-sm">Loading document…</span>
            </div>
        );
    }
    if (error || !htmlContent) {
        return (
            <div className="flex flex-1 min-h-[200px] items-center justify-center text-sm text-amber-600">
                {error || '(No text content)'}
            </div>
        );
    }
    return (
        <HtmlDocumentIframe
            doc={doc}
            htmlContent={htmlContent}
            onInsertSelection={onInsertSelection}
            insertedSelections={insertedSelections}
            insertedSelectionsCount={insertedSelectionsCount}
        />
    );
}

export default function DocumentViewer({
    isOpen,
    onClose,
    canClose = true,
    title = 'Document Viewer',
    mode = 'dock',
    documents,
    onAddFiles,
    onRemoveDocument,
    onLearnDocument,
    learnStates,
    learnReady,
    onInsertSelection,
    insertedSelectionsCount = 0,
    insertedSelections = [],
    indexStatus,
    previewNotice,
    onDownload,
    onEditSpreadsheet,
}: DocumentViewerProps) {
    const [selectedId, setSelectedId] = useState<string | null>(null);
    // Workbooks the spreadsheet viewer may not read (a file the document_viewer tool pushed
    // from outside the served roots) or that are gone: they show their text, as before. Kept
    // by document AND path, so a new path for the same document gets a fresh try.
    const [unreadableSheets, setUnreadableSheets] = useState<ReadonlyMap<string, string>>(() => new Map());
    const markUnreadable = React.useCallback((id: string, path: string) => {
        setUnreadableSheets(prev => (prev.get(id) === path ? prev : new Map(prev).set(id, path)));
    }, []);
    const sheetPathOf = (doc: DocumentViewerDocument) => {
        const path = spreadsheetPath(doc);
        return path !== null && unreadableSheets.get(doc.id) === path ? null : path;
    };
    const [listExpanded, setListExpanded] = useState(true);
    const fileInputRef = useRef<HTMLInputElement>(null);
    const contentAreaRef = useRef<HTMLDivElement>(null);
    const autoCollapseRef = useRef<ReturnType<typeof setTimeout> | null>(null);
    // The content area's height as measured: a workbook card is one panel high (its tabs at
    // the bottom, no outer scroll) and follows a resize, instead of the window's 100vh.
    const [contentHeight, setContentHeight] = useState(0);

    const handleContentMouseUp = () => {
        if (!onInsertSelection) return;
        const sel = typeof window !== 'undefined' ? window.getSelection() : null;
        if (!sel || !contentAreaRef.current || !sel.rangeCount) return;
        const text = sel.toString().trim();
        if (!text) return;
        if (!contentAreaRef.current.contains(sel.anchorNode)) return;
        const pres = contentAreaRef.current.querySelectorAll('pre[data-document-id]');
        let pre: Element | null = null;
        for (const p of pres) {
            if (p.contains(sel.anchorNode)) {
                pre = p;
                break;
            }
        }
        if (!pre) return;
        const documentId = pre.getAttribute('data-document-id') ?? '';
        if (!documentId) return;
        const r = sel.getRangeAt(0);
        const startRange = document.createRange();
        startRange.setStart(pre, 0);
        startRange.setEnd(r.startContainer, r.startOffset);
        const start = startRange.toString().length;
        const end = start + text.length;
        onInsertSelection(text, { start, end, documentId });
        sel.removeAllRanges();
    };

    useEffect(() => {
        if (!isOpen) return;
        setListExpanded(true);
        if (autoCollapseRef.current) clearTimeout(autoCollapseRef.current);
        autoCollapseRef.current = setTimeout(() => {
            setListExpanded(false);
            autoCollapseRef.current = null;
        }, AUTO_COLLAPSE_MS);
        return () => {
            if (autoCollapseRef.current) clearTimeout(autoCollapseRef.current);
        };
    }, [isOpen]);

    useEffect(() => {
        if (!selectedId || !contentAreaRef.current) return;
        const el = contentAreaRef.current.querySelector(`[data-document-id="${selectedId}"]`);
        if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }, [selectedId]);

    const hasDocuments = documents.length > 0;
    // A workbook card is as wide as the panel (no page width), so the open list needs room.
    const hasSheetCard = documents.some(doc => sheetPathOf(doc) !== null);
    useEffect(() => {
        const el = contentAreaRef.current;
        if (!el || typeof ResizeObserver === 'undefined') return;
        const measure = () => setContentHeight(prev => (prev === el.clientHeight ? prev : el.clientHeight));
        measure();
        const observer = new ResizeObserver(measure);
        observer.observe(el);
        return () => observer.disconnect();
    }, [mode, isOpen, hasDocuments]);
    const selectedDoc = documents.find((d) => d.id === selectedId) ?? documents[0];

    const getContentWithHighlightsForDoc = React.useCallback(
        (doc: DocumentViewerDocument) => {
            const content = doc.content ?? '(No text content)';
            const rangesForDoc = insertedSelections
                .map((s, i) => ({ start: s.start, end: s.end, colorIndex: i, documentId: s.documentId }))
                .filter((s) => s.documentId === doc.id)
                .map(({ start, end, colorIndex }) => ({ start, end, colorIndex }));
            if (rangesForDoc.length === 0) return null;
            const segments = buildHighlightSegments(content.length, rangesForDoc);
            const parts: React.ReactNode[] = [];
            let lastEnd = 0;
            for (let i = 0; i < segments.length; i++) {
                const seg = segments[i];
                if (seg.start > lastEnd) parts.push(content.slice(lastEnd, seg.start));
                parts.push(
                    <span key={i} className={cn('rounded-sm', CHIP_BG_CLASSES[seg.colorIndex % CHIP_BG_CLASSES.length])}>
                        {content.slice(seg.start, seg.end)}
                    </span>
                );
                lastEnd = seg.end;
            }
            if (lastEnd < content.length) parts.push(content.slice(lastEnd));
            return parts;
        },
        [insertedSelections]
    );

    /** A document as its text, the one text view of both layouts: `data-document-id` is what
     *  lets a selection in it be attached to the chat. */
    const textView = (doc: DocumentViewerDocument) => (doc.content ? (
        <pre
            data-document-id={doc.id}
            className={cn(
                'w-full max-w-full whitespace-pre-wrap break-words font-sans text-sm text-gray-800 m-0 flex-1 min-h-0',
                INSERTION_COLOR_CLASSES[insertedSelectionsCount % INSERTION_COLOR_CLASSES.length]
            )}
        >
            {getContentWithHighlightsForDoc(doc) ?? doc.content}
        </pre>
    ) : (
        // Outside the selectable text: selecting it must not put the placeholder in the chat.
        <p className="m-0 text-sm text-gray-500 select-none">(No text content)</p>
    ));

    const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
        const files = e.target.files ? Array.from(e.target.files) : [];
        if (files.length) {
            onAddFiles(files);
        }
        e.target.value = '';
    };

    const idxDotClass = indexStatus === 'indexing' ? 'bg-amber-500'
        : indexStatus === 'error' ? 'bg-red-500'
            : indexStatus === 'ready' ? 'bg-green-500'
                : 'bg-gray-400';
    const idxLabelClass = indexStatus === 'indexing' ? 'text-amber-600'
        : indexStatus === 'error' ? 'text-red-600'
            : indexStatus === 'ready' ? 'text-green-600'
                : '';
    const idxLabel = indexStatus === 'indexing' ? 'Indexing…'
        : indexStatus === 'error' ? 'Error'
            : indexStatus === 'ready' ? 'Ready'
                : 'Ready';

    if (!isOpen && mode === 'overlay') return null;

    if (mode === 'dock') {
        return (
            <div
                className={cn(
                    'relative h-full w-full overflow-hidden rounded-2xl border border-gray-200 bg-[#F7F8FA] transition-all duration-300 ease-out',
                    isOpen ? 'translate-x-0 opacity-100' : 'translate-x-8 opacity-0 pointer-events-none'
                )}
                aria-hidden={!isOpen}
            >
                <div className="relative flex flex-row h-full w-full min-w-0">
                    <div
                        className={cn(
                            'flex flex-1 flex-col min-w-0 bg-[#F9FAFB] rounded-r-2xl overflow-hidden transition-[padding] duration-300 ease-out',
                            !listExpanded && 'pr-12',
                            // A workbook card spans the panel: the open list would cover its
                            // toolbar, its scrollbar and its right columns, so its width is
                            // kept free (a page-like card is centred and clears it).
                            listExpanded && hasSheetCard && 'lg:pr-[280px]'
                        )}
                    >
                        <div className="flex h-12 items-center justify-between gap-3 border-b border-gray-200 bg-white px-4 shrink-0">
                            <div className="flex items-center gap-3 min-w-0">
                                <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-gray-200 bg-white text-blue-600">
                                    <FileText size={14} />
                                </div>
                                <div className="min-w-0">
                                    <div className="text-xs font-semibold text-gray-900">{title}</div>
                                    {/* With a preview notice the row stays on one line (the header is h-12 and
                                        clips a wrapped row); below md only the dot and the notice remain. */}
                                    <div className={previewNotice ? 'flex items-center gap-2 text-[10px] text-gray-500 flex-nowrap' : 'flex items-center gap-2 text-[10px] text-gray-500 flex-wrap'}>
                                        <span
                                            className="relative flex h-1.5 w-1.5 shrink-0"
                                            title={indexStatus === 'indexing' ? 'Attachments are being prepared for search' : undefined}
                                        >
                                            {indexStatus === 'indexing' && (
                                                <span className="absolute inline-flex h-full w-full rounded-full bg-amber-500 opacity-75 animate-ping" />
                                            )}
                                            <span className={cn('relative inline-flex h-1.5 w-1.5 rounded-full', previewNotice ? 'bg-amber-500' : idxDotClass)} />
                                        </span>
                                        {previewNotice ? (
                                            <span role="status" aria-live="polite" className="min-w-0 truncate text-amber-600" title={previewNotice}>{previewNotice}</span>
                                        ) : (
                                            <span className={cn('uppercase', idxLabelClass)}>{idxLabel}</span>
                                        )}
                                        <span className={cn('text-gray-300', previewNotice && 'max-md:hidden')}>·</span>
                                        <span className={cn('rounded bg-gray-100 px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wide text-gray-500 shrink-0', previewNotice && 'max-md:hidden')}>
                                            Attachments
                                        </span>
                                        <span className={cn('truncate font-mono text-[11px] text-gray-600', previewNotice && 'max-md:hidden')}>
                                            {documents.length === 0
                                                ? 'No document'
                                                : documents.length === 1
                                                    ? documents[0].name
                                                    : `${documents.length} documents (scroll through)`}
                                        </span>
                                    </div>
                                </div>
                            </div>
                            <button
                                onClick={() => { if (canClose) onClose(); }}
                                disabled={!canClose}
                                title={canClose ? undefined : (indexStatus === 'indexing' ? 'Attachments are being indexed - please wait or press Stop' : undefined)}
                                className={cn(
                                    "rounded-full p-1 shrink-0 transition",
                                    canClose
                                        ? "text-gray-400 hover:bg-gray-100 hover:text-gray-600"
                                        : "text-gray-300 cursor-not-allowed"
                                )}
                                aria-label="Close"
                            >
                                <X size={14} />
                            </button>
                        </div>
                        <div className="flex-1 min-h-0 min-w-0 flex flex-col overflow-hidden">
                            <div
                                ref={contentAreaRef}
                                onMouseUp={handleContentMouseUp}
                                className="flex-1 min-h-0 min-w-0 overflow-auto bg-[#d1d5db] w-full"
                            >
                                {!hasDocuments ? (
                                    <div className="flex flex-col items-center justify-center h-full min-h-[200px] gap-2 text-gray-400 text-sm">
                                        <FileText size={32} className="opacity-50" />
                                        <p>No documents. Click &quot;Add document&quot; to open attachments.</p>
                                        <p className="text-xs">The assistant can then respond based on their content.</p>
                                    </div>
                                ) : (
                                    <div className="min-h-full flex flex-col items-center py-4 px-2 gap-6">
                                        {documents.map((doc, index) => {
                                            const isImg = doc.mimeType?.startsWith('image/') && doc.content?.startsWith('data:');
                                            const htmlContent = isHtmlDocument(doc) ? extractHtmlContent(doc.content ?? '') : null;
                                            const officeHtml = isOfficeWithHtml(doc) ? doc.htmlContent! : null;
                                            const mdHtml = isMarkdownDocument(doc) && doc.content
                                                ? `<div class="markdown-body">${renderMarkdownDocument(doc.content)}</div>`
                                                : null;
                                            // Force the LIGHT markdown theme: the plain
                                            // github-markdown.css auto-switches to dark via
                                            // prefers-color-scheme, so a dark OS/desktop rendered
                                            // the report on a dark page. The -light variant + an
                                            // explicit color-scheme keeps it white everywhere.
                                            const displayHtml = htmlContent ?? (isDocxWithData(doc) ? null : officeHtml) ?? (mdHtml ? `<!DOCTYPE html><html data-color-mode="light" data-light-theme="light"><head>${markdownFrameHead()}<meta charset="utf-8"/><meta name="color-scheme" content="light"/>${markdownFrameSheet('light')}<style>:root{color-scheme:light}html,body{background:#fff}.markdown-body{box-sizing:border-box;min-width:200px;max-width:980px;margin:0 auto;padding:45px;background:#fff;color:#1f2328;}</style></head><body>${mdHtml}</body></html>` : null);
                                            const sheetPath = sheetPathOf(doc);
                                            const showPdf = isPdfWithData(doc);
                                            const showDocx = isDocxWithData(doc);
                                            const showAsDocument = !!sheetPath || showPdf || showDocx || !!displayHtml;
                                            return (
                                                <div
                                                    key={`${doc.id}-${index}`}
                                                    className={cn(
                                                        'flex justify-center',
                                                        // A workbook uses the panel's whole width, as a spreadsheet program does;
                                                        // a page-like document keeps its reading width.
                                                        sheetPath ? 'w-full' : showAsDocument ? 'w-full max-w-4xl' : 'w-[210mm] max-w-full'
                                                    )}
                                                    data-document-id={doc.id}
                                                >
                                                    <div
                                                        className={cn(
                                                            'box-border rounded-sm flex flex-col',
                                                            sheetPath ? 'w-full p-2 pt-0 bg-transparent' : showAsDocument ? 'w-full min-h-[calc(100vh-6rem)] p-2 pt-0 bg-transparent' : 'w-[210mm] max-w-full min-h-[297mm] py-[25mm] px-[25mm] bg-white shadow-sm',
                                                        )}
                                                        style={showAsDocument ? undefined : {
                                                            backgroundImage: 'repeating-linear-gradient(to bottom, transparent 0, transparent 297mm, rgba(0,0,0,0.06) 297mm, rgba(0,0,0,0.06) 298mm)',
                                                        }}
                                                    >
                                                        <div className="text-[10px] text-gray-400 font-mono mb-2 shrink-0 flex items-center justify-between gap-2">
                                                            <span>{doc.name}</span>
                                                            {onInsertSelection && (
                                                                <span className="text-[9px] text-gray-400" title="Select text → colored attachment to chat">Select → Attachment</span>
                                                            )}
                                                        </div>
                                                        {sheetPath ? (
                                                            <div className="min-h-[320px] flex flex-col" style={{ height: sheetCardHeightPx(contentHeight, SHEET_CARD_CHROME_DOCK_PX) }}>
                                                                <SpreadsheetViewer
                                                                variant="embedded"
                                                                filePath={sheetPath}
                                                                title={doc.name}
                                                                onDownload={onDownload ?? (() => {})}
                                                                onUnavailable={() => markUnreadable(doc.id, sheetPath)}
                                                                onInsertCell={onInsertSelection ? (text) => onInsertSelection(text, { start: 0, end: text.length, documentId: doc.id }) : undefined}
                                                                onEdit={onEditSpreadsheet ? () => onEditSpreadsheet(sheetPath, doc.name) : undefined}
                                                            />
                                                            </div>
                                                        ) : isWorkbookPending(doc) ? (
                                                            <WorkbookPending fallback={textView(doc)} />
                                                        ) : isImg ? (
                                                            <div className="flex flex-1 min-h-0 items-center justify-center">
                                                                <img src={doc.content} alt={doc.name} className="max-w-full max-h-full object-contain rounded shadow-sm" />
                                                            </div>
                                                        ) : showPdf ? (
                                                            <PdfWithHighlights
                                                                src={pdfDataUrl(doc)}
                                                                title={doc.name}
                                                                className="flex-1 min-h-0"
                                                                insertedSelections={insertedSelections}
                                                                nextSelectionColorIndex={insertedSelections?.length ?? 0}
                                                                documentId={doc.id}
                                                                content={doc.content}
                                                                onInsertSelection={onInsertSelection}
                                                            />
                                                        ) : showDocx ? (
                                                            <DocxMammothViewer
                                                                doc={doc}
                                                                onInsertSelection={onInsertSelection}
                                                                insertedSelections={insertedSelections}
                                                                insertedSelectionsCount={insertedSelectionsCount}
                                                            />
                                                        ) : displayHtml ? (
                                                            <HtmlDocumentIframe
                                                                doc={doc}
                                                                htmlContent={displayHtml}
                                                                onInsertSelection={onInsertSelection}
                                                                insertedSelections={insertedSelections}
                                                                insertedSelectionsCount={insertedSelectionsCount}
                                                            />
                                                        ) : (
                                                            textView(doc)
                                                        )}
                                                    </div>
                                                </div>
                                            );
                                        })}
                                    </div>
                                )}
                            </div>
                        </div>
                    </div>

                    <div
                        className={cn(
                            'absolute top-0 right-0 bottom-0 z-10 flex flex-col border-l border-gray-200 overflow-hidden bg-white shadow-[-4px_0_12px_rgba(0,0,0,0.08)]',
                            'transition-[width] duration-300 ease-out',
                            listExpanded ? 'w-[280px]' : 'w-12'
                        )}
                    >
                        {listExpanded ? (
                            <>
                                <div className="flex h-12 items-center justify-between border-b border-gray-100 px-4 shrink-0">
                                    <span className="text-xs font-semibold uppercase tracking-wide text-gray-500">
                                        Document list
                                    </span>
                                    <button
                                        type="button"
                                        onClick={() => setListExpanded(false)}
                                        className="rounded p-1.5 text-gray-400 hover:bg-gray-100 hover:text-gray-600 transition"
                                        title="Collapse list"
                                        aria-label="Collapse list"
                                    >
                                        <ChevronRight size={16} />
                                    </button>
                                </div>
                                <div className="flex-1 overflow-y-auto px-4 py-3 flex flex-col gap-2 min-h-0 min-w-0">
                                    <button
                                        type="button"
                                        onClick={() => fileInputRef.current?.click()}
                                        className="flex items-center gap-2 rounded-xl border border-gray-200 bg-white px-3 py-2.5 text-left text-[13px] font-medium text-gray-700 hover:border-blue-200 hover:bg-blue-50/50 transition"
                                    >
                                        <Plus size={14} />
                                        Add document
                                    </button>
                                    <input
                                        ref={fileInputRef}
                                        type="file"
                                        multiple
                                        accept={FILE_ACCEPT}
                                        className="hidden"
                                        onChange={handleFileChange}
                                    />
                                    {documents.map((doc, index) => (
                                        <div
                                            key={`${doc.id}-${index}`}
                                            className={cn(
                                                'flex items-center gap-2 rounded-xl border px-3 py-2.5 transition cursor-pointer',
                                                selectedId === doc.id
                                                    ? 'border-blue-200 bg-blue-50/50 ring-1 ring-blue-50'
                                                    : 'border-gray-100 bg-gray-50 hover:border-gray-200'
                                            )}
                                            onClick={() => setSelectedId(doc.id)}
                                        >
                                            <FileText size={14} className="shrink-0 text-gray-500" />
                                            <span className="flex-1 truncate text-[13px] font-medium text-gray-900" title={doc.name}>
                                                {doc.name}
                                            </span>
{onLearnDocument && (
                                                <button
                                                    type="button"
                                                    onClick={(e) => {
                                                        e.stopPropagation();
                                                        if ((learnReady || indexStatus === 'ready') && learnStates?.[doc.name] !== 'learning') onLearnDocument(doc.name);
                                                    }}
                                                    disabled={!(learnReady || indexStatus === 'ready') || learnStates?.[doc.name] === 'learning'}
                                                    className="rounded p-1 text-amber-500 hover:text-amber-300 hover:bg-amber-500/10 hover:scale-125 transition-all disabled:opacity-45 disabled:text-gray-500 disabled:hover:scale-100 disabled:hover:bg-transparent"
                                                    title={learnStates?.[doc.name] === 'learned' ? 'Learned into long-term memory' : 'Learn this document into long-term memory'}
                                                    aria-label={`Learn ${doc.name}`}
                                                >
                                                    {learnStates?.[doc.name] === 'learning'
                                                        ? <Loader2 size={12} className="animate-spin text-violet-600" />
                                                        : learnStates?.[doc.name] === 'learned'
                                                            ? <Check size={12} className="text-emerald-600" />
                                                            : indexStatus === 'indexing'
                                                                ? <Loader2 size={12} className="animate-spin text-amber-500/70" />
                                                                : <GraduationCap size={12} />}
                                                </button>
                                            )}
                                            <button
                                                type="button"
                                                onClick={(e) => {
                                                    e.stopPropagation();
                                                    onRemoveDocument(doc.id);
                                                    if (selectedId === doc.id) {
                                                        const next = documents.find((d) => d.id !== doc.id);
                                                        setSelectedId(next?.id ?? null);
                                                    }
                                                }}
                                                className="rounded p-1 text-gray-400 hover:bg-red-50 hover:text-red-600 transition"
                                                aria-label={`Remove ${doc.name}`}
                                            >
                                                <Trash2 size={12} />
                                            </button>
                                        </div>
                                    ))}
                                </div>
                            </>
                        ) : (
                            <div className="flex flex-col items-center py-3 gap-2 h-full bg-white">
                                <button
                                    type="button"
                                    onClick={() => setListExpanded(true)}
                                    className="flex flex-col items-center gap-1.5 rounded-lg p-2 text-gray-600 hover:bg-gray-300 hover:text-gray-800 transition w-full"
                                    title="Show document list"
                                    aria-label="Show document list"
                                >
                                    <ChevronLeft size={18} />
                                    <List size={16} />
                                    <span className="text-[9px] font-medium uppercase tracking-wider" style={{ writingMode: 'vertical-rl', textOrientation: 'mixed' }}>
                                        List
                                    </span>
                                </button>
                                {documents.length > 0 && (
                                    <span className="text-[10px] text-gray-400 tabular-nums">
                                        {documents.length}
                                    </span>
                                )}
                            </div>
                        )}
                    </div>
                </div>
            </div>
        );
    }

    return (
        <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 backdrop-blur-sm p-4 sm:p-8 max-md:p-0">
            <div className="relative flex flex-row h-[90vh] w-full max-w-[1500px] overflow-hidden rounded-2xl bg-[#F3F4F6] shadow-2xl min-w-0 max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0">
                <div
                    className={cn(
                        'flex flex-1 flex-col min-w-0 bg-[#F9FAFB] overflow-hidden transition-[padding] duration-300 ease-out',
                        !listExpanded && 'pr-12',
                        listExpanded && hasSheetCard && 'md:pr-[320px]'
                    )}
                >
                    <div className="flex h-14 shrink-0 items-center justify-between gap-3 border-b border-gray-200 bg-white px-6">
                        <div className="flex items-center gap-3 min-w-0">
                            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-blue-500 text-white shadow-sm dark:bg-[#3a3a3a] dark:text-gray-100 dark:shadow-none">
                                <FileText size={18} />
                            </div>
                            <div className="min-w-0">
                                <div className="text-sm font-semibold text-gray-900">{title}</div>
                                <div className="flex items-center gap-2 text-xs text-gray-500 flex-wrap">
                                    <span>Ready</span>
                                    <span className="text-gray-300">·</span>
                                    <span className="rounded bg-gray-100 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-gray-500">
                                        Attachments
                                    </span>
                                    <span className="truncate font-mono text-gray-600">
                                        {documents.length === 0 ? '—' : documents.length === 1 ? documents[0].name : `${documents.length} documents (scroll through)`}
                                    </span>
                                </div>
                            </div>
                        </div>
                        <button
                            onClick={() => { if (canClose) onClose(); }}
                            disabled={!canClose}
                            title={canClose ? undefined : (indexStatus === 'indexing' ? 'Attachments are being indexed - please wait or press Stop' : undefined)}
                            className={cn(
                                "rounded-full p-2 shrink-0 transition",
                                canClose
                                    ? "text-gray-400 hover:bg-gray-100 hover:text-gray-600"
                                    : "text-gray-300 cursor-not-allowed"
                            )}
                            aria-label="Close"
                        >
                            <X size={16} />
                        </button>
                    </div>
                    <div className="flex-1 min-h-0 min-w-0 flex flex-col overflow-hidden">
                        <div
                            ref={contentAreaRef}
                            onMouseUp={handleContentMouseUp}
                            className="flex-1 min-h-0 min-w-0 overflow-auto bg-[#d1d5db] w-full"
                        >
                            {!hasDocuments ? (
                                <div className="flex flex-col items-center justify-center h-full min-h-[280px] gap-2 text-gray-400 text-sm">
                                    <FileText size={40} className="opacity-50" />
                                    <p>No documents. Add a document to open attachments.</p>
                                </div>
                            ) : (
                                <div className="min-h-full flex flex-col items-center py-6 px-4 gap-6">
                                    {documents.map((doc, index) => {
                                        const isImg = doc.mimeType?.startsWith('image/') && doc.content?.startsWith('data:');
                                        const htmlContent = isHtmlDocument(doc) ? extractHtmlContent(doc.content ?? '') : null;
                                        const officeHtml = isOfficeWithHtml(doc) ? doc.htmlContent! : null;
                                        const mdHtml = isMarkdownDocument(doc) && doc.content
                                            ? `<div class="markdown-body">${renderMarkdownDocument(doc.content)}</div>`
                                            : null;
                                        const displayHtml = htmlContent ?? (isDocxWithData(doc) ? null : officeHtml) ?? (mdHtml ? `<!DOCTYPE html><html><head>${markdownFrameHead()}<meta charset="utf-8"/>${markdownFrameSheet('auto')}<style>.markdown-body{box-sizing:border-box;min-width:200px;max-width:980px;margin:0 auto;padding:45px;}</style></head><body>${mdHtml}</body></html>` : null);
                                        const sheetPathOverlay = sheetPathOf(doc);
                                        const showPdfOverlay = isPdfWithData(doc);
                                        const showDocxOverlay = isDocxWithData(doc);
                                        const showAsDocumentOverlay = !!sheetPathOverlay || showPdfOverlay || showDocxOverlay || !!displayHtml;
                                        return (
                                            <div
                                                key={`${doc.id}-${index}`}
                                                className={cn(
                                                    'flex justify-center',
                                                    sheetPathOverlay ? 'w-full' : showAsDocumentOverlay ? 'w-full max-w-4xl' : 'w-[210mm] max-w-full'
                                                )}
                                                data-document-id={doc.id}
                                            >
                                                <div
                                                    className={cn(
                                                        'box-border rounded-sm flex flex-col',
                                                        sheetPathOverlay ? 'w-full p-2 pt-0 bg-transparent' : showAsDocumentOverlay ? 'w-full min-h-[calc(100vh-8rem)] p-2 pt-0 bg-transparent' : 'w-[210mm] max-w-full min-h-[297mm] py-[25mm] px-[25mm] bg-white shadow-sm'
                                                    )}
                                                    style={showAsDocumentOverlay ? undefined : {
                                                        backgroundImage: 'repeating-linear-gradient(to bottom, transparent 0, transparent 297mm, rgba(0,0,0,0.06) 297mm, rgba(0,0,0,0.06) 298mm)',
                                                    }}
                                                >
                                                    <div className="text-xs text-gray-400 font-mono mb-2 shrink-0">
                                                        {doc.name}
                                                    </div>
                                                    {sheetPathOverlay ? (
                                                        <div className="min-h-[320px] flex flex-col" style={{ height: sheetCardHeightPx(contentHeight, SHEET_CARD_CHROME_OVERLAY_PX) }}>
                                                            <SpreadsheetViewer
                                                                variant="embedded"
                                                                filePath={sheetPathOverlay}
                                                                title={doc.name}
                                                                onDownload={onDownload ?? (() => {})}
                                                                onUnavailable={() => markUnreadable(doc.id, sheetPathOverlay)}
                                                                onInsertCell={onInsertSelection ? (text) => onInsertSelection(text, { start: 0, end: text.length, documentId: doc.id }) : undefined}
                                                                onEdit={onEditSpreadsheet ? () => onEditSpreadsheet(sheetPathOverlay, doc.name) : undefined}
                                                            />
                                                        </div>
                                                    ) : isWorkbookPending(doc) ? (
                                                        <WorkbookPending fallback={textView(doc)} />
                                                    ) : isImg ? (
                                                        <div className="flex flex-1 min-h-0 items-center justify-center">
                                                            <img src={doc.content} alt={doc.name} className="max-w-full max-h-full object-contain rounded shadow-sm" />
                                                        </div>
                                                    ) : showPdfOverlay ? (
                                                        <PdfWithHighlights
                                                            src={pdfDataUrl(doc)}
                                                            title={doc.name}
                                                            className="flex-1 min-h-0"
                                                            insertedSelections={insertedSelections}
                                                            nextSelectionColorIndex={insertedSelections?.length ?? 0}
                                                            documentId={doc.id}
                                                            content={doc.content}
                                                            onInsertSelection={onInsertSelection}
                                                        />
                                                    ) : showDocxOverlay ? (
                                                        <DocxMammothViewer
                                                            doc={doc}
                                                            onInsertSelection={onInsertSelection}
                                                            insertedSelections={insertedSelections}
                                                            insertedSelectionsCount={insertedSelectionsCount}
                                                        />
                                                    ) : displayHtml ? (
                                                        <HtmlDocumentIframe
                                                            doc={doc}
                                                            htmlContent={displayHtml}
                                                            onInsertSelection={onInsertSelection}
                                                            insertedSelections={insertedSelections}
                                                            insertedSelectionsCount={insertedSelectionsCount}
                                                        />
                                                    ) : (
                                                        textView(doc)
                                                    )}
                                                </div>
                                            </div>
                                        );
                                    })}
                                </div>
                            )}
                        </div>
                    </div>
                </div>
                <div
                    className={cn(
                        'absolute top-0 right-0 bottom-0 z-10 flex flex-col border-l border-gray-200 overflow-hidden bg-white shadow-[-4px_0_12px_rgba(0,0,0,0.08)]',
                        'transition-[width] duration-300 ease-out',
                        listExpanded ? 'w-[320px]' : 'w-12'
                    )}
                >
                    {listExpanded ? (
                        <>
                            <div className="flex h-14 items-center justify-between border-b border-gray-100 px-5 shrink-0">
                                <span className="text-sm font-semibold text-gray-700">Document list</span>
                                <button
                                    type="button"
                                    onClick={() => setListExpanded(false)}
                                    className="rounded p-2 text-gray-400 hover:bg-gray-100 hover:text-gray-600"
                                    title="Collapse list"
                                    aria-label="Collapse list"
                                >
                                    <ChevronRight size={18} />
                                </button>
                            </div>
                            <div
                                className={cn(
                                    'flex-1 overflow-y-auto px-5 py-4 flex flex-col gap-3 min-h-0 min-w-0'
                                )}
                            >
                                <button
                                    type="button"
                                    onClick={() => fileInputRef.current?.click()}
                                    className="flex items-center gap-2 rounded-xl border border-gray-200 bg-white px-4 py-3 text-left text-sm font-medium text-gray-700 hover:border-blue-200 hover:bg-blue-50/50 transition"
                                >
                                    <Plus size={16} />
                                    Add document
                                </button>
                                <input
                                    ref={fileInputRef}
                                    type="file"
                                    multiple
                                    accept={FILE_ACCEPT}
                                    className="hidden"
                                    onChange={handleFileChange}
                                />
                                {documents.map((doc, index) => (
                                    <div
                                        key={`${doc.id}-${index}`}
                                        className={cn(
                                            'flex items-center gap-2 rounded-xl border px-4 py-3 transition cursor-pointer',
                                            selectedId === doc.id ? 'border-blue-200 bg-blue-50/50' : 'border-gray-100 bg-gray-50'
                                        )}
                                        onClick={() => setSelectedId(doc.id)}
                                    >
                                        <FileText size={16} className="shrink-0 text-gray-500" />
                                        <span className="flex-1 truncate text-sm font-medium text-gray-900">{doc.name}</span>
{onLearnDocument && (
                                                <button
                                                    type="button"
                                                    onClick={(e) => {
                                                        e.stopPropagation();
                                                        if ((learnReady || indexStatus === 'ready') && learnStates?.[doc.name] !== 'learning') onLearnDocument(doc.name);
                                                    }}
                                                    disabled={!(learnReady || indexStatus === 'ready') || learnStates?.[doc.name] === 'learning'}
                                                    className="rounded p-1.5 text-amber-500 hover:text-amber-300 hover:bg-amber-500/10 hover:scale-125 transition-all disabled:opacity-45 disabled:text-gray-500 disabled:hover:scale-100 disabled:hover:bg-transparent"
                                                    title={learnStates?.[doc.name] === 'learned' ? 'Learned into long-term memory' : 'Learn this document into long-term memory'}
                                                    aria-label={`Learn ${doc.name}`}
                                                >
                                                    {learnStates?.[doc.name] === 'learning'
                                                        ? <Loader2 size={14} className="animate-spin text-violet-600" />
                                                        : learnStates?.[doc.name] === 'learned'
                                                            ? <Check size={14} className="text-emerald-600" />
                                                            : indexStatus === 'indexing'
                                                                ? <Loader2 size={14} className="animate-spin text-amber-500/70" />
                                                                : <GraduationCap size={14} />}
                                                </button>
                                            )}
                                            <button
                                            type="button"
                                            onClick={(e) => {
                                                e.stopPropagation();
                                                onRemoveDocument(doc.id);
                                                if (selectedId === doc.id) {
                                                    const next = documents.find((d) => d.id !== doc.id);
                                                    setSelectedId(next?.id ?? null);
                                                }
                                            }}
                                            className="rounded p-1.5 text-gray-400 hover:bg-red-50 hover:text-red-600"
                                            aria-label={`Remove ${doc.name}`}
                                        >
                                            <Trash2 size={14} />
                                        </button>
                                    </div>
                                ))}
                            </div>
                        </>
                    ) : (
                        <div className="flex flex-col items-center py-4 gap-2 h-full bg-white">
                            <button
                                type="button"
                                onClick={() => setListExpanded(true)}
                                className="flex flex-col items-center gap-2 rounded-lg p-2 text-gray-600 hover:bg-gray-300 hover:text-gray-800 transition w-full"
                                title="Show document list"
                                aria-label="Show document list"
                            >
                                <ChevronLeft size={20} />
                                <List size={18} />
                                <span className="text-[10px] font-medium uppercase tracking-wider" style={{ writingMode: 'vertical-rl', textOrientation: 'mixed' }}>
                                    List
                                </span>
                            </button>
                            {documents.length > 0 && (
                                <span className="text-xs text-gray-500 tabular-nums">{documents.length}</span>
                            )}
                        </div>
                    )}
                </div>
            </div>
        </div>
    );
}
