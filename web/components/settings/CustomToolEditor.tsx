'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/**
 * CustomToolEditor
 * ================
 * Modal panel that lets an admin create or edit a custom Python tool.
 *
 * Modes:
 *   - Create (toolName === null):  blank/template code, editable name field.
 *   - Edit   (toolName !== null):  pre-filled code from backend, name is read-only.
 *
 * The component is intentionally self-contained:
 *   - It renders inside a full-screen overlay (z-[80]) so it stacks above the
 *     Tools modal (z-[60]) and the CodeViewer (z-[70]).
 *   - It does NOT handle WS communication itself: it calls onSave() /
 *     onDelete() callbacks and lets the parent (SettingsModal) drive the WS.
 *
 * Permissions flow:
 *   - Only admins ever see this component (SettingsModal only renders it when
 *     currentUser?.role === "admin").
 *   - The "share with" user picker receives the full user list from the parent;
 *     the parent fetches it via the get_custom_tool_users WS message.
 */

import MonacoEditor from '@/components/MonacoEditor';
import React, { useEffect, useRef, useState } from 'react';
import { useDialogFocus } from '@/hooks/useDialogFocus';
import { useTranslations } from 'next-intl';
import { useEditShortcuts } from '@/hooks/useEditShortcuts';
import { AlertCircle, ChevronDown, ChevronUp, Loader2, Redo2, Save, Trash2, Undo2, Users, X } from 'lucide-react';
import type { editor as monacoEditor } from 'monaco-editor';

import UserVisibilityPicker from './UserVisibilityPicker';

// ─── Types ───────────────────────────────────────────────────────────────────

export interface CustomToolUser {
  id: string;
  username: string;
  user_scope_id: string;
  role: string;
}

export interface CustomToolEditorProps {
  /** null → create mode; string → edit mode for this tool name */
  toolName: string | null;
  /** Pre-filled code (edit mode) or undefined (create mode → template used) */
  initialCode?: string;
  /** Current shared_with value (edit mode) */
  initialSharedWith?: string[];
  /** Full list of non-admin users for the share picker */
  users: CustomToolUser[];
  /** Called when the admin clicks Save */
  onSave: (params: {
    name: string;
    code: string;
    sharedWith: string[];
  }) => void;
  /** Called when the admin confirms deletion (edit mode only) */
  onDelete?: (name: string) => void;
  /** Close without saving */
  onClose: () => void;
  /** Whether the backend is processing a previous save/delete */
  isSaving?: boolean;
  /** Error message from the backend (e.g. "no BaseTool subclass found") */
  backendError?: string | null;
}

import { TOOL_BUNDLE_ORDER } from '@/lib/toolBundles';

// ─── Bundle declaration inside the code ──────────────────────────────────────
// The picker edits the ONE line in the source rather than keeping a second
// value beside it: the code is what actually gets loaded, so a picker that
// disagreed with it would be lying. Whatever is chosen here, the loader moves
// it into the reserved custom namespace ("github" -> "custom_github"), so a
// user tool never lands inside a bundle of tools that ship with VAF.
const CATEGORY_RE = /^([ \t]*)category\s*=\s*["'][^"']*["'].*$/m;

function readCategory(source: string): string {
  const match = source.match(/^[ \t]*category\s*=\s*["']([^"']*)["']/m);
  return match ? match[1] : 'general';
}

function writeCategory(source: string, rawKey: string): string {
  // An empty field means "no bundle"; the loader turns "general" into the plain
  // "custom" bundle, so the tool is still listed, just not beside a built-in one.
  const key = rawKey || 'general';
  if (CATEGORY_RE.test(source)) {
    return source.replace(CATEGORY_RE, (_m, indent) => `${indent}category    = "${key}"`);
  }
  // No declaration yet: put it directly under `description`, where the rest of
  // the contract lives.
  const afterDescription = /^([ \t]*)description\s*=.*$/m;
  if (afterDescription.test(source)) {
    return source.replace(afterDescription, (line, indent) => `${line}\n${indent}category    = "${key}"`);
  }
  return source;
}

// ─── Default template injected in create mode ────────────────────────────────
// Deliberate: the template stays English in every interface language. It is Python source
// the author edits, and its `description` is read by the model like every tool description.

