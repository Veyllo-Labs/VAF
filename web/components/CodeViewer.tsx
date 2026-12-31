'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

import React, { useState, useEffect, useRef, useCallback } from 'react';
import MonacoEditor from '@/components/MonacoEditor';
import { Markdown } from '@/components/Markdown';
import { useTranslations } from 'next-intl';
import { useEditShortcuts } from '@/hooks/useEditShortcuts';
import type { editor as monacoEditor } from 'monaco-editor';
import EditorFileBanner from '@/components/EditorFileBanner';
import { fileLoadFailure, saveEditorFile, type FileLoadFailure, type SaveConflict } from '@/lib/editorFile';

// Dark-theme markdown preview (inline styles so no tailwind-typography dependency). Images load
// only from this server's file lane (web/lib/markdownImages.ts), so the img style sees only those.
function MarkdownPreview({ source }: { source: string }) {
  return (
    <div className="h-full overflow-auto px-6 py-5 text-[13.5px] leading-relaxed text-gray-200">
      <Markdown
        components={{
          h1: (p) => <h1 className="text-2xl font-bold text-white mt-5 mb-3 first:mt-0" {...p} />,
          h2: (p) => <h2 className="text-xl font-semibold text-white mt-5 mb-2.5 border-b border-[#3e3e3e] pb-1" {...p} />,
          h3: (p) => <h3 className="text-base font-semibold text-gray-100 mt-4 mb-2" {...p} />,
          p: (p) => <p className="my-2.5" {...p} />,
          ul: (p) => <ul className="list-disc pl-6 my-2.5 space-y-1" {...p} />,
          ol: (p) => <ol className="list-decimal pl-6 my-2.5 space-y-1" {...p} />,
          a: (p) => <a className="text-blue-400 underline hover:text-blue-300" target="_blank" rel="noopener noreferrer" {...p} />,
          strong: (p) => <strong className="font-semibold text-white" {...p} />,
          blockquote: (p) => <blockquote className="border-l-4 border-[#4e4e4e] pl-4 my-3 text-[#9ca3af] italic" {...p} />,
          hr: () => <hr className="my-5 border-[#3e3e3e]" />,
          code: ({ className, children, ...rest }) => {
            const inline = !String(className || '').includes('language-');
            return inline
              ? <code className="px-1.5 py-0.5 rounded bg-[#3e3e3e] text-emerald-300 font-mono text-[12.5px]" {...rest}>{children}</code>
              : <code className={`${className || ''} font-mono`} {...rest}>{children}</code>;
          },
          pre: (p) => <pre className="my-3 p-3 rounded-lg bg-[#141414] border border-[#3e3e3e] overflow-x-auto text-[12.5px]" {...p} />,
          table: (p) => <table className="my-3 border-collapse text-[12.5px]" {...p} />,
          th: (p) => <th className="border border-[#3e3e3e] px-3 py-1.5 bg-[#2d2d2d] text-left font-semibold" {...p} />,
          td: (p) => <td className="border border-[#3e3e3e] px-3 py-1.5" {...p} />,
          img: (p) => <img className="max-w-full rounded my-3" {...p} />,
        }}
      >
        {source}
      </Markdown>
    </div>
  );
}

// ── Language detection ────────────────────────────────────────────────────────
const EXT_TO_LANG: Record<string, string> = {
  py: 'python', js: 'javascript', mjs: 'javascript', cjs: 'javascript',
  ts: 'typescript', tsx: 'typescript', jsx: 'javascript',
  html: 'html', htm: 'html', css: 'css', scss: 'scss', sass: 'scss',
  json: 'json', jsonc: 'json', yaml: 'yaml', yml: 'yaml',
  md: 'markdown', mdx: 'markdown',
  sh: 'shell', bash: 'shell', zsh: 'shell', fish: 'shell',
  sql: 'sql', xml: 'xml', svg: 'xml',
  go: 'go', rs: 'rust', java: 'java',
  cpp: 'cpp', cc: 'cpp', cxx: 'cpp', c: 'c', h: 'c',
  php: 'php', rb: 'ruby', lua: 'lua', r: 'r',
  toml: 'ini', ini: 'ini', cfg: 'ini', env: 'ini',
  tf: 'hcl', dockerfile: 'dockerfile', txt: 'plaintext', csv: 'plaintext',
};

function detectLanguage(filePath: string): string {
  const name = filePath.split('/').pop()?.toLowerCase() ?? '';
  if (name === 'dockerfile') return 'dockerfile';
  const ext = name.split('.').pop() ?? '';
  return EXT_TO_LANG[ext] ?? 'plaintext';
}

