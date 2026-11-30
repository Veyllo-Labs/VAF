'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

import React, { useState, useEffect, useRef, useMemo, useCallback } from 'react';
import dynamic from 'next/dynamic';
import { useTranslations } from 'next-intl';
import { useEditShortcuts } from '@/hooks/useEditShortcuts';
import { X, Download, FileText, Save, Loader2, CheckCircle2, Circle, Plus, Trash2, ChevronDown, Bold, Italic, Underline, List, ListOrdered, AlignLeft, AlignCenter, AlignRight, Highlighter, Eraser, Printer, Undo2, Redo2 } from 'lucide-react';
import { cn, getApiBase } from '@/lib/utils';
import { markdownFramePolicy, renderMarkdownForEditor } from '@/lib/markdownImages';
import { downloadText } from '@/lib/download';
import { sanitizeDocumentCopy } from '@/lib/sanitize';
import { CHIP_BG_CLASSES, INSERTION_COLOR_CLASSES } from '@/components/DocumentViewer';
import NativeDocxEditor from '@/components/NativeDocxEditor';
import SpreadsheetEditor from '@/components/SpreadsheetEditor';
import { isSpreadsheetFile } from '@/lib/workbookGrid';
import type { SheetDraft } from '@/lib/workbookEdit';
import EditorFileBanner from '@/components/EditorFileBanner';
import { fileInfoFromResponse, readerFailure, saveEditorFile, type EditorFileInfo, type SaveConflict } from '@/lib/editorFile';
import type { NativeDocxDocument } from '@/lib/docxNative';

const PdfWithHighlights = dynamic(() => import('@/components/PdfWithHighlights'), { ssr: false });

/** Document for attachments mode (extracted text/image). */
export type DocumentEditorAttachment = {
    id: string;
    name: string;
    mimeType?: string;
    content?: string;
    /** Base64 or data-URL for raw file; used to display original PDF. */
    data?: string;
};

/** Check if attachment is a PDF with raw data for original display. */
function isPdfWithData(doc: DocumentEditorAttachment): boolean {
    if (!doc.data) return false;
    const name = (doc.name || '').toLowerCase();
    const mime = (doc.mimeType || '').toLowerCase();
    return name.endsWith('.pdf') || mime === 'application/pdf';
}

/** Build data URL for PDF from base64 or existing data URL. */
function pdfDataUrl(doc: DocumentEditorAttachment): string {
    const d = doc.data || '';
    if (d.startsWith('data:')) return d;
    return `data:application/pdf;base64,${d}`;
}

/** One inserted selection for quote chips and persistent highlight. */
export type InsertedSelectionRange = {
    text: string;
    start: number;
    end: number;
    documentId: string;
    pageNumber?: number;
    itemIndices?: number[];
};

export type DocumentEditorProps = {
    isOpen: boolean;
    onClose: () => void;
    canClose?: boolean;
    /** Kernel editor: path to file to edit. When set, attachments props are ignored. */
    filePath?: string;
    title?: string;
    initialContent?: string;
    /** Called whenever content changes (typing, load, toolbar). Parent can store per-session to restore on chat switch. */
    onContentChange?: (content: string) => void;
    initialDocxModel?: NativeDocxDocument | null;
    onDocxModelChange?: (document: NativeDocxDocument) => void;
    mode?: 'overlay' | 'dock';
    status?: string;
    presence?: 'online' | 'idle' | 'error';
    steps?: Array<{
        id: string;
        title: string;
        description?: string;
        status: 'pending' | 'running' | 'completed';
    }>;
    /** Attachments mode: list of documents (no right-side list). */
    documents?: DocumentEditorAttachment[];
    onAddFiles?: (files: File[]) => void;
    onRemoveDocument?: (id: string) => void;
    onInsertSelection?: (text: string, range: { start: number; end: number; documentId: string; pageNumber?: number; itemIndices?: number[] }) => void;
    insertedSelectionsCount?: number;
    insertedSelections?: InsertedSelectionRange[];
    /** What the editor knew about its file when it was last mounted (restored per chat). */
    initialFileInfo?: EditorFileInfo | null;
    /** The file's revision, loss report and edit copy changed (load, save). */
    onFileInfo?: (info: EditorFileInfo) => void;
    /** A save went to the edit copy: the editor and the agent work on in `path` from now on. */
    onRetarget?: (path: string, info: EditorFileInfo) => void;
    /** Open another file in this editor (the edit copy). */
    onOpenFile?: (path: string) => void;
    /** Unsaved changes appeared or were saved. */
    onDirtyChange?: (dirty: boolean) => void;
    /** The restored draft already had unsaved changes. */
    initialDirty?: boolean;
    /** The agent rewrote the file while this draft had unsaved changes. */
    externalChange?: boolean;
    onExternalChangeHandled?: () => void;
    /** The agent opened ANOTHER file while this draft had unsaved changes: it waits here. */
    pendingFile?: string | null;
    onOpenPending?: () => void;
    onKeepDraft?: () => void;
    /** The grid editor's draft of cell edits, kept per chat like the other drafts. */
    initialSheetDraft?: SheetDraft | null;
    onSheetDraftChange?: (draft: SheetDraft) => void;
    /** The page's one binary download lane (the grid editor's Download). */
    onDownload?: (path: string, name: string) => void;
    /** The chat this editor belongs to: a saved attachment's copy lands there. */
    sessionId?: string;
};

const FILE_ACCEPT = '.pdf,.docx,.xlsx,.pptx,.txt,.md,.json,.csv';