const TOOL_TEMPLATE = `from vaf.tools.base import BaseTool


class MyCustomTool(BaseTool):
    name        = "my_custom_tool"   # snake_case, must match the file name
    description = "Describe what this tool does for the agent."

    # Declarative contract: set these on every tool
    permission_level  = "read"   # "read" | "write" | "dangerous" | "system"
    side_effect_class = "none"   # "none" | "reversible" | "irreversible"
    channel_restrictions = ()    # ("channel",) blocks the tool on every chat channel
    category    = "general"      # bundle it appears under; yours always land in "Custom …"

    # Optional: 1 to 3 concrete examples shown to the agent (provider-agnostic)
    input_examples = [
        {"input": "example value"},
    ]

    parameters = {
        "type": "object",
        "properties": {
            "input": {
                "type": "string",
                "description": "The input text to process.",
            }
        },
        "required": ["input"],
    }

    def run(self, **kwargs) -> str:
        input_text = kwargs.get("input", "")
        # TODO: implement your tool logic here
        return f"Processed: {input_text}"
`;

// ─── Name validation (mirrors backend: ^[a-z][a-z0-9_]*$) ───────────────────

function isValidToolName(name: string): boolean {
  return /^[a-z][a-z0-9_]*$/.test(name);
}

// ─── Component ───────────────────────────────────────────────────────────────