// ── Code-file extensions that should open in this viewer ─────────────────────
const CODE_EXTENSIONS = new Set(Object.keys(EXT_TO_LANG));
CODE_EXTENSIONS.add('dockerfile');
// txt and csv are data/text files → route to DocumentViewer, not CodeViewer
CODE_EXTENSIONS.delete('txt');
CODE_EXTENSIONS.delete('csv');

export function isCodeFile(filePath: string): boolean {
  const name = filePath.split('/').pop()?.toLowerCase() ?? '';
  if (name === 'dockerfile') return true;
  const ext = name.split('.').pop() ?? '';
  return CODE_EXTENSIONS.has(ext);
}

// ── Plain-text / data files that should open in-app (read in this viewer) instead of
//    being downloaded — otherwise the desktop window navigates to the raw file with no way back.
const TEXT_VIEWER_EXTENSIONS = new Set(['txt', 'csv', 'tsv', 'log', 'text']);

export function isTextFile(filePath: string): boolean {
  const name = filePath.split('/').pop()?.toLowerCase() ?? '';
  const ext = name.includes('.') ? name.split('.').pop() ?? '' : '';
  return TEXT_VIEWER_EXTENSIONS.has(ext);
}

// ── Types ─────────────────────────────────────────────────────────────────────
export interface CodeViewerProps {
  isOpen: boolean;
  filePath: string;
  title?: string;
  /** Pre-loaded content — skips the server fetch (used for browser-attached files without a real path) */
  initialContent?: string;
  /** When true, polls the file every 2 s and shows a LIVE badge */
  liveRefresh?: boolean;
  onClose: () => void;
  /** Called whenever the displayed content changes (used to give the agent context) */
  onContentLoad?: (content: string) => void;
  /** "Keep mine as a copy" saved the edit copy: show and edit that file from now on. */
  onRetarget?: (path: string) => void;
  /** Whether the text holds unsaved changes, so the page never closes it over them. */
  onDirtyChange?: (dirty: boolean) => void;
}