/** Only PDF cannot be edited in the editor. .pptx is loaded as HTML, .docx opens in the native editor, a workbook in the grid editor; .html/.htm are loaded and edited as HTML (rendered). */
const BINARY_DOCUMENT_EXTENSIONS = /\.pdf$/i;
function isBinaryDocumentPath(path: string): boolean {
    return Boolean(path && BINARY_DOCUMENT_EXTENSIONS.test(path));
}
/** Office formats: load via as-html, save via save-pptx (.docx opens in the native editor). */
function isDocxPath(path: string): boolean {
    return Boolean(path && /\.docx?$/i.test(path));
}
function isPptxPath(path: string): boolean {
    return Boolean(path && /\.pptx$/i.test(path));
}
function isOfficePath(path: string): boolean {
    return isDocxPath(path) || isPptxPath(path);
}
function isMarkdownPath(path: string): boolean {
    return Boolean(path && /\.(md|mdx|markdown)$/i.test(path));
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

/** Same colors as CHIP_BG – applied via setProperty(..., 'important') so they win in the iframe. */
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

/** Injected in document head. The .md / HTML editor is ONE continuous A4-width sheet
 *  that grows naturally ("infinitely" long) — no JS pagination (real pagination lives in
 *  the native .docx editor now). Print uses native CSS paged media so the browser
 *  fragments the flow across physical A4 pages line-by-line (no dead space). */
const A4_EDITOR_STYLE = `
                html, body, body * { box-sizing: border-box !important; }
                html, body { scrollbar-width: none !important; -ms-overflow-style: none !important; }
                html::-webkit-scrollbar, body::-webkit-scrollbar { display: none !important; }
                html { width: 100% !important; margin: 0 !important; padding: 0 !important; background: #e5e7eb !important; }

                /* body IS the continuous A4-width sheet, centered on a gray canvas. */
                html body {
                    width: 210mm !important; max-width: 210mm !important;
                    margin: 16px auto !important; padding: 25mm !important;
                    background: #ffffff !important; box-shadow: 0 2px 10px rgba(0,0,0,0.18) !important;
                    min-height: 297mm !important; overflow: visible !important; outline: none !important;
                }
                html body > * { max-width: 100% !important; }
                html body > *:first-child { margin-top: 0 !important; }

                /* Print: native paged media. Paragraphs fragment line-by-line across pages
                   (NO break-inside:avoid on <p>) -> no dead space in the PDF. */
                @page { size: A4; margin: 25mm; }
                @media print {
                    html { background: #ffffff !important; }
                    html body { width: auto !important; max-width: none !important; margin: 0 !important;
                        padding: 0 !important; box-shadow: none !important; min-height: 0 !important; }
                    body h1, body h2, body h3, body h4, body h5, body h6,
                    body li, body tr, body img, body figure, body blockquote, body pre { break-inside: avoid !important; }
                    body h1, body h2, body h3 { break-after: avoid !important; }
                    body thead { display: table-header-group !important; }
                }
            `;

/** Default iframe height is ~150px; expand so stacked A4 sheets are visible (outer panel scrolls). */
/**
 * Sandbox of the editable sheet. The editor is driven entirely from this component - it
 * writes the document, sets contentEditable, runs execCommand and queryCommand*, attaches
 * its listeners and calls print() - so the frame needs the app's origin (to be reachable)
 * and modals (for print), but none of its own script. Deliberately without allow-scripts:
 * the sheet holds files from anywhere, and with scripts an onerror attribute or a nested
 * srcdoc frame in the file ran as the viewer (measured in Chromium; editing, selection,
 * undo and print work the same without it).
 */
const EDITOR_FRAME_SANDBOX = 'allow-same-origin allow-modals';

function resizeEditorIframe(iframe: HTMLIFrameElement | null): void {
    if (!iframe) return;
    const d = iframe.contentDocument;
    if (!d?.documentElement) return;
    const sh = Math.max(d.documentElement.scrollHeight, d.body?.scrollHeight ?? 0, 320);
    iframe.style.height = `${Math.ceil(sh)}px`;
}

function ensureA4EditorStyles(doc: Document): void {
    if (doc.querySelector('style[data-a4]')) return;
    const style = doc.createElement('style');
    style.setAttribute('data-a4', '1');
    style.textContent = A4_EDITOR_STYLE;
    const head = doc.head;
    if (head) head.appendChild(style);
    else doc.documentElement.appendChild(style);
}

/**
 * Research exports are full HTML documents. Feeding that string to doc.write() can yield fragile iframe layout;
 * we inject only body inner HTML plus original head styles so the editor shell (center + A4) is predictable.
 */
function extractEditorBodyAndHeadStyles(html: string): { bodyInner: string; headInjectHtml: string } {
    const t = html.trim();
    if (typeof window === 'undefined') {
        return { bodyInner: html, headInjectHtml: '' };
    }
    if (!/^\s*<!doctype\b|<html[\s>]/i.test(t)) {
        return { bodyInner: html, headInjectHtml: '' };
    }
    try {
        const parsed = new DOMParser().parseFromString(t, 'text/html');
        const headBits = Array.from(
            parsed.head.querySelectorAll('style, link[rel="stylesheet"], meta[charset], meta[name="viewport"]')
        )
            .map((el) => el.outerHTML)
            .join('');
        return { bodyInner: parsed.body.innerHTML, headInjectHtml: headBits };
    } catch {
        return { bodyInner: html, headInjectHtml: '' };
    }
}


/** Take the highlight spans (marked passages, a decoration) out of ``root``, keeping their text. */
function unwrapHighlights(root: ParentNode): void {
    root.querySelectorAll('span[data-highlight]').forEach((span) => {
        const parent = span.parentNode;
        if (!parent) return;
        while (span.firstChild) parent.insertBefore(span.firstChild, span);
        parent.removeChild(span);
    });
}

/** The sheet's HTML as the document holds it: the body without the highlight spans the editor
 *  draws over marked passages (inline styles that a save of an .html file would keep). The
 *  frame itself keeps them; a copy is unwrapped. The copy lives in an inert document of its
 *  own: a clone in the frame's live document restarts the load of every audio and video in
 *  it on each keystroke (a request per key to whatever host an .html file names), and each
 *  unwrap step there updates every live Range the highlights left behind (up to a second a
 *  key on 500 marked paragraphs). */
function editorBodyHtml(doc: Document): string {
    const copy = doc.implementation.createHTMLDocument('').importNode(doc.body, true) as HTMLElement;
    unwrapHighlights(copy);
    return copy.innerHTML;
}

function injectHighlightsInBody(body: HTMLElement, segments: { start: number; end: number; colorIndex: number }[], doc: Document): void {
    unwrapHighlights(body);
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

export default function DocumentEditor(props: DocumentEditorProps) {
    if (isSpreadsheetFile(props.filePath || '')) {
        // A workbook is edited cell by cell in the grid; its save keeps everything else.
        return (
            <SpreadsheetEditor
                filePath={props.filePath || ''}
                title={props.title || (props.filePath || '').split(/[\\/]/).pop() || ''}
                onClose={props.onClose}
                canClose={props.canClose}
                initialFileInfo={props.initialFileInfo}
                onFileInfo={props.onFileInfo}
                onRetarget={props.onRetarget}
                onOpenFile={props.onOpenFile}
                onDirtyChange={props.onDirtyChange}
                initialDirty={props.initialDirty}
                externalChange={props.externalChange}
                onExternalChangeHandled={props.onExternalChangeHandled}
                pendingFile={props.pendingFile}
                onOpenPending={props.onOpenPending}
                onKeepDraft={props.onKeepDraft}
                initialSheetDraft={props.initialSheetDraft}
                onSheetDraftChange={props.onSheetDraftChange}
                onDownload={props.onDownload ?? (() => {})}
                sessionId={props.sessionId}
            />
        );
    }
    if (isDocxPath(props.filePath || '')) {
        return (
            <NativeDocxEditor
                isOpen={props.isOpen}
                onClose={props.onClose}
                canClose={props.canClose}
                filePath={props.filePath || ''}
                title={props.title || 'Document Editor'}
                initialModel={props.initialDocxModel}
                onModelChange={props.onDocxModelChange}
                onInsertSelection={
                    props.onInsertSelection
                        ? (text, range) => props.onInsertSelection?.(text, range)
                        : undefined
                }
                insertedSelections={props.insertedSelections}
                initialFileInfo={props.initialFileInfo}
                onFileInfo={props.onFileInfo}
                onRetarget={props.onRetarget}
                onOpenFile={props.onOpenFile}
                onDirtyChange={props.onDirtyChange}
                initialDirty={props.initialDirty}
                externalChange={props.externalChange}
                onExternalChangeHandled={props.onExternalChangeHandled}
                pendingFile={props.pendingFile}
                onOpenPending={props.onOpenPending}
                onKeepDraft={props.onKeepDraft}
            />
        );
    }

    return <LegacyDocumentEditor {...props} />;
}

function LegacyDocumentEditor({
    isOpen,
    onClose,
    canClose = true,
    filePath = '',
    title = 'Document Editor',
    initialContent = '',
    onContentChange,
    initialDocxModel,
    onDocxModelChange,
    mode = 'overlay',
    status = '',
    presence,
    steps = [],
    documents = [],
    onAddFiles,
    onRemoveDocument,
    onInsertSelection,
    insertedSelectionsCount = 0,
    insertedSelections = [],
    initialFileInfo = null,
    onFileInfo,
    onRetarget,
    onOpenFile,
    onDirtyChange,
    initialDirty = false,
    externalChange = false,
    onExternalChangeHandled,
    pendingFile = null,
    onOpenPending,
    onKeepDraft,
}: DocumentEditorProps) {
    const tc = useTranslations('common');
    const tf = useTranslations('editorFile');
    const shortcuts = useEditShortcuts(tc('ctrlKey'));
    const [content, setContent] = useState<string>(initialContent);
    /**
     * Sync from parent when content is pushed from outside (e.g. agent replace_editor_selection).
     * Parent often keeps `content` undefined/'' while `loadDocument()` runs — must not wipe fetched HTML.
     */
    useEffect(() => {
        if (!isOpen || initialContent === undefined) return;
        if (initialContent === content) return;
        const ic = (initialContent || '').trim();
        // Parent often keeps '' while loadDocument() fills state — never wipe fetched HTML with empty prop.
        if (ic === '' && content.trim().length > 0) return;
        setContent(initialContent);
    }, [isOpen, initialContent, content]);
    const [isLoading, setIsLoading] = useState(false);
    const [isSaving, setIsSaving] = useState(false);
    // A LOAD error: it replaces the editor (there is nothing to edit). A save error never
    // goes here: it would unmount the draft, and the load error's "Try again" reloads the
    // file over it.
    const [error, setError] = useState<string | null>(null);
    // Why the last save failed: shown as a notice above the still-mounted editor, with a
    // retry that saves again.
    const [saveError, setSaveError] = useState<string | null>(null);
    const [saveMessage, setSaveMessage] = useState<string | null>(null);
    // The file as the editor loaded it: the revision a save names, what a save would lose,
    // and the content last loaded or saved, which is what "unsaved changes" is measured from.
    const [fileInfo, setFileInfo] = useState<EditorFileInfo | null>(initialFileInfo);
    const [conflict, setConflict] = useState<SaveConflict | null>(null);
    // A restored draft that was already dirty has no known baseline: it stays dirty until saved.
    const savedContentRef = useRef<string | null>(initialContent && !initialDirty ? initialContent : null);
    const dirtyRef = useRef(initialDirty);
    // The content now, for a save that answers after the person typed on: its closure still
    // holds what it sent.
    const contentRef = useRef(content);
    useEffect(() => {
        contentRef.current = content;
        const dirty = savedContentRef.current === null ? dirtyRef.current : content !== savedContentRef.current;
        if (dirty !== dirtyRef.current) {
            dirtyRef.current = dirty;
            onDirtyChange?.(dirty);
        }
    }, [content, onDirtyChange]);
    /** Current selection format so toolbar reflects it (like Word). */
    const [selectionFormat, setSelectionFormat] = useState<{
        fontName: string;
        fontSize: string;
        foreColor: string;
        bold: boolean;
        italic: boolean;
        underline: boolean;
        justifyLeft: boolean;
        justifyCenter: boolean;
        justifyRight: boolean;
        /** What the browser's own history of the editable body can still take back. */
        canUndo: boolean;
        canRedo: boolean;
    }>({
        fontName: 'Arial',
        fontSize: '3',
        foreColor: '#000000',
        bold: false,
        italic: false,
        underline: false,
        justifyLeft: true,
        justifyCenter: false,
        justifyRight: false,
        canUndo: false,
        canRedo: false,
    });
    const iframeRef = useRef<HTMLIFrameElement | null>(null);
    // Counts the iframes mounted, as the trigger that re-runs the sheet effect and its
    // companions: an error view that replaced the editor and went again (a failed export, a
    // failed reload) leaves a NEW, blank iframe, which must be written with the draft even
    // though the draft itself did not change. Whether a frame is new is told by the element.
    const [frameGen, setFrameGen] = useState(0);
    // The element last written, and the content it shows (written, or typed into it).
    const lastFrameElRef = useRef<HTMLIFrameElement | null>(null);
    const writtenContentRef = useRef<string | null>(null);
    const attachFrame = useCallback((el: HTMLIFrameElement | null) => {
        iframeRef.current = el;
        if (el) setFrameGen(g => g + 1);
    }, []);
    const fileInputRef = useRef<HTMLInputElement>(null);
    const attachmentsContentRef = useRef<HTMLDivElement>(null);
    const onInsertSelectionRef = useRef(onInsertSelection);
    onInsertSelectionRef.current = onInsertSelection;
    const insertedSelectionsRef = useRef(insertedSelections);
    insertedSelectionsRef.current = insertedSelections;
    const onContentChangeRef = useRef(onContentChange);
    onContentChangeRef.current = onContentChange;
    /** When user requests close, show browser confirm and only call onClose if they confirm. */
    const handleRequestClose = useCallback(() => {
        if (typeof window === 'undefined') {
            onClose();
            return;
        }
        const message = 'Do you really want to close the document editor? Unsaved changes may be lost.';
        if (window.confirm(message)) {
            onClose();
        }
    }, [onClose]);
    /** Saved selection when user clicks toolbar (so we can restore and execCommand). */
    const savedSelectionRef = useRef<{ doc: Document; range: Range } | null>(null);
    const [selectedAttachmentId, setSelectedAttachmentId] = useState<string | null>(null);
    const [attachmentsDropdownOpen, setAttachmentsDropdownOpen] = useState(false);

    const isAttachmentsMode = Array.isArray(documents) && documents.length >= 0 && !filePath;

    // Use presence from props if available, otherwise infer from status text
    const statusLower = (status || '').toLowerCase();
    const inferredPresence = presence
        ? presence
        : statusLower.includes('error') || statusLower.includes('fail')
            ? 'error'
            : statusLower.includes('saving') || statusLower.includes('loading')
                ? 'online'
                : 'idle';
    const presenceLabel = inferredPresence === 'online' ? 'Active' : inferredPresence === 'error' ? 'Error' : 'Ready';
    const presenceTone = inferredPresence === 'online'
        ? 'bg-emerald-500'
        : inferredPresence === 'error'
            ? 'bg-red-500'
            : 'bg-gray-400';

    const hasWorkflow = steps.length > 0;
    const displayFile = filePath?.split(/[/\\]/).pop() || 'document.html';
    const isBinaryDocument = isBinaryDocumentPath(filePath);

    const selectedAttachment = documents.find((d) => d.id === selectedAttachmentId) ?? documents[0];
    const attachmentDisplayContent = selectedAttachment?.content ?? '';
    const isAttachmentImage = selectedAttachment?.mimeType?.startsWith('image/');
    const attachmentContentWithHighlights = useMemo(() => {
        const text = attachmentDisplayContent || '(No text content)';
        const rangesForDoc = insertedSelections
            .map((s, i) => ({ start: s.start, end: s.end, colorIndex: i, documentId: s.documentId }))
            .filter((s) => s.documentId === selectedAttachment?.id)
            .map(({ start, end, colorIndex }) => ({ start, end, colorIndex }));
        if (rangesForDoc.length === 0) return null;
        const segments = buildHighlightSegments(text.length, rangesForDoc);
        const parts: React.ReactNode[] = [];
        let lastEnd = 0;
        for (let i = 0; i < segments.length; i++) {
            const seg = segments[i];
            if (seg.start > lastEnd) parts.push(text.slice(lastEnd, seg.start));
            parts.push(
                <span key={i} className={cn('rounded-sm', CHIP_BG_CLASSES[seg.colorIndex % CHIP_BG_CLASSES.length])}>
                    {text.slice(seg.start, seg.end)}
                </span>
            );
            lastEnd = seg.end;
        }
        if (lastEnd < text.length) parts.push(text.slice(lastEnd));
        return parts;
    }, [attachmentDisplayContent, selectedAttachment?.id, insertedSelections]);

    const handleAttachmentsContentMouseUp = () => {
        if (!onInsertSelection || !selectedAttachment) return;
        const sel = typeof window !== 'undefined' ? window.getSelection() : null;
        if (!sel || !attachmentsContentRef.current || !sel.rangeCount) return;
        const text = sel.toString().trim();
        if (!text) return;
        if (!attachmentsContentRef.current.contains(sel.anchorNode)) return;
        const pre = attachmentsContentRef.current.querySelector('pre');
        if (!pre) return;
        const r = sel.getRangeAt(0);
        const startRange = document.createRange();
        startRange.setStart(pre, 0);
        startRange.setEnd(r.startContainer, r.startOffset);
        const start = startRange.toString().length;
        const end = start + text.length;
        onInsertSelection(text, { start, end, documentId: selectedAttachment.id });
    };

    const handleAttachmentFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
        const files = e.target.files ? Array.from(e.target.files) : [];
        if (files.length && onAddFiles) onAddFiles(files);
        e.target.value = '';
    };

    useEffect(() => {
        if (isAttachmentsMode && documents.length > 0 && !selectedAttachmentId)
            setSelectedAttachmentId(documents[0].id);
        if (isAttachmentsMode && documents.length > 0 && !documents.find((d) => d.id === selectedAttachmentId))
            setSelectedAttachmentId(documents[0].id);
    }, [isAttachmentsMode, documents, selectedAttachmentId]);

    // Load content from file when opened. Skip load when initialContent is set (restored from session).
    useEffect(() => {
        if (isOpen && filePath && !initialContent && !isBinaryDocument) {
            loadDocument();
        }
    }, [isOpen, filePath, isBinaryDocument, initialContent]);

    const FONT_SIZES = [['1', '10 pt'], ['2', '11 pt'], ['3', '12 pt'], ['4', '14 pt'], ['5', '16 pt'], ['6', '18 pt'], ['7', '24 pt']] as const;
    const FONT_FAMILIES = ['Arial', 'Helvetica', 'Times New Roman', 'Georgia', 'Courier New', 'Verdana'];

    /** Read current selection format from iframe and update toolbar state (Word-style). */
    const updateSelectionFormat = useCallback(() => {
        const doc = iframeRef.current?.contentDocument;
        if (!doc) return;
        const fontName = (doc.queryCommandValue('fontName') || '').replace(/['"]/g, '') || 'Arial';
        const fontSize = doc.queryCommandValue('fontSize') || '3';
        let foreColor = doc.queryCommandValue('foreColor') || '#000000';
        if (foreColor.startsWith('rgb')) {
            const m = foreColor.match(/\d+/g);
            if (m && m.length >= 3)
                foreColor = '#' + [Number(m[0]), Number(m[1]), Number(m[2])].map(x => x.toString(16).padStart(2, '0')).join('');
        }
        if (!foreColor.startsWith('#')) foreColor = '#000000';
        setSelectionFormat({
            fontName: FONT_FAMILIES.includes(fontName) ? fontName : 'Arial',
            fontSize: ['1', '2', '3', '4', '5', '6', '7'].includes(fontSize) ? fontSize : '3',
            foreColor,
            bold: doc.queryCommandState('bold'),
            italic: doc.queryCommandState('italic'),
            underline: doc.queryCommandState('underline'),
            justifyLeft: doc.queryCommandState('justifyLeft'),
            justifyCenter: doc.queryCommandState('justifyCenter'),
            justifyRight: doc.queryCommandState('justifyRight'),
            canUndo: doc.queryCommandEnabled('undo'),
            canRedo: doc.queryCommandEnabled('redo'),
        });
    }, []);

    // Update iframe content when content changes from outside (load/save); do NOT rewrite when user is typing (would steal focus)
    useEffect(() => {
        if (!iframeRef.current || !content) return;
        const doc = iframeRef.current.contentDocument;
        if (!doc) return;
        const sizeIframe = () => resizeEditorIframe(iframeRef.current);
        // Whether this run rewrites the sheet is decided once, here, by content alone. The
        // listeners further down are attached on EVERY run, because the cleanup of the
        // previous run has already removed them: a run that returned early left the body
        // without its input listener after the first keystroke, so nothing typed after it
        // reached the state that Save and the agent read.
        // A newly mounted iframe is always written: what it shows did not come from it. The
        // same frame is written only when the content differs from what it shows (what was
        // written into it, or typed or formatted in it), so neither the re-run its own mount
        // triggers (frameGen) nor typing writes it again, and an outside change (the agent's,
        // a sync) is never skipped: a flag "the last change came from the frame" stayed set
        // after a toolbar command on a caret changed nothing, and swallowed the next one.
        const freshFrame = lastFrameElRef.current !== iframeRef.current;
        lastFrameElRef.current = iframeRef.current;
        const rewrite = freshFrame || content !== writtenContentRef.current;
        if (rewrite) {
            writtenContentRef.current = content;
            const { bodyInner, headInjectHtml } = extractEditorBodyAndHeadStyles(content);
            // A Markdown file loads images only from this server's file lane
            // (web/lib/markdownImages.ts). The policy stays with the frame across
            // document.open(); that is safe because the editor is mounted once per file.
            const framePolicy = isMarkdownPath(filePath) ? markdownFramePolicy(window.location.origin) : '';
            doc.open();
            doc.write(
                `<!DOCTYPE html><html><head>${framePolicy}<meta charset="utf-8"/>${headInjectHtml}</head><body></body></html>`
            );
            doc.close();
            // The body itself IS the continuous, editable A4-width sheet, no JS pagination.
            doc.body.innerHTML = bodyInner;
            ensureA4EditorStyles(doc);
            doc.body.contentEditable = 'true';
            doc.body.style.outline = 'none';
        }
        // Size the iframe to the content once layout settles (and after webfonts and images
        // that load late), so the outer panel scrolls through the one long sheet. On EVERY
        // run, not only a rewriting one: the cleanup of the previous run cancelled its timers,
        // and the re-run a frame's mount triggers writes nothing, so a late image would leave
        // the frame too short.
        // Typing re-arms them too; the cleanup cancels the earlier ones, so at most one per
        // delay is pending.
        requestAnimationFrame(() => requestAnimationFrame(sizeIframe));
        const lateTimers = [120, 400, 800, 1500].map((ms) => window.setTimeout(sizeIframe, ms));
        try { doc.fonts?.ready?.then(sizeIframe).catch(() => { /* ignore */ }); } catch { /* ignore */ }

        const focusBodyOnMouseDown = (e: MouseEvent) => {
            if (doc.body.contains(e.target as Node)) doc.body.focus();
        };
        doc.body.addEventListener('mousedown', focusBodyOnMouseDown);
        const captureContent = () => {
            // The body IS the flow; only the highlight spans drawn over it are left out.
            const html = editorBodyHtml(doc);
            writtenContentRef.current = html;
            setContent(html);
            onContentChangeRef.current?.(html);
            sizeIframe();
            // Typing, and the browser's own undo and redo (they arrive here as input events
            // too), change what the history can still take back; the toolbar reads that.
            setTimeout(() => updateSelectionFormat(), 0);
        };
        doc.body.addEventListener('input', captureContent);
        const handleMouseUp = () => {
            const fn = onInsertSelectionRef.current;
            if (!fn) return;
            try {
                const sel = doc.getSelection();
                if (!sel || sel.isCollapsed) return;
                const r = sel.getRangeAt(0);
                const text = r.toString().trim();
                if (!text) return;
                const root = doc.body as Node;
                if (!root.contains(r.startContainer) || !root.contains(r.endContainer)) return;
                const startRange = doc.createRange();
                startRange.selectNodeContents(root);
                startRange.setEnd(r.startContainer, r.startOffset);
                const start = startRange.toString().length;
                const end = start + text.length;
                const overlapsExisting = (insertedSelectionsRef.current || []).some(
                    (s) => s.documentId === 'editor' && start < s.end && end > s.start
                );
                if (overlapsExisting) return;
                fn(text, { start, end, documentId: 'editor' });
            } catch {
                // cross-origin or no selection
            }
        };
        let selectionChangeTimeoutId: ReturnType<typeof setTimeout> | null = null;
        const handleSelectionChange = () => {
            if (selectionChangeTimeoutId) clearTimeout(selectionChangeTimeoutId);
            selectionChangeTimeoutId = setTimeout(() => {
                selectionChangeTimeoutId = null;
                updateSelectionFormat();
            }, 50);
        };
        doc.body.addEventListener('mouseup', handleMouseUp);
        doc.addEventListener('selectionchange', handleSelectionChange);

        return () => {
            if (selectionChangeTimeoutId) clearTimeout(selectionChangeTimeoutId);
            lateTimers.forEach((t) => clearTimeout(t));
            doc.body.removeEventListener('mousedown', focusBodyOnMouseDown);
            doc.body.removeEventListener('input', captureContent);
            doc.body.removeEventListener('mouseup', handleMouseUp);
            doc.removeEventListener('selectionchange', handleSelectionChange);
        };
    }, [content, isOpen, updateSelectionFormat, frameGen]);

    // ::selection color for next selection (same as DocumentViewer HtmlDocumentIframe)
    useEffect(() => {
        if (!iframeRef.current || !content || !isOpen) return;
        const iframeDoc = iframeRef.current.contentDocument;
        if (!iframeDoc?.head) return;
        let styleEl = iframeDoc.querySelector('style[data-selection-colors]');
        if (!styleEl) {
            styleEl = iframeDoc.createElement('style');
            styleEl.setAttribute('data-selection-colors', '1');
            iframeDoc.head.appendChild(styleEl);
        }
        const colors = INSERTION_HIGHLIGHT_COLORS[(insertedSelectionsCount ?? 0) % INSERTION_HIGHLIGHT_COLORS.length];
        styleEl.textContent = `*::selection { background-color: ${colors.bg} !important; color: ${colors.text} !important; }`;
    }, [content, isOpen, insertedSelectionsCount, frameGen]);

    // Apply highlights when insertedSelections or content changes – do NOT rewrite iframe (same as DocumentViewer)
    // Run always (even when empty) to clear highlights on deletion. Delay only when content changed (pagination).
    const prevContentForHighlightsRef = useRef<string | null>(null);
    useEffect(() => {
        if (!iframeRef.current || !content || !isOpen) return;
        const doc = iframeRef.current.contentDocument;
        if (!doc?.body) return;
        const root = doc.body as HTMLElement;
        if (!root) return;
        const rangesForEditor = (insertedSelections || [])
            .map((s, i) => ({ start: s.start, end: s.end, colorIndex: i }))
            .filter((_, i) => (insertedSelections?.[i]?.documentId ?? '') === 'editor');
        const contentChanged = prevContentForHighlightsRef.current !== content;
        prevContentForHighlightsRef.current = content;
        const apply = () => {
            const bodyEl = root as HTMLElement;
            const segments = buildHighlightSegments((bodyEl.textContent || '').length, rangesForEditor);
            injectHighlightsInBody(bodyEl, segments, doc);
        };
        const delay = contentChanged ? 100 : 0;
        const id = setTimeout(() => requestAnimationFrame(apply), delay);
        return () => clearTimeout(id);
    }, [insertedSelections, content, isOpen, frameGen]);

    const loadDocument = async () => {
        setIsLoading(true);
        setError(null);
        try {
            const base = getApiBase();
            const pathForUrl = (filePath || '').replace(/\\/g, '/');
            const url = isOfficePath(filePath)
                ? `${base}/api/file/as-html?path=${encodeURIComponent(pathForUrl)}`
                : `${base}/api/file?path=${encodeURIComponent(pathForUrl)}`;
            const response = await fetch(url);
            let text = await response.text();
            if (!response.ok) {
                // A reader failure is told by the code the server marks it with (busy, or
                // cannot start); anything else is the server's own sentence, never its raw
                // JSON body.
                let detail = '';
                let failure: ReturnType<typeof readerFailure>;
                try {
                    const parsed = JSON.parse(text);
                    failure = readerFailure(parsed?.detail);
                    if (typeof parsed?.detail === 'string') detail = parsed.detail;
                } catch {
                    detail = text;
                }
                if (failure === 'reader_busy') throw new Error(tf('readerBusyLoad'));
                if (failure === 'reader_unavailable') throw new Error(tf('readerUnavailable'));
                throw new Error(detail || response.statusText || 'Failed to load document');
            }
            const info = fileInfoFromResponse(response);
            if (isMarkdownPath(filePath)) {
                // Render Markdown (research/document reports) instead of showing raw
                // source text; saving converts the edited HTML back to Markdown on
                // the backend (/api/file/save). The markup is not rewritten (it is
                // saved back into the file); the frame's policy keeps its images local.
                text = await renderMarkdownForEditor(text);
            }
            savedContentRef.current = text;
            setContent(text);
            onContentChangeRef.current?.(text);
            setFileInfo(info);
            onFileInfo?.(info);
            setConflict(null);
            // What is on screen is the file now: an earlier save's failure no longer applies.
            setSaveError(null);
            onExternalChangeHandled?.();
        } catch (e) {
            setError(e instanceof Error ? e.message : 'Failed to load document');
        } finally {
            setIsLoading(false);
        }
    };

    /** Save the draft. It names the revision it was edited from, so a file that changed on
     *  disk meanwhile is not overwritten: the server answers 409 and the banner offers the
     *  choice. `overwrite` names the CURRENT revision instead (the person chose to); `asCopy`
     *  writes the edit copy. A lossy office file is saved to the copy by the server itself. */
    const saveDocument = async (opts: { overwrite?: boolean; asCopy?: boolean } = {}) => {
        setIsSaving(true);
        setSaveError(null);
        setSaveMessage(null);
        try {
            const base = getApiBase();
            const endpoint = isPptxPath(filePath) ? '/api/file/save-pptx' : '/api/file/save';
            const outcome = await saveEditorFile(`${base}${endpoint}`, {
                path: filePath,
                content,
                base_revision: opts.overwrite ? (conflict?.currentRevision ?? null) : (fileInfo?.revision ?? null),
                // The Markdown file is shown as HTML here; the server turns it back into
                // Markdown only because this says so.
                format: isMarkdownPath(filePath) ? 'html' : undefined,
                as_copy: Boolean(opts.asCopy),
            });
            if (!outcome.ok) {
                if (outcome.conflict) { setConflict(outcome.conflict); return; }
                if (outcome.code === 'reader_busy') throw new Error(tf('readerBusySave'));
                if (outcome.code === 'reader_unavailable') throw new Error(tf('readerUnavailableSave'));
                throw new Error(outcome.error || 'Failed to save document');
            }
            setConflict(null);
            const info: EditorFileInfo = { revision: outcome.revision, loss: [], editCopy: null };
            if (outcome.redirected && outcome.path && !onRetarget) {
                // The edits are in the copy, and this host cannot follow it: the draft stays
                // unsaved HERE, so the next save is not sent against the original's revision
                // as if it were the copy (the code viewer does the same).
                setSaveMessage(outcome.path);
                setTimeout(() => setSaveMessage(null), 5000);
                return;
            }
            // What this save carried is the new baseline; what was typed while it was out is
            // still unsaved, so the draft stays dirty and an agent rewrite does not replace it.
            savedContentRef.current = content;
            const stillDirty = contentRef.current !== content;
            dirtyRef.current = stillDirty;
            onDirtyChange?.(stillDirty);
            if (outcome.redirected && outcome.path) {
                onRetarget?.(outcome.path, info);
            } else {
                const next = { ...(fileInfo || info), revision: outcome.revision };
                setFileInfo(next);
                onFileInfo?.(next);
            }
            setSaveMessage(outcome.path || filePath || 'Saved.');
            setTimeout(() => setSaveMessage(null), 5000);
        } catch (e) {
            // A notice above the editor, never the load-error view: the draft stays mounted.
            setSaveError(e instanceof Error ? e.message : 'Failed to save document');
        } finally {
            setIsSaving(false);
        }
    };

    /** The button under an error that replaced the editor. It reloads the file ("Try again")
     *  only when the draft holds nothing unsaved; with unsaved changes it is "Back to my
     *  changes", says that the file was not reloaded, and returns to the draft, because a
     *  reload would put the file on disk over it. */
    const retryAfterError = () => {
        if (dirtyRef.current) {
            setError(null);
            return;
        }
        void loadDocument();
    };

    const fileBanner = (
        <EditorFileBanner
            info={fileInfo}
            conflict={conflict}
            externalChange={externalChange}
            pendingFile={pendingFile}
            saveError={saveError}
            onRetrySave={() => void saveDocument()}
            onOpenPending={onOpenPending}
            onKeepDraft={onKeepDraft}
            // The conflict stays until the load succeeds (loadDocument clears it then): a reload
            // that fails leaves the notice that the file differs on disk.
            onReload={() => void loadDocument()}
            onSaveAsCopy={() => void saveDocument({ asCopy: true })}
            onOverwrite={() => void saveDocument({ overwrite: true })}
            onOpenCopy={onOpenFile}
            onDismiss={() => onExternalChangeHandled?.()}
        />
    );

    // Native bridges exposed by the desktop window (QtWebEngine). Undefined in a
    // real browser, where the iframe's own print dialog / html2pdf are used.
    const getDesktopApi = () => (window as unknown as {
        pywebview?: { api?: {
            render_pdf?: (html: string, name: string, mode: string) => Promise<unknown>;
        } };
    }).pywebview?.api;
    const printBaseName = () => (displayFile || 'document').replace(/\.[^.]+$/, '') || 'document';
    // Full rendered HTML of the editor iframe (head A4 styles + continuous body) — the
    // desktop bridge renders this off-screen and prints it to PDF. The body is one
    // continuous A4-width flow; the @page / break-inside rules let the browser fragment
    // it across physical A4 pages line-by-line (no dead space).
    const editorPrintHtml = () => {
        const d = iframeRef.current?.contentDocument;
        if (!d?.documentElement) return '';
        return d.documentElement.outerHTML;
    };

    const openPrintDialog = async () => {
        const iframe = iframeRef.current;
        if (!iframe?.contentWindow) return;
        // Desktop: render the A4 document to PDF and open it in the system viewer,
        // whose print dialog targets any printer or saves as PDF (iframe.print()
        // does not reliably reach QtWebEngine's print signal). Browser: native dialog.
        const api = getDesktopApi();
        if (api?.render_pdf) {
            await api.render_pdf(editorPrintHtml(), printBaseName(), 'print');
            return;
        }
        iframe.contentWindow.focus();
        iframe.contentWindow.print();
    };

    const [isExportingPdf, setIsExportingPdf] = useState(false);
    const exportAsPDF = async () => {
        const iframe = iframeRef.current;
        // Desktop: native save-as-PDF via QtWebEngine printToPdf (faithful A4,
        // unlike html2canvas which drops styles inside the iframe).
        const api = getDesktopApi();
        if (api?.render_pdf && iframe?.contentDocument) {
            await api.render_pdf(editorPrintHtml(), printBaseName(), 'pdf');
            return;
        }
        const body = iframe?.contentDocument?.body;
        if (!body) return;
        setIsExportingPdf(true);
        try {
            // Clone content into main document so html2canvas preserves fonts and formatting
            // (rendering from iframe body often drops styles in html2canvas)
            const wrapper = document.createElement('div');
            wrapper.style.position = 'absolute';
            wrapper.style.left = '-9999px';
            wrapper.style.top = '0';
            wrapper.style.width = '210mm';
            wrapper.style.background = 'white';
            wrapper.style.padding = '25mm';
            wrapper.style.boxSizing = 'border-box';
            // Positioned content from the file is laid out inside this box, not over the app.
            wrapper.style.contain = 'layout paint';
            const style = document.createElement('style');
            style.textContent = `
                .pdf-export-page { width: 210mm; min-height: 297mm; background: white; padding: 0; box-sizing: border-box; }
                .pdf-export-page b, .pdf-export-page strong { font-weight: bold; }
                .pdf-export-page i, .pdf-export-page em { font-style: italic; }
                .pdf-export-page u { text-decoration: underline; }
            `;
            wrapper.appendChild(style);
            const contentDiv = document.createElement('div');
            contentDiv.className = 'pdf-export-page';
            // This copy lives in the APP's document, where an onerror attribute from the file
            // would run as the viewer and a position:fixed block would draw over the app; the
            // cleaned copy (web/lib/sanitize.ts) only feeds the PDF, the file itself is untouched.
            // body IS the continuous flow. A Markdown file's copy keeps only own sources: its
            // frame refused every other picture, and this copy would fetch it.
            contentDiv.innerHTML = sanitizeDocumentCopy(body.innerHTML, { ownSourcesOnly: isMarkdownPath(filePath) });
            wrapper.appendChild(contentDiv);
            document.body.appendChild(wrapper);
            try {
                const html2pdf = (await import('html2pdf.js')).default;
                const baseName = (displayFile || 'document').replace(/\.[^.]+$/, '') || 'document';
                const filename = `${baseName}.pdf`;
                await html2pdf().set({
                    margin: 10,
                    filename,
                    image: { type: 'jpeg', quality: 0.98 },
                    html2canvas: {
                        scale: 2,
                        useCss: true,
                        letterRendering: true,
                        logging: false,
                    },
                }).from(wrapper).save();
            } finally {
                wrapper.remove();
            }
        } catch (e) {
            setError(e instanceof Error ? e.message : 'PDF-Export fehlgeschlagen');
        } finally {
            setIsExportingPdf(false);
        }
    };

    // Native Save dialog in the desktop window, browser download everywhere else.
    // Through the shared helper because this used to branch on the bridge's
    // PRESENCE: a bridge that answered "not saved" left the person with no file
    // and no message, and a cancelled dialog fell through to a download anyway.
    const downloadHTML = () => downloadText(content, displayFile, 'text/html');

    const saveSelectionFromIframe = useCallback(() => {
        const doc = iframeRef.current?.contentDocument;
        if (!doc) return;
        const sel = doc.getSelection();
        if (!sel || sel.rangeCount === 0) return;
        const range = sel.getRangeAt(0).cloneRange();
        savedSelectionRef.current = { doc, range };
    }, []);

    const execEditorCommand = useCallback((command: string, value?: string) => {
        const doc = iframeRef.current?.contentDocument;
        const win = iframeRef.current?.contentWindow;
        if (!doc || !win) return;
        doc.body.focus();
        const sel = doc.getSelection();
        if (sel && savedSelectionRef.current?.doc === doc) {
            sel.removeAllRanges();
            sel.addRange(savedSelectionRef.current.range);
        }
        try {
            doc.execCommand(command, false, value ?? '');
            // What the frame shows now, so its own state is never written back into it, and
            // an outside change that follows always is.
            const html = editorBodyHtml(doc);
            writtenContentRef.current = html;
            setContent(html);
            onContentChangeRef.current?.(html);
            resizeEditorIframe(iframeRef.current);
            setTimeout(() => updateSelectionFormat(), 0);
        } finally {
            savedSelectionRef.current = null;
        }
    }, [updateSelectionFormat]);

    const toolbar = (
        <div
            className="flex flex-wrap items-center gap-0.5 border-b border-gray-200 bg-gray-50 px-2 py-1 shrink-0"
            onMouseDown={saveSelectionFromIframe}
        >
            {/* Undo / Redo are the browser's history of the editable body, driven through the
                same execCommand lane as the formatting; Ctrl+Z / Ctrl+Y inside the sheet do
                the same. Greyed out from queryCommandEnabled, refreshed on every input. */}
            <button type="button" onClick={() => execEditorCommand('undo')} disabled={!selectionFormat.canUndo} className="p-1.5 rounded hover:bg-gray-200 disabled:opacity-40 disabled:hover:bg-transparent" title={tc('undoWithShortcut', { shortcut: shortcuts.undo })} aria-label={tc('undo')}><Undo2 size={16} /></button>
            <button type="button" onClick={() => execEditorCommand('redo')} disabled={!selectionFormat.canRedo} className="p-1.5 rounded hover:bg-gray-200 disabled:opacity-40 disabled:hover:bg-transparent" title={tc('redoWithShortcut', { shortcut: shortcuts.redo })} aria-label={tc('redo')}><Redo2 size={16} /></button>
            <span className="w-px h-5 bg-gray-300 mx-0.5" />
            <button type="button" onClick={() => execEditorCommand('bold')} className={cn("p-1.5 rounded hover:bg-gray-200", selectionFormat.bold && "bg-gray-300")} title="Bold"><Bold size={16} /></button>
            <button type="button" onClick={() => execEditorCommand('italic')} className={cn("p-1.5 rounded hover:bg-gray-200", selectionFormat.italic && "bg-gray-300")} title="Italic"><Italic size={16} /></button>
            <button type="button" onClick={() => execEditorCommand('underline')} className={cn("p-1.5 rounded hover:bg-gray-200", selectionFormat.underline && "bg-gray-300")} title="Underline"><Underline size={16} /></button>
            <span className="w-px h-5 bg-gray-300 mx-0.5" />
            <select
                className="text-xs border border-gray-300 rounded px-1.5 py-1 bg-white min-w-[4rem]"
                value={selectionFormat.fontSize}
                onChange={(e) => execEditorCommand('fontSize', e.target.value)}
                onMouseDown={saveSelectionFromIframe}
                title="Font size"
            >
                {FONT_SIZES.map(([val, label]) => <option key={val} value={val}>{label}</option>)}
            </select>
            <select
                className="text-xs border border-gray-300 rounded px-1.5 py-1 bg-white min-w-[7rem]"
                value={selectionFormat.fontName}
                onChange={(e) => execEditorCommand('fontName', e.target.value)}
                onMouseDown={saveSelectionFromIframe}
                title="Font family"
            >
                {FONT_FAMILIES.map((f) => <option key={f} value={f}>{f}</option>)}
            </select>
            <span className="w-px h-5 bg-gray-300 mx-0.5" />
            <input
                type="color"
                className="w-7 h-7 cursor-pointer border border-gray-300 rounded p-0.5 bg-white"
                value={selectionFormat.foreColor}
                onMouseDown={saveSelectionFromIframe}
                onChange={(e) => execEditorCommand('foreColor', e.target.value)}
                title="Font color"
            />
            <button type="button" onClick={() => execEditorCommand('backColor', '#ffff00')} className="p-1.5 rounded hover:bg-gray-200" title="Highlight"><Highlighter size={16} /></button>
            <span className="w-px h-5 bg-gray-300 mx-0.5" />
            <button type="button" onClick={() => execEditorCommand('justifyLeft')} className={cn("p-1.5 rounded hover:bg-gray-200", selectionFormat.justifyLeft && "bg-gray-300")} title="Align left"><AlignLeft size={16} /></button>
            <button type="button" onClick={() => execEditorCommand('justifyCenter')} className={cn("p-1.5 rounded hover:bg-gray-200", selectionFormat.justifyCenter && "bg-gray-300")} title="Center"><AlignCenter size={16} /></button>
            <button type="button" onClick={() => execEditorCommand('justifyRight')} className={cn("p-1.5 rounded hover:bg-gray-200", selectionFormat.justifyRight && "bg-gray-300")} title="Align right"><AlignRight size={16} /></button>
            <span className="w-px h-5 bg-gray-300 mx-0.5" />
            <button type="button" onClick={() => execEditorCommand('insertUnorderedList')} className="p-1.5 rounded hover:bg-gray-200" title="Bulleted list"><List size={16} /></button>
            <button type="button" onClick={() => execEditorCommand('insertOrderedList')} className="p-1.5 rounded hover:bg-gray-200" title="Numbered list"><ListOrdered size={16} /></button>
            <span className="w-px h-5 bg-gray-300 mx-0.5" />
            <button type="button" onClick={() => execEditorCommand('removeFormat')} className="p-1.5 rounded hover:bg-gray-200" title="Clear formatting"><Eraser size={16} /></button>
            <span className="w-px h-5 bg-gray-300 mx-0.5" />
            <button type="button" onClick={() => void saveDocument()} disabled={isSaving} className="flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-medium text-gray-600 bg-white border border-gray-300 hover:bg-gray-100 disabled:opacity-50" title="Save">
                {isSaving ? <Loader2 size={14} className="animate-spin" /> : <Save size={14} />}
                Save
            </button>
            <button type="button" onClick={openPrintDialog} className="flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-medium text-gray-600 bg-white border border-gray-300 hover:bg-gray-100" title="Print (browser dialog)">
                <Printer size={14} />
                Print
            </button>
            <button type="button" onClick={exportAsPDF} disabled={isExportingPdf} className="flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-medium text-white bg-blue-500 hover:bg-blue-600 disabled:opacity-50 dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none" title="Download as PDF file">
                {isExportingPdf ? <Loader2 size={14} className="animate-spin" /> : <Download size={14} />}
                PDF
            </button>
            <button type="button" onClick={downloadHTML} className="flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-medium text-gray-600 bg-white border border-gray-300 hover:bg-gray-100" title="Download as HTML">
                <Download size={14} />
                Download
            </button>
            {saveMessage && (
                <span className="text-[10px] text-emerald-600 font-mono ml-1 truncate max-w-[200px]" title={saveMessage}>Saved: {saveMessage}</span>
            )}
        </div>
    );

    if (!isOpen && mode === 'overlay') return null;

    // Dock mode – attachments (no right-side list) or kernel editor
    if (mode === 'dock') {
        if (isAttachmentsMode) {
            const hasDocuments = documents.length > 0;
            return (
                <div
                    className={cn(
                        'relative h-full w-full overflow-hidden rounded-2xl border border-gray-200 bg-[#F7F8FA] transition-all duration-300 ease-out',
                        isOpen ? 'translate-x-0 opacity-100' : 'translate-x-8 opacity-0 pointer-events-none'
                    )}
                    aria-hidden={!isOpen}
                >
                    <div className="flex h-full w-full flex-col min-w-0 bg-[#F9FAFB] rounded-2xl overflow-hidden">
                        <div className="flex h-12 items-center justify-between border-b border-gray-200 bg-white px-4 shrink-0">
                            <div className="flex items-center gap-3 min-w-0">
                                <div className="flex h-7 w-7 items-center justify-center rounded-md border border-gray-200 bg-white text-blue-600 shrink-0">
                                    <FileText size={14} />
                                </div>
                                <div className="min-w-0">
                                    <div className="text-xs font-semibold text-gray-900 truncate">{title}</div>
                                    <div className="flex items-center gap-2 text-[10px] text-gray-500">
                                        <span className="h-1.5 w-1.5 rounded-full bg-gray-400 shrink-0" />
                                        <span className="uppercase">Ready</span>
                                    </div>
                                </div>
                                <div className="relative flex items-center gap-1">
                                    <span className="text-[10px] text-gray-500 uppercase tracking-wide shrink-0">Attachments</span>
                                    <button
                                        type="button"
                                        onClick={() => setAttachmentsDropdownOpen((o) => !o)}
                                        className="flex items-center gap-1 rounded-md border border-gray-200 bg-white px-2 py-1 text-xs text-gray-700 hover:bg-gray-50 min-w-0 max-w-[180px]"
                                    >
                                        <span className="truncate">{selectedAttachment?.name ?? 'No document'}</span>
                                        <ChevronDown size={12} className="shrink-0" />
                                    </button>
                                    {attachmentsDropdownOpen && (
                                        <>
                                            <div className="fixed inset-0 z-10" aria-hidden onClick={() => setAttachmentsDropdownOpen(false)} />
                                            <div className="absolute left-0 top-full mt-1 z-20 w-56 max-h-48 overflow-y-auto rounded-lg border border-gray-200 bg-white shadow-lg py-1">
                                                <button
                                                    type="button"
                                                    onClick={() => { fileInputRef.current?.click(); setAttachmentsDropdownOpen(false); }}
                                                    className="flex w-full items-center gap-2 px-3 py-2 text-left text-xs font-medium text-gray-700 hover:bg-blue-50"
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
                                                    onChange={handleAttachmentFileChange}
                                                />
                                                {documents.map((doc) => (
                                                    <div
                                                        key={doc.id}
                                                        className={cn(
                                                            'flex items-center gap-2 px-3 py-2 group',
                                                            selectedAttachment?.id === doc.id ? 'bg-blue-50' : 'hover:bg-gray-50'
                                                        )}
                                                    >
                                                        <button
                                                            type="button"
                                                            onClick={() => { setSelectedAttachmentId(doc.id); setAttachmentsDropdownOpen(false); }}
                                                            className="flex-1 min-w-0 text-left text-xs truncate text-gray-900"
                                                        >
                                                            {doc.name}
                                                        </button>
                                                        {onRemoveDocument && (
                                                            <button
                                                                type="button"
                                                                onClick={(e) => { e.stopPropagation(); onRemoveDocument(doc.id); if (selectedAttachment?.id === doc.id) setSelectedAttachmentId(documents.filter((d) => d.id !== doc.id)[0]?.id ?? null); }}
                                                                className="rounded p-1 text-gray-400 opacity-0 group-hover:opacity-100 hover:bg-red-50 hover:text-red-600"
                                                                aria-label={`Remove ${doc.name}`}
                                                            >
                                                                <Trash2 size={12} />
                                                            </button>
                                                        )}
                                                    </div>
                                                ))}
                                            </div>
                                        </>
                                    )}
                                </div>
                            </div>
                            <button
                                onClick={handleRequestClose}
                                className="rounded-full p-1 text-gray-400 transition hover:bg-gray-100 hover:text-gray-600 shrink-0"
                                aria-label="Close"
                            >
                                <X size={14} />
                            </button>
                        </div>
                        <div className="flex h-9 items-center gap-2 border-b border-gray-100 bg-white/80 px-4 text-xs text-gray-500 shrink-0">
                            <span className="truncate font-mono text-[11px]">{selectedAttachment?.name ?? 'No document selected'}</span>
                        </div>
                        <div className="flex-1 min-h-0 min-w-0 overflow-hidden p-4 flex flex-col">
                            <div className="flex flex-1 min-h-0 min-w-0 flex-col overflow-hidden rounded-xl border border-gray-200 bg-white">
                                <div
                                    ref={attachmentsContentRef}
                                    onMouseUp={handleAttachmentsContentMouseUp}
                                    className="flex-1 min-h-0 min-w-0 overflow-auto bg-white p-4 w-full"
                                >
                                    {!hasDocuments ? (
                                        <div className="flex flex-col items-center justify-center h-full gap-2 text-gray-400 text-sm">
                                            <FileText size={32} className="opacity-50" />
                                            <p>No documents. Click &quot;Add document&quot; to open attachments.</p>
                                            <p className="text-xs">The assistant can then respond to their content.</p>
                                        </div>
                                    ) : !selectedAttachment ? (
                                        <div className="text-gray-400 text-sm">Select a document.</div>
                                    ) : isAttachmentImage && selectedAttachment.content?.startsWith('data:') ? (
                                        <img src={selectedAttachment.content} alt={selectedAttachment.name} className="max-w-full h-auto" />
                                    ) : isPdfWithData(selectedAttachment) ? (
                                        <PdfWithHighlights
                                            src={pdfDataUrl(selectedAttachment)}
                                            title={selectedAttachment.name}
                                            className="w-full min-h-[500px] flex-1"
                                            insertedSelections={insertedSelections}
                                            nextSelectionColorIndex={insertedSelections?.length ?? 0}
                                            documentId={selectedAttachment.id}
                                            content={selectedAttachment.content}
                                            onInsertSelection={onInsertSelection}
                                        />
                                    ) : (
                                        <pre
                                            className={cn(
                                                'w-full max-w-full whitespace-pre-wrap break-words font-sans text-sm text-gray-800',
                                                INSERTION_COLOR_CLASSES[insertedSelectionsCount % INSERTION_COLOR_CLASSES.length]
                                            )}
                                        >
                                            {attachmentContentWithHighlights ?? (attachmentDisplayContent || '(No text content)')}
                                        </pre>
                                    )}
                                </div>
                            </div>
                        </div>
                    </div>
                </div>
            );
        }

        return (
            <div
                className={cn(
                    "relative h-full w-full overflow-hidden rounded-2xl border border-gray-200 bg-[#F7F8FA] transition-all duration-300 ease-out",
                    isOpen ? "translate-x-0 opacity-100" : "translate-x-8 opacity-0 pointer-events-none"
                )}
                aria-hidden={!isOpen}
            >
                <div className="flex h-full w-full min-w-0">
                    {/* Workflow panel (left side) - only shown if steps exist */}
                    {hasWorkflow && (
                        <div className="flex w-[36%] min-w-[280px] flex-col border-r border-gray-200 bg-white">
                            <div className="flex h-12 items-center justify-between border-b border-gray-100 px-4">
                                <span className="text-xs font-semibold uppercase tracking-wide text-gray-500">Document Steps</span>
                            </div>

                            <div className="relative flex-1 overflow-y-auto px-4 py-5">
                                <div className="absolute bottom-5 left-5 top-5 w-px bg-gray-200" />
                                <div className="space-y-4">
                                    {steps.map((step) => (
                                        <div key={step.id} className="relative pl-7">
                                            <div
                                                className={cn(
                                                    'absolute left-[2px] top-2 flex h-5 w-5 items-center justify-center rounded-full border border-white shadow-sm',
                                                    step.status === 'running' && 'bg-blue-100 text-blue-600',
                                                    step.status === 'completed' && 'bg-emerald-100 text-emerald-600',
                                                    step.status === 'pending' && 'bg-gray-100 text-gray-400'
                                                )}
                                            >
                                                {step.status === 'running' && <Loader2 size={12} className="animate-spin" />}
                                                {step.status === 'completed' && <CheckCircle2 size={12} />}
                                                {step.status === 'pending' && <Circle size={10} />}
                                            </div>

                                            <div
                                                className={cn(
                                                    'rounded-xl border px-3 py-2.5 transition',
                                                    step.status === 'running' && 'border-blue-200 bg-white ring-1 ring-blue-50',
                                                    step.status === 'completed' && 'border-gray-100 bg-gray-50',
                                                    step.status === 'pending' && 'border-gray-100 bg-white'
                                                )}
                                            >
                                                <div className="flex flex-col gap-1">
                                                    <div className="text-[13px] font-semibold text-gray-900">{step.title}</div>
                                                    {step.description && (
                                                        <div className="text-[11px] text-gray-500">{step.description}</div>
                                                    )}
                                                </div>
                                            </div>
                                        </div>
                                    ))}
                                </div>
                            </div>
                        </div>
                    )}

                    {/* Main content panel (right side) - same dimensions as DocumentViewer */}
                    <div className={cn("flex flex-1 flex-col min-w-0 w-0 bg-[#F9FAFB] overflow-hidden", !hasWorkflow ? "rounded-2xl" : "rounded-r-2xl")}>
                        {/* Header: icon, filename (black) + path (gray), status, buttons */}
                        <div className="flex h-12 items-center justify-between border-b border-gray-200 bg-white px-4 gap-2 min-w-0">
                            <div className="flex items-center gap-3 min-w-0 flex-1">
                                <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-gray-200 bg-white text-blue-600">
                                    <FileText size={14} />
                                </div>
                                <div className="min-w-0 flex-1 flex flex-col">
                                    <div className="flex items-center gap-2 text-xs min-w-0">
                                        <span className="font-semibold text-gray-900 shrink-0">{displayFile || title}</span>
                                        <span className="text-gray-400 truncate font-mono text-[11px]" title={filePath || undefined}>{filePath || 'No file selected'}</span>
                                    </div>
                                    <div className="flex items-center gap-2 text-[10px] text-gray-500">
                                        <span className={cn("h-1.5 w-1.5 rounded-full shrink-0", presenceTone)} />
                                        {status ? (
                                            <span className="text-gray-500">{status}</span>
                                        ) : (
                                            <span className="uppercase">{presenceLabel}</span>
                                        )}
                                    </div>
                                </div>
                            </div>
                            <div className="flex items-center gap-2 shrink-0">
                                {isBinaryDocument && (
                                    <a
                                        href={`${getApiBase()}/api/file?path=${encodeURIComponent(filePath)}`}
                                        download={displayFile}
                                        className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-white bg-blue-500 hover:bg-blue-600 rounded-md transition-colors dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                    >
                                        <Download size={14} />
                                        Download
                                    </a>
                                )}
                                <button
                                    onClick={handleRequestClose}
                                    className="rounded-full p-1 text-gray-400 transition hover:bg-gray-100 hover:text-gray-600"
                                    aria-label="Close"
                                >
                                    <X size={14} />
                                </button>
                            </div>
                        </div>

                        {/* Content area – same structure as DocumentViewer */}
                        <div className="flex-1 min-h-0 min-w-0 flex flex-col overflow-hidden">
                            {isBinaryDocument ? (
                                <div className="flex flex-1 flex-col items-center justify-center gap-4 p-6 text-center bg-white">
                                    <FileText size={48} className="text-gray-300" />
                                    <p className="text-sm text-gray-600 max-w-md">
                                        PDF files cannot be edited here.
                                    </p>
                                    <p className="text-xs text-gray-500">
                                        Word (.docx), PowerPoint (.pptx), and HTML (.html, .htm) are loaded and edited as HTML in the editor.
                                    </p>
                                    <p className="font-mono text-[11px] text-gray-400 break-all px-2">{filePath}</p>
                                    <a
                                        href={`${getApiBase()}/api/file?path=${encodeURIComponent(filePath)}`}
                                        download={displayFile}
                                        className="inline-flex items-center gap-2 px-4 py-2 text-sm font-medium text-white bg-blue-500 hover:bg-blue-600 rounded-lg transition-colors dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                    >
                                        <Download size={16} />
                                        Download file
                                    </a>
                                </div>
                            ) : isLoading ? (
                                <div className="flex flex-1 items-center justify-center gap-2 text-gray-300 bg-white">
                                    <Loader2 size={14} className="animate-spin opacity-50" />
                                    <span className="text-xs">Loading document...</span>
                                </div>
                            ) : error ? (
                                <div className="flex flex-1 flex-col items-center justify-center gap-2 bg-white">
                                    <p className="text-red-500 text-xs max-md:px-4 max-md:text-center">{error}</p>
                                    {dirtyRef.current && (
                                        <p className="text-gray-500 text-xs max-md:px-4 max-md:text-center">{tf('notReloaded')}</p>
                                    )}
                                    <button
                                        onClick={retryAfterError}
                                        className="text-xs text-blue-500 hover:underline"
                                    >
                                        {dirtyRef.current ? tf('backToDraft') : tf('tryAgain')}
                                    </button>
                                </div>
                            ) : (
                                <>
                                    {toolbar}
                                    {fileBanner}
                                    <div className="flex-1 min-h-0 min-w-0 flex flex-col overflow-hidden">
                                        <div className="flex-1 min-h-0 min-w-0 overflow-auto bg-[#e5e7eb] w-full scrollbar-hide">
                                            <iframe
                                                ref={attachFrame}
                                                className="w-full min-h-[297mm] border-0 block bg-[#e5e7eb]"
                                                title="Document Editor"
                                                sandbox={EDITOR_FRAME_SANDBOX}
                                                allow="microphone 'none'; camera 'none'"
                                            />
                                        </div>
                                    </div>
                                </>
                            )}
                        </div>
                    </div>
                </div>
            </div>
        );
    }

    // Overlay mode - same layout as SubAgentWindow overlay mode
    return (
        <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 backdrop-blur-sm p-4 sm:p-8 max-md:p-0">
            <div className="relative flex h-[90vh] w-full max-w-[1400px] overflow-hidden rounded-2xl bg-[#F3F4F6] shadow-2xl min-w-0 max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0">
                {/* Workflow panel (left side) - only shown if steps exist */}
                {hasWorkflow && (
                    <div className="flex w-[35%] min-w-[320px] flex-col border-r border-gray-200 bg-white">
                        <div className="flex h-14 items-center justify-between border-b border-gray-100 px-5">
                            <span className="text-sm font-semibold text-gray-700">Document Steps</span>
                        </div>

                        <div className="relative flex-1 overflow-y-auto px-5 py-6">
                            <div className="absolute bottom-6 left-7 top-6 w-px bg-gray-200" />
                            <div className="space-y-5">
                                {steps.map((step) => (
                                    <div key={step.id} className="relative pl-8">
                                        <div
                                            className={cn(
                                                'absolute left-[6px] top-2 flex h-6 w-6 items-center justify-center rounded-full border border-white shadow-sm',
                                                step.status === 'running' && 'bg-blue-100 text-blue-600',
                                                step.status === 'completed' && 'bg-emerald-100 text-emerald-600',
                                                step.status === 'pending' && 'bg-gray-100 text-gray-400'
                                            )}
                                        >
                                            {step.status === 'running' && <Loader2 size={14} className="animate-spin" />}
                                            {step.status === 'completed' && <CheckCircle2 size={14} />}
                                            {step.status === 'pending' && <Circle size={12} />}
                                        </div>

                                        <div
                                            className={cn(
                                                'rounded-xl border px-4 py-3 shadow-sm transition',
                                                step.status === 'running' && 'border-blue-200 bg-white ring-1 ring-blue-100',
                                                step.status === 'completed' && 'border-gray-100 bg-gray-50',
                                                step.status === 'pending' && 'border-gray-100 bg-white'
                                            )}
                                        >
                                            <div className="flex flex-col gap-1">
                                                <div className="text-sm font-semibold text-gray-900">{step.title}</div>
                                                {step.description && (
                                                    <div className="text-xs text-gray-500">{step.description}</div>
                                                )}
                                            </div>
                                        </div>
                                    </div>
                                ))}
                            </div>
                        </div>
                    </div>
                )}

                {/* Main content panel (right side) - same as DocumentViewer overlay */}
                <div className="flex flex-1 flex-col min-w-0 w-0 bg-[#F9FAFB] overflow-hidden">
                    {/* Header */}
                    <div className="flex h-16 items-center justify-between border-b border-gray-200 bg-white px-6 gap-2 min-w-0">
                        <div className="flex items-center gap-3 min-w-0 flex-1">
                            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-blue-500 text-white shadow-sm dark:bg-[#3a3a3a] dark:text-gray-100 dark:shadow-none">
                                <FileText size={18} />
                            </div>
                            <div className="min-w-0 flex-1 flex flex-col">
                                <div className="flex items-center gap-2 text-sm min-w-0">
                                    <span className="font-semibold text-gray-900 shrink-0">{displayFile || title}</span>
                                    <span className="text-gray-400 truncate font-mono text-xs" title={filePath || undefined}>{filePath || 'No file selected'}</span>
                                </div>
                                <div className="flex items-center gap-2 text-xs text-gray-500">
                                    <span className={cn("h-1.5 w-1.5 rounded-full shrink-0", presenceTone)} />
                                    {status ? (
                                        <span className="text-gray-500">{status}</span>
                                    ) : (
                                        <span className="uppercase">{presenceLabel}</span>
                                    )}
                                </div>
                            </div>
                        </div>
                        <div className="flex items-center gap-2 shrink-0">
                            {isBinaryDocument && (
                                <a
                                    href={`${getApiBase()}/api/file?path=${encodeURIComponent(filePath)}`}
                                    download={displayFile}
                                    className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-white bg-blue-500 hover:bg-blue-600 rounded-lg transition-colors dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                >
                                    <Download size={14} />
                                    Download
                                </a>
                            )}
                            <button
                                onClick={handleRequestClose}
                                className="rounded-full p-2 text-gray-400 transition hover:bg-gray-100 hover:text-gray-600"
                                aria-label="Close"
                            >
                                <X size={16} />
                            </button>
                        </div>
                    </div>

                    {/* Content area – no padding, editor fills all space */}
                    <div className="flex-1 min-h-0 overflow-hidden flex flex-col">
                        {isBinaryDocument ? (
                            <div className="flex flex-1 flex-col items-center justify-center gap-4 p-8 text-center bg-white">
                                <FileText size={56} className="text-gray-300" />
                                <p className="text-sm text-gray-600 max-w-md">
                                    PDF files cannot be edited here.
                                </p>
                                <p className="text-xs text-gray-500">
                                    Word (.docx), PowerPoint (.pptx), and HTML (.html, .htm) are loaded and edited as HTML in the editor.
                                </p>
                                <p className="font-mono text-xs text-gray-400 break-all px-2">{filePath}</p>
                                <a
                                    href={`${getApiBase()}/api/file?path=${encodeURIComponent(filePath)}`}
                                    download={displayFile}
                                    className="inline-flex items-center gap-2 px-5 py-2.5 text-sm font-medium text-white bg-blue-500 hover:bg-blue-600 rounded-lg transition-colors dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                >
                                    <Download size={18} />
                                    Download file
                                </a>
                            </div>
                        ) : isLoading ? (
                            <div className="flex flex-1 items-center justify-center gap-2 text-gray-300 bg-white">
                                <Loader2 size={28} className="animate-spin opacity-50" />
                                <span className="text-xs">Loading document...</span>
                            </div>
                        ) : error ? (
                            <div className="flex flex-1 flex-col items-center justify-center gap-2 bg-white">
                                <p className="text-red-500 text-sm max-md:px-4 max-md:text-center">{error}</p>
                                {dirtyRef.current && (
                                    <p className="text-gray-500 text-sm max-md:px-4 max-md:text-center">{tf('notReloaded')}</p>
                                )}
                                <button
                                    onClick={retryAfterError}
                                    className="text-sm text-blue-500 hover:underline"
                                >
                                    {dirtyRef.current ? tf('backToDraft') : tf('tryAgain')}
                                </button>
                            </div>
                        ) : (
                            <>
                                {toolbar}
                                {fileBanner}
                                <div className="flex-1 min-h-0 min-w-0 flex flex-col overflow-hidden">
                                    <div className="flex-1 min-h-0 min-w-0 overflow-auto bg-[#e5e7eb] w-full scrollbar-hide">
                                        <iframe
                                            ref={attachFrame}
                                            className="w-full min-h-[297mm] border-0 block bg-[#e5e7eb]"
                                            title="Document Editor"
                                            sandbox={EDITOR_FRAME_SANDBOX}
                                            allow="microphone 'none'; camera 'none'"
                                        />
                                    </div>
                                </div>
                            </>
                        )}
                    </div>
                </div>
            </div>
        </div>
    );
}