export default function CustomToolEditor({
  toolName,
  initialCode,
  initialSharedWith,
  users,
  onSave,
  onDelete,
  onClose,
  isSaving = false,
  backendError = null,
}: CustomToolEditorProps) {
  const isEditMode = toolName !== null;

  // ── Local state ──────────────────────────────────────────────────────────
  const [name, setName]             = useState(toolName ?? '');
  const [code, setCode]             = useState(initialCode ?? TOOL_TEMPLATE);
  const [sharedWith, setSharedWith] = useState<string[]>(
    initialSharedWith ?? ['*']
  );
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false);
  const [showSharePanel, setShowSharePanel]       = useState(false);
  const nameInputRef = useRef<HTMLInputElement>(null);
  const editorRef = useRef<monacoEditor.IStandaloneCodeEditor | null>(null);
  // What Monaco's own history can still take back; refreshed on every content change.
  const [history, setHistory] = useState({ canUndo: false, canRedo: false });
  const tc = useTranslations('common');
  const tTools = useTranslations('modals.tools');
  const tEditor = useTranslations('modals.tools.editor');
  const shortcuts = useEditShortcuts(tc('ctrlKey'));
  // Undo / Redo trigger Monaco's own commands, so a click does exactly what Ctrl+Z and
  // Ctrl+Y do inside the editor; focus goes back so the next keystroke lands in the code.
  const runHistory = (action: 'undo' | 'redo') => {
    const editor = editorRef.current;
    if (!editor) return;
    editor.trigger('toolbar', action, null);
    editor.focus();
  };

  // The dialog registers before the name field takes focus, so what opened it is the place
  // focus goes back to (the primitive also copes with the other order).
  const dialogRef = useRef<HTMLDivElement>(null);
  useDialogFocus(dialogRef, true);
  // Focus the name field on mount in create mode
  useEffect(() => {
    if (!isEditMode) nameInputRef.current?.focus();
  }, [isEditMode]);

  // ── Sharing helpers ──────────────────────────────────────────────────────
  // ── Derived validation ───────────────────────────────────────────────────
  const nameError =
    name.length > 0 && !isValidToolName(name)
      ? tEditor('nameInvalid')
      : null;
  const canSave = isValidToolName(name) && code.trim().length > 0 && !isSaving;

  // ── Save handler ─────────────────────────────────────────────────────────
  function handleSave() {
    if (!canSave) return;
    onSave({ name, code, sharedWith });
  }

  // ── UI ───────────────────────────────────────────────────────────────────
  return (
    <div
      ref={dialogRef}
      role="dialog"
      aria-labelledby="custom-tool-editor-title"
      aria-modal="true"
      tabIndex={-1}
      className="fixed inset-0 z-[80] flex items-center justify-center p-4 max-md:p-0 focus:outline-none"
      onClick={onClose}
    >
      {/* Backdrop */}
      <div className="absolute inset-0 bg-black/60 backdrop-blur-sm" />

      {/* Panel */}
      <div
        className="relative bg-[#1e1e1e] w-full max-w-5xl h-[90vh] rounded-2xl shadow-2xl flex flex-col animate-in fade-in zoom-in-95 duration-200 overflow-hidden max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0"
        onClick={e => e.stopPropagation()}
      >
        {/* ── Header ─────────────────────────────────────────────────────── */}
        <div className="h-16 border-b border-white/10 flex items-center justify-between px-6 shrink-0 max-md:px-4 max-md:gap-3">
          <h2 id="custom-tool-editor-title" className="text-lg font-bold text-white max-md:min-w-0 max-md:truncate" title={toolName ?? undefined}>
            {isEditMode ? tTools('editorEditTitle', { name: toolName ?? '' }) : tTools('editorCreateTitle')}
          </h2>
          <button
            onClick={onClose}
            aria-label={tc('close')}
            className="p-2 text-gray-400 hover:text-white rounded-full hover:bg-white/10 transition-colors max-md:shrink-0"
          >
            <X size={20} />
          </button>
        </div>

        {/* ── Body (name + editor + sidebar) ─────────────────────────────── */}
        <div className="flex flex-1 overflow-hidden max-md:flex-col max-md:overflow-y-auto">
          {/* Left: name input + Monaco editor */}
          <div className="flex flex-1 flex-col overflow-hidden max-md:min-h-min">
            {/* Tool name (create mode only: in edit mode the name is fixed) */}
            {!isEditMode && (
              <div className="px-4 pt-3 pb-2 border-b border-white/10 shrink-0">
                <label className="block text-xs text-gray-400 mb-1">
                  {tEditor('toolName')}<span className="text-gray-500 ml-1">{tEditor('toolNameHint')}</span>
                </label>
                <input
                  ref={nameInputRef}
                  type="text"
                  value={name}
                  onChange={e => setName(e.target.value.toLowerCase().replace(/\s+/g, '_'))}
                  placeholder="my_custom_tool"
                  className={`w-full bg-[#2d2d2d] text-white text-sm px-3 py-2 rounded-lg border
                    focus:outline-none focus:ring-1 transition-colors font-mono
                    ${nameError
                      ? 'border-red-500 focus:ring-red-500'
                      : 'border-white/20 focus:ring-blue-500'}`}
                />
                {nameError && (
                  <p className="mt-1 text-xs text-red-400 flex items-center gap-1">
                    <AlertCircle size={12} /> {nameError}
                  </p>
                )}
              </div>
            )}

            {/* Bundle. A free text field with suggestions, not a dropdown: the
                vocabulary is open at runtime, so a tool may name a bundle that
                does not exist yet. A closed list would claim otherwise and would
                take away the one thing the open vocabulary is FOR. Writes the
                declaration into the code, so the source stays the single truth
                about the tool. */}
            <div className="px-4 pt-3 pb-2 border-b border-white/10 shrink-0">
              <label className="block text-xs text-gray-400 mb-1">
                {tEditor('bundle')}<span className="text-gray-500 ml-1">{tEditor('bundleHint')}</span>
              </label>
              <input
                type="text"
                list="vaf-tool-bundles"
                value={readCategory(code) === 'general' ? '' : readCategory(code)}
                onChange={e => setCode(writeCategory(
                  code,
                  e.target.value.toLowerCase().replace(/\s+/g, '_').replace(/[^a-z0-9_]/g, ''),
                ))}
                placeholder={tEditor('bundlePlaceholder', { group: tTools('groups.custom') })}
                className="w-full bg-[#2d2d2d] text-white text-sm px-3 py-2 rounded-lg border
                  border-white/20 focus:outline-none focus:ring-1 focus:ring-blue-500
                  transition-colors font-mono"
              />
              <datalist id="vaf-tool-bundles">
                {TOOL_BUNDLE_ORDER.filter(k => k !== 'custom' && k !== 'general').map(key => (
                  <option key={key} value={key} />
                ))}
              </datalist>
            </div>

            {/* Undo / Redo over Monaco's history, in the same place the file viewer has them */}
            <div className="flex items-center justify-end gap-1 px-2 py-1 border-b border-white/10 shrink-0">
              <button
                type="button"
                onClick={() => runHistory('undo')}
                disabled={!history.canUndo}
                className="p-1.5 rounded text-gray-400 hover:text-white hover:bg-white/10 disabled:opacity-40 disabled:cursor-not-allowed disabled:hover:bg-transparent disabled:hover:text-gray-400 transition-colors"
                title={tc('undoWithShortcut', { shortcut: shortcuts.undo })}
                aria-label={tc('undo')}
              >
                <Undo2 size={15} />
              </button>
              <button
                type="button"
                onClick={() => runHistory('redo')}
                disabled={!history.canRedo}
                className="p-1.5 rounded text-gray-400 hover:text-white hover:bg-white/10 disabled:opacity-40 disabled:cursor-not-allowed disabled:hover:bg-transparent disabled:hover:text-gray-400 transition-colors"
                title={tc('redoWithShortcut', { shortcut: shortcuts.redo })}
                aria-label={tc('redo')}
              >
                <Redo2 size={15} />
              </button>
            </div>

            {/* Monaco code editor. Below md the code keeps a floor on a short (landscape) screen and
                the stacked body scrolls instead; size containment keeps the editor's own pixel
                height out of the column's min-content, so the floor is the only minimum. */}
            <div className="flex-1 overflow-hidden max-md:min-h-[10rem] max-md:[contain:size]">
              <MonacoEditor
                height="100%"
                language="python"
                theme="vs-dark"
                value={code}
                onChange={v => setCode(v ?? '')}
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
                  minimap: { enabled: false },
                  scrollBeyondLastLine: false,
                  wordWrap: 'on',
                  tabSize: 4,
                  insertSpaces: true,
                  lineNumbers: 'on',
                  renderLineHighlight: 'line',
                  automaticLayout: true,
                }}
              />
            </div>
          </div>

          {/* Right sidebar: sharing controls */}
          <div className="w-64 border-l border-white/10 flex flex-col shrink-0 overflow-y-auto bg-[#252526] max-md:w-full max-md:max-h-[38vh] max-md:border-l-0 max-md:border-t">
            {/* Share panel toggle */}
            <button
              className="flex items-center justify-between px-4 py-3 text-sm font-medium text-gray-300 hover:text-white hover:bg-white/5 transition-colors border-b border-white/10"
              onClick={() => setShowSharePanel(p => !p)}
            >
              <span className="flex items-center gap-2">
                <Users size={15} /> {tEditor('visibility')}
              </span>
              {showSharePanel ? <ChevronUp size={15} /> : <ChevronDown size={15} />}
            </button>

            {showSharePanel && (
              <div className="px-4 py-3">
                {/* Same picker the skill editor uses - the per-user list moved into a popup so
                    this sidebar keeps its width with any number of accounts. The sidebar is
                    vs-dark chrome in both themes, so the picker is told it sits on a dark surface. */}
                <UserVisibilityPicker
                  value={sharedWith}
                  onChange={setSharedWith}
                  users={users}
                  accent="accent-blue-500 dark:accent-[#d9d9d9]"
                  surface="dark"
                />
              </div>
            )}

            {/* Spacer */}
            <div className="flex-1" />

            {/* Delete button (edit mode only) */}
            {isEditMode && onDelete && (
              <div className="px-4 pb-3 pt-2 border-t border-white/10">
                {showDeleteConfirm ? (
                  <div className="space-y-2">
                    <p className="text-xs text-red-400">
                      {tEditor.rich('deleteConfirm', { name: toolName ?? '', tool: (chunks) => <strong>{chunks}</strong> })}
                    </p>
                    <div className="flex gap-2">
                      <button
                        onClick={() => onDelete(toolName!)}
                        disabled={isSaving}
                        className="flex-1 py-1.5 text-xs rounded-lg bg-red-600 hover:bg-red-700 text-white disabled:opacity-50 transition-colors"
                      >
                        {isSaving ? tEditor('deleting') : tEditor('delete')}
                      </button>
                      <button
                        onClick={() => setShowDeleteConfirm(false)}
                        className="flex-1 py-1.5 text-xs rounded-lg bg-white/10 hover:bg-white/20 text-gray-300 transition-colors"
                      >
                        {tc('cancel')}
                      </button>
                    </div>
                  </div>
                ) : (
                  <button
                    onClick={() => setShowDeleteConfirm(true)}
                    className="w-full flex items-center justify-center gap-1.5 py-1.5 text-xs rounded-lg text-red-400 hover:text-red-300 hover:bg-red-500/10 transition-colors"
                  >
                    <Trash2 size={13} /> {tEditor('deleteTool')}
                  </button>
                )}
              </div>
            )}
          </div>
        </div>

        {/* ── Footer ─────────────────────────────────────────────────────── */}
        {/* Below md the footer wraps: a backend error takes a row of its own above the buttons,
            which the longer translated labels left a 66 px column on a 390 px screen. Without an
            error the column is gone and the footer keeps its 56 px. */}
        <div className="h-14 border-t border-white/10 flex items-center justify-between px-6 shrink-0 bg-[#1e1e1e] max-md:h-auto max-md:min-h-14 max-md:flex-wrap max-md:gap-y-2 max-md:py-2 max-md:px-4">
          {/* Backend error message */}
          <div className="flex-1 mr-4 max-md:mr-0 max-md:basis-full max-md:empty:hidden">
            {backendError && (
              <p className="text-xs text-red-400 flex items-center gap-1">
                <AlertCircle size={12} />
                {backendError}
              </p>
            )}
          </div>

          {/* Action buttons */}
          <div className="flex items-center gap-2 max-md:ml-auto">
            <button
              onClick={onClose}
              className="px-4 py-2 text-sm text-gray-400 hover:text-white hover:bg-white/10 rounded-lg transition-colors"
            >
              {tc('cancel')}
            </button>
            <button
              onClick={handleSave}
              disabled={!canSave}
              className="flex items-center gap-2 px-5 py-2 text-sm font-medium rounded-lg bg-blue-600 hover:bg-blue-500 text-white disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
            >
              {isSaving
                ? <><Loader2 size={14} className="animate-spin" /> {tc('saving')}</>
                : <><Save size={14} /> {isEditMode ? tc('saveChanges') : tTools('editorCreateTitle')}</>
              }
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