// ── Component ─────────────────────────────────────────────────────────────────
export default function CodeViewer({ isOpen, filePath, title, initialContent, liveRefresh = false, onClose, onContentLoad, onRetarget, onDirtyChange }: CodeViewerProps) {
  const [content, setContent] = useState('');
  const [isDirty, setIsDirty] = useState(false);
  // Told on mount too, so a state left over from an earlier viewer never counts.
  const onDirtyChangeRef = useRef(onDirtyChange);
  onDirtyChangeRef.current = onDirtyChange;
  useEffect(() => { onDirtyChangeRef.current?.(isDirty); }, [isDirty]);
  // The text now, for a save that answers after the person typed on: its closure still holds
  // what it sent.
  const contentRef = useRef(content);
  useEffect(() => { contentRef.current = content; }, [content]);
  const [isSaving, setIsSaving] = useState(false);
  const [savedAt, setSavedAt] = useState<Date | null>(null);
  // Markdown opens in rendered preview by default (clean to read); toggle to raw source.
  const [mdPreview, setMdPreview] = useState(true);
  const [loadFailure, setLoadFailure] = useState<FileLoadFailure | null>(null);
  const [lastFetched, setLastFetched] = useState<Date | null>(null);
  const editorRef = useRef<monacoEditor.IStandaloneCodeEditor | null>(null);
  // What Monaco's own history can still take back; refreshed on every content change.
  const [history, setHistory] = useState({ canUndo: false, canRedo: false });
  const tc = useTranslations('common');
  const tf = useTranslations('editorFile');
  const tv = useTranslations('fileViewer');
  const ts = useTranslations('spreadsheet');
  const tw = useTranslations('wordEditor');
  const shortcuts = useEditShortcuts(tc('ctrlKey'));
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);
  // The revision the text in the editor was loaded or saved at. A save names it, so a file
  // that changed on disk meanwhile is not overwritten (web/lib/editorFile.ts); the live poll
  // notices the change while there are unsaved edits, and the banner says so.
  const revisionRef = useRef<string | null>(null);
  const [conflict, setConflict] = useState<SaveConflict | null>(null);
  // Why the last save failed, said by the banner; the text stays in the editor.
  const [saveError, setSaveError] = useState<string | null>(null);
  // Counts what was opened here: the viewer stays mounted from one file to the next.
  const openedRef = useRef(0);
  const language = detectLanguage(filePath);
  const isMarkdown = language === 'markdown';
  const fileName = filePath.split('/').pop() ?? filePath;

  // ── Fetch file from backend ─────────────────────────────────────────────────
  const fetchContent = useCallback(async (silent = false) => {
    if (!filePath) return;
    try {
      const res = await fetch(`/api/file?path=${encodeURIComponent(filePath)}`);
      if (!res.ok) { if (!silent) setLoadFailure(fileLoadFailure(res.status)); return; }
      const text = await res.text();
      const revision = res.headers.get('X-VAF-Revision');
      if (!silent || !isDirty) {
        setContent(text);
        revisionRef.current = revision;
        setConflict(null);
        setSaveError(null);
        setLastFetched(new Date());
        setLoadFailure(null);
        onContentLoad?.(text);
      } else if (revision && revisionRef.current && revision !== revisionRef.current) {
        // Changed on disk under unsaved edits: said now, not at the next save - and with the
        // revision on disk NOW, so "Overwrite" names it even after a further change.
        setConflict(prev => (prev && (prev.code !== 'conflict' || prev.currentRevision === revision))
          ? prev
          : { code: 'conflict', path: filePath, currentRevision: revision, lost: [] });
      }
    } catch {
      if (!silent) setLoadFailure(fileLoadFailure());
    }
  }, [filePath, isDirty, onContentLoad]);

  // Initial load + live polling
  useEffect(() => {
    if (!isOpen) return;
    setIsDirty(false);
    setSavedAt(null);
    setLoadFailure(null);
    // Whatever opens now is a different file or text: the previous one's revision and its
    // conflict banner do not belong to it. Content handed in directly has no revision, so
    // its save names none and is refused over a file that exists, never written over it.
    revisionRef.current = null;
    setConflict(null);
    setSaveError(null);
    setIsSaving(false);
    if (initialContent !== undefined) {
      // Content supplied directly (e.g. browser-attached file without server path)
      setContent(initialContent);
      setLastFetched(new Date());
      onContentLoad?.(initialContent);
    } else if (filePath) {
      fetchContent();
    }
    return () => { openedRef.current++; };
  }, [isOpen, filePath, initialContent]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (pollRef.current) clearInterval(pollRef.current);
    if (isOpen && liveRefresh) {
      pollRef.current = setInterval(() => fetchContent(true), 2000);
    }
    return () => { if (pollRef.current) clearInterval(pollRef.current); };
  }, [isOpen, liveRefresh, fetchContent]);

  // ── Save ────────────────────────────────────────────────────────────────────
  // Raw text, as it is in the editor: the Markdown preview is a view, never what is saved.
  const handleSave = useCallback(async (opts: { overwrite?: boolean; asCopy?: boolean } = {}) => {
    if (!filePath || isSaving || (!isDirty && !opts.asCopy && !opts.overwrite)) return;
    const opened = openedRef.current;
    setIsSaving(true);
    setSaveError(null);
    try {
      const outcome = await saveEditorFile('/api/file/save', {
        path: filePath,
        content,
        base_revision: opts.overwrite ? (conflict?.currentRevision ?? null) : revisionRef.current,
        as_copy: Boolean(opts.asCopy),
      });
      // The answer is about the file that was saved, not about one opened since: neither its
      // failure nor its revision belongs to that one.
      if (openedRef.current !== opened) return;
      if (!outcome.ok) {
        if (outcome.conflict) { setConflict(outcome.conflict); return; }
        setSaveError(outcome.error || tv('saveError'));
        return;
      }
      setConflict(null);
      if (outcome.redirected) {
        // The edits are in the copy now. The viewer follows it (a new path loads the copy
        // with its own revision); a host that cannot follow leaves them unsaved HERE, so the
        // next save is not sent against the original's revision as if it were the copy.
        if (onRetarget && outcome.path) onRetarget(outcome.path);
        return;
      }
      revisionRef.current = outcome.revision;
      // Only what this save carried is saved: text typed while it was out stays unsaved.
      const stillDirty = contentRef.current !== content;
      setIsDirty(stillDirty);
      if (!stillDirty) setSavedAt(new Date());
    } catch (err) {
      if (openedRef.current === opened) setSaveError(err instanceof Error ? err.message : String(err));
    } finally {
      if (openedRef.current === opened) setIsSaving(false);
    }
  }, [filePath, content, isDirty, isSaving, conflict, onRetarget, tv]);

  // Ctrl+S to save, Esc to close
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!isOpen) return;
      if ((e.ctrlKey || e.metaKey) && e.key === 's') {
        e.preventDefault();
        handleSave();
      } else if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [isOpen, handleSave, onClose]);

  // Undo / Redo trigger Monaco's own commands, so a click does exactly what Ctrl+Z and
  // Ctrl+Y do inside the editor; focus goes back so the next keystroke lands in the text.
  const runHistory = (action: 'undo' | 'redo') => {
    const editor = editorRef.current;
    if (!editor) return;
    editor.trigger('toolbar', action, null);
    editor.focus();
  };
  // No editor is mounted while a Markdown file shows its rendered preview.
  const editorShown = !(isMarkdown && mdPreview);

  if (!isOpen) return null;

  return (
    <div className="flex flex-col h-full w-full bg-[#1e1e1e] text-white overflow-hidden">
      {/* ── Header ─────────────────────────────────────────────────────────── */}
      <div className="flex items-center gap-2 max-md:gap-1 px-3 py-2 bg-[#2d2d2d] border-b border-[#3e3e3e] shrink-0 max-lg:pl-12">
        {/* Language icon / badge */}
        {/* Always-dark viewer shell: gray text pinned to literal hex so the folding
            dark-mode text ramp (text-gray-400/500 -> dim) cannot change it — the
            viewer must render byte-identical in light and dark. */}
        <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-[#3e3e3e] text-[#9ca3af] uppercase shrink-0 max-md:hidden">
          {language}
        </span>

        {/* Filename */}
        <span className="flex-1 text-sm font-medium text-gray-200 truncate" title={filePath}>
          {title ?? fileName}
        </span>

        {/* LIVE badge */}
        {liveRefresh && (
          <span className="flex items-center gap-1 text-[10px] font-medium text-emerald-400 shrink-0">
            <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" />
            {tv('live')}
          </span>
        )}

        {/* Saved indicator */}
        {savedAt && !isDirty && (
          <span className="text-[10px] text-emerald-400 shrink-0">{tw('saved')}</span>
        )}

        {/* Markdown preview toggle (Code / Preview) */}
        {isMarkdown && (
          <button
            onClick={() => setMdPreview((v) => !v)}
            className="touch-target flex items-center justify-center gap-1 text-xs px-2 py-1 rounded bg-[#3e3e3e] hover:bg-[#4e4e4e] transition-colors shrink-0"
            title={mdPreview ? tv('showSource') : tv('showPreview')}
            aria-label={mdPreview ? tv('source') : tv('preview')}
          >
            {mdPreview ? (
              <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>
            ) : (
              <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>
            )}
            <span className="max-md:hidden">{mdPreview ? tv('source') : tv('preview')}</span>
          </button>
        )}

        {/* Undo / Redo (hidden with the editor in the Markdown preview) */}
        {editorShown && (
          <>
            <button
              onClick={() => runHistory('undo')}
              disabled={!history.canUndo}
              className="touch-height p-1 rounded hover:bg-[#3e3e3e] text-[#9ca3af] hover:text-gray-200 disabled:opacity-40 disabled:cursor-not-allowed disabled:hover:bg-transparent disabled:hover:text-[#9ca3af] transition-colors shrink-0"
              title={tc('undoWithShortcut', { shortcut: shortcuts.undo })}
              aria-label={tc('undo')}
            >
              <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M9 14 4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 5.5 5.5a5.5 5.5 0 0 1-5.5 5.5H11"/></svg>
            </button>
            <button
              onClick={() => runHistory('redo')}
              disabled={!history.canRedo}
              className="touch-height p-1 rounded hover:bg-[#3e3e3e] text-[#9ca3af] hover:text-gray-200 disabled:opacity-40 disabled:cursor-not-allowed disabled:hover:bg-transparent disabled:hover:text-[#9ca3af] transition-colors shrink-0"
              title={tc('redoWithShortcut', { shortcut: shortcuts.redo })}
              aria-label={tc('redo')}
            >
              <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="m15 14 5-5-5-5"/><path d="M20 9H9.5A5.5 5.5 0 0 0 4 14.5A5.5 5.5 0 0 0 9.5 20H13"/></svg>
            </button>
          </>
        )}

        {/* Save button */}
        <button
          onClick={() => void handleSave()}
          disabled={!isDirty || isSaving}
          className="touch-target flex items-center justify-center gap-1 text-xs px-2 py-1 rounded bg-blue-600 hover:bg-blue-500 disabled:opacity-40 disabled:cursor-not-allowed transition-colors shrink-0 dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
          title={ts('saveTitle', { shortcut: `${tc('ctrlKey')}+S` })}
          aria-label={tc('save')}
        >
          {isSaving ? (
            <svg className="w-3 h-3 animate-spin" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><circle cx="12" cy="12" r="10" opacity=".25"/><path d="M12 2a10 10 0 0 1 10 10" /></svg>
          ) : (
            <svg className="w-3 h-3" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><polyline points="17 21 17 13 7 13 7 21"/><polyline points="7 3 7 8 15 8"/></svg>
          )}
          <span className="max-md:hidden">{tc('save')}</span>
        </button>

        {/* Download button */}
        <button
          onClick={() => {
            const blob = new Blob([content], { type: 'text/plain' });
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = fileName;
            a.click();
            URL.revokeObjectURL(url);
          }}
          disabled={!content}
          className="touch-target flex items-center justify-center gap-1 text-xs px-2 py-1 rounded bg-[#3e3e3e] hover:bg-[#4e4e4e] disabled:opacity-40 disabled:cursor-not-allowed transition-colors shrink-0"
          title={tv('downloadFile')}
          aria-label={ts('download')}
        >
          <svg className="w-3 h-3" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
          <span className="max-md:hidden">{ts('download')}</span>
        </button>

        {/* Refresh button */}
        <button
          onClick={() => fetchContent()}
          className="touch-height p-1 rounded hover:bg-[#3e3e3e] text-[#9ca3af] hover:text-gray-200 transition-colors shrink-0"
          title={tv('reloadFromDisk')}
          aria-label={tv('reloadFromDisk')}
        >
          <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>
        </button>

        {/* Close button */}
        <button
          onClick={onClose}
          className="touch-target [&>svg]:mx-auto p-1 rounded hover:bg-[#3e3e3e] text-[#9ca3af] hover:text-gray-200 transition-colors shrink-0"
          title={tc('close')}
          aria-label={tc('close')}
        >
          <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
        </button>
      </div>

      <EditorFileBanner
        info={null}
        conflict={conflict}
        saveError={saveError}
        onRetrySave={() => void handleSave()}
        onReload={() => { setIsDirty(false); setConflict(null); void fetchContent(); }}
        onSaveAsCopy={() => void handleSave({ asCopy: true })}
        onOverwrite={() => void handleSave({ overwrite: true })}
      />

      {/* ── Editor area ────────────────────────────────────────────────────── */}
      <div className="flex-1 overflow-hidden">
        {loadFailure ? (
          <div className="flex flex-col items-center justify-center h-full gap-3 text-[#9ca3af]">
            <svg className="w-8 h-8 text-red-400" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>
            <p className="text-sm">{loadFailure === 'loadFailedTitle' ? tf(loadFailure) : ts(loadFailure)}</p>
            <button onClick={() => fetchContent()} className="touch-target text-xs px-3 py-1.5 rounded bg-[#3e3e3e] hover:bg-[#4e4e4e] transition-colors">{tf('tryAgain')}</button>
          </div>
        ) : isMarkdown && mdPreview ? (
          <MarkdownPreview source={content} />
        ) : (
          <MonacoEditor
            height="100%"
            language={language}
            value={content}
            theme="vs-dark"
            onChange={(val) => {
              setContent(val ?? '');
              setIsDirty(true);
              setSavedAt(null);
            }}
            onMount={(editor) => {
              editorRef.current = editor;
              const syncHistory = () => {
                const model = editor.getModel();
                setHistory({ canUndo: !!model?.canUndo(), canRedo: !!model?.canRedo() });
              };
              syncHistory();
              editor.onDidChangeModelContent(syncHistory);
            }}
            options={{
              fontSize: 13,
              fontFamily: "'JetBrains Mono', 'Fira Code', 'Cascadia Code', monospace",
              minimap: { enabled: false },
              scrollBeyondLastLine: false,
              wordWrap: 'on',
              lineNumbers: 'on',
              renderWhitespace: 'selection',
              tabSize: 2,
              automaticLayout: true,
              padding: { top: 8, bottom: 8 },
            }}
          />
        )}
      </div>

      {/* ── Footer ─────────────────────────────────────────────────────────── */}
      <div className="flex items-center gap-2 px-3 py-1 bg-[#2d2d2d] border-t border-[#3e3e3e] text-[10px] text-[#6b7280] shrink-0">
        <span className="flex-1 truncate font-mono">{filePath}</span>
        {lastFetched && (
          <span>{tv('updatedAt', { time: lastFetched.toLocaleTimeString() })}</span>
        )}
        {isDirty && <span className="text-yellow-400">● {ts('unsaved')}</span>}
      </div>
    </div>
  );
}
