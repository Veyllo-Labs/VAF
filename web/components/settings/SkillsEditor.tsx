'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

import React, { useState, useCallback, useEffect, useRef } from 'react';
import { useTranslations } from 'next-intl';
import { useDialogFocus } from '@/hooks/useDialogFocus';
import { X, Trash2, AlertCircle, Loader2, Sparkles, Upload } from 'lucide-react';

import UserVisibilityPicker from './UserVisibilityPicker';

// ─── Types ───────────────────────────────────────────────────────────────────

export interface SkillSaveData {
  skill_id: string;
  name: string;
  description: string;
  /** The Markdown instruction body (without the YAML frontmatter). */
  body: string;
  /** Admin override to install despite a HIGH-risk security-scan finding. */
  override?: boolean;
  /** Who may see and use this skill: ['*'] everyone, [] admin only, [scope ids] those users.
   *  It also decides whose file tools may open the skill's bundled files (the per-user read
   *  jail admits only visible skill folders - see docs/security/USER_ISOLATION.md). */
  shared_with?: string[];
}

export interface SkillEditorUser {
  id: string;
  username: string;
  user_scope_id: string;
  role: string;
}

export interface SkillsEditorProps {
  /** null = create mode; string = edit mode (the skill ID) */
  skillId: string | null;
  initialData?: {
    name?: string;
    description?: string;
    /** Raw SKILL.md text (edit mode). Only the body is taken from it;
     *  name/description arrive pre-parsed from the backend's YAML parser. */
    source?: string;
    /** Current shared_with (edit mode); undefined in create mode -> defaults to everyone. */
    shared_with?: string[];
  };
  /** Non-admin users for the visibility picker. Fetched lazily when the editor opens. */
  users?: SkillEditorUser[];
  /** Ships with VAF: saving stores an edited copy in the install's skills folder that
   *  replaces the shipped version for every account; there is no folder to delete, so the
   *  delete button is not offered (a user-dir OVERRIDE lists as builtin=false and deleting
   *  it returns the shipped version). */
  builtin?: boolean;
  onSave: (data: SkillSaveData) => void;
  onDelete?: (id: string) => void;
  /** Upload a folder bundle as a .zip (create mode only). */
  onUploadZip?: (filename: string, base64: string, override: boolean) => void;
  onClose: () => void;
  isSaving?: boolean;
  backendError?: string | null;
  /** The refusal came from the security scan (code `blocked`): only then is the override offered. */
  scanBlocked?: boolean;
}

// ─── Helpers ─────────────────────────────────────────────────────────────────

/** Convert "My Cool Skill" → "my_cool_skill" (matches backend derive_skill_id). */
function nameToId(name: string): string {
  const slug = name
    .toLowerCase()
    .replace(/[^a-z0-9\s-]/g, '')
    .trim()
    .replace(/[\s-]+/g, '_')
    .replace(/_+/g, '_')
    .replace(/^_|_$/g, '');
  return slug || 'my_skill';
}

/** Strip the YAML frontmatter and return the Markdown body. Name and description
 *  are deliberately NOT parsed here: the backend sends them pre-parsed by a real
 *  YAML parser, and a line regex cannot read block scalars (`description: >-`),
 *  so a client-side parse would show `>-` and clobber the description on save. */
function skillMdBody(src: string): string {
  const m = src.match(/^---[ \t]*\r?\n[\s\S]*?\r?\n---[ \t]*\r?\n?([\s\S]*)$/);
  if (!m) return src;
  return (m[1] ?? '').replace(/^\n+/, '');
}

// ─── Component ───────────────────────────────────────────────────────────────

export default function SkillsEditor({
  skillId,
  initialData,
  users = [],
  builtin = false,
  onSave,
  onDelete,
  onUploadZip,
  onClose,
  isSaving = false,
  backendError = null,
  scanBlocked = false,
}: SkillsEditorProps) {
  const isEdit = skillId !== null;
  const tSkills = useTranslations('modals.skills');
  const tEditor = useTranslations('modals.skills.editor');
  const tCommon = useTranslations('common');
  const dialogRef = useRef<HTMLDivElement>(null);
  useDialogFocus(dialogRef, true);

  const [name, setName] = useState(initialData?.name ?? '');
  const [sId, setSId] = useState(isEdit ? skillId : nameToId(initialData?.name ?? ''));
  const [idEdited, setIdEdited] = useState(false);
  const [description, setDescription] = useState(initialData?.description ?? '');
  const [body, setBody] = useState(initialData?.source ? skillMdBody(initialData.source) : '');
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);
  const [override, setOverride] = useState(false);
  // The override is offered only while the last refusal is the scan's; once another answer
  // hides the checkbox, a tick nobody can see any more must not ride along on the next save
  // or upload.
  useEffect(() => {
    if (!scanBlocked) setOverride(false);
  }, [scanBlocked]);
  const [lastUpload, setLastUpload] = useState<{ filename: string; base64: string } | null>(null);
  // Visibility - the three states live in the shared UserVisibilityPicker, so a skill and a
  // custom tool are shared the same way and stay that way. A NEW skill starts as everyone,
  // matching the manifest default (shared_with: ["*"]).
  const [sharedWith, setSharedWith] = useState<string[]>(initialData?.shared_with ?? ['*']);

  // Auto-generate ID from name (create mode only, until the user edits ID).
  useEffect(() => {
    if (!isEdit && !idEdited) setSId(nameToId(name));
  }, [name, isEdit, idEdited]);

  const handleSave = () => {
    setLocalError(null);
    const finalId = isEdit ? skillId! : sId;
    if (!name.trim()) {
      setLocalError(tEditor('nameRequired'));
      return;
    }
    if (!description.trim()) {
      setLocalError(tEditor('descriptionRequired'));
      return;
    }
    if (!isEdit && !/^[a-z][a-z0-9_]*$/.test(finalId)) {
      setLocalError(tEditor('idInvalid'));
      return;
    }
    onSave({ skill_id: finalId, name: name.trim(), description: description.trim(), body, override,
             shared_with: sharedWith });
  };

  const handleZip = useCallback((file: File) => {
    setLocalError(null);
    const reader = new FileReader();
    reader.onload = () => {
      const res = reader.result as string;
      const base64 = res.includes(',') ? res.split(',')[1] : res;
      setLastUpload({ filename: file.name, base64 });
      onUploadZip?.(file.name, base64, override);
    };
    reader.onerror = () => setLocalError(tEditor('zipReadFailed'));
    reader.readAsDataURL(file);
  }, [onUploadZip, override, tEditor]);

  // ─── render ─────────────────────────────────────────────────────────────────
  return (
    <div ref={dialogRef} role="dialog" aria-labelledby="skills-editor-title" aria-modal="true" tabIndex={-1} className="fixed inset-0 z-[80] flex items-center justify-center p-4 max-md:p-0 focus:outline-none">
      <div className="absolute inset-0 bg-black/50 backdrop-blur-sm" onClick={onClose} />

      <div
        className="relative bg-white w-full max-w-2xl max-h-[90vh] rounded-2xl shadow-2xl border border-gray-200 flex flex-col animate-in fade-in zoom-in-95 duration-200 overflow-hidden max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0"
        onClick={e => e.stopPropagation()}
      >
        {/* ── Header ── */}
        <div className="h-16 border-b border-gray-100 flex items-center justify-between px-6 shrink-0">
          <div className="flex items-center gap-3">
            <div className="w-8 h-8 rounded-lg bg-emerald-100 text-emerald-600 flex items-center justify-center">
              <Sparkles size={16} />
            </div>
            <h2 id="skills-editor-title" className="text-lg font-semibold text-gray-800">
              {isEdit ? tSkills('editorEditTitle', { name: name || skillId || '' }) : tSkills('editorCreateTitle')}
            </h2>
          </div>
          <button onClick={onClose} aria-label={tCommon('close')} className="p-2 text-gray-400 hover:text-gray-600 rounded-full hover:bg-gray-100 transition-colors">
            <X size={20} />
          </button>
        </div>

        {/* ── Scrollable body ── */}
        <div className="flex-1 overflow-y-auto p-6 space-y-5">

          {/* Upload bundle (create only) */}
          {!isEdit && onUploadZip && (
            <div className="flex items-center justify-between gap-3 p-3 bg-emerald-50/60 border border-emerald-100 rounded-lg">
              <div className="text-xs text-gray-600">
                {tEditor.rich('uploadHint', { mono: (chunks) => <span className="font-mono">{chunks}</span> })}
              </div>
              <label className="shrink-0 inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium bg-white border border-emerald-200 text-emerald-700 rounded-lg hover:bg-emerald-100 cursor-pointer transition-colors">
                <Upload size={13} />
                {tEditor('uploadZip')}
                <input
                  type="file"
                  accept=".zip,application/zip"
                  className="hidden"
                  onChange={e => { const f = e.target.files?.[0]; if (f) handleZip(f); e.currentTarget.value = ''; }}
                />
              </label>
            </div>
          )}

          {/* Name + ID */}
          <div className="grid grid-cols-2 gap-4 max-md:grid-cols-1">
            <div>
              <label className="block text-xs font-medium text-gray-500 mb-1">{tEditor('name')} *</label>
              <input
                type="text"
                value={name}
                onChange={e => setName(e.target.value)}
                placeholder={tEditor('namePlaceholder')}
                className="w-full h-10 px-3 border border-gray-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-emerald-500/20 focus:border-emerald-500 transition-all"
              />
            </div>
            <div>
              <label className="block text-xs font-medium text-gray-500 mb-1">
                {tEditor('id')}{isEdit && <span className="text-gray-400 font-normal ml-1">{tEditor('readOnly')}</span>}
              </label>
              <input
                type="text"
                value={isEdit ? skillId! : sId}
                onChange={e => { if (!isEdit) { setIdEdited(true); setSId(e.target.value); } }}
                readOnly={isEdit}
                placeholder="my_skill"
                className={`w-full h-10 px-3 border border-gray-200 rounded-lg text-sm font-mono focus:outline-none focus:ring-2 focus:ring-emerald-500/20 focus:border-emerald-500 transition-all ${isEdit ? 'bg-gray-50 text-gray-400 cursor-default' : ''}`}
              />
            </div>
          </div>

          {/* Description */}
          <div>
            <label className="block text-xs font-medium text-gray-500 mb-1">
              {tEditor('description')} *<span className="text-gray-300 font-normal ml-1">{tEditor('descriptionHint')}</span>
            </label>
            <input
              type="text"
              value={description}
              onChange={e => setDescription(e.target.value)}
              placeholder={tEditor('descriptionPlaceholder')}
              className="w-full h-10 px-3 border border-gray-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-emerald-500/20 focus:border-emerald-500 transition-all"
            />
          </div>

          {/* Visibility. One shared picker for skills and custom tools - the per-user list
              lives in a popup so the editor stays the same height whether there are three
              accounts or three hundred. Visibility is not only about the list: the per-user
              read jail admits only the folders of skills a caller can see, so a skill kept
              private stays unreadable for everyone else. */}
          <div>
            <label className="block text-xs font-medium text-gray-500 mb-1">
              {tEditor('visibility')}<span className="text-gray-300 font-normal ml-1">{tEditor('visibilityHint')}</span>
            </label>
            <div className="border border-gray-200 rounded-lg p-3">
              <UserVisibilityPicker
                value={sharedWith}
                onChange={setSharedWith}
                users={users}
              />
            </div>
          </div>

          {/* Instructions body */}
          <div>
            <label className="block text-xs font-medium text-gray-500 mb-1">
              {tEditor('instructions')}<span className="text-gray-300 font-normal ml-1">{tEditor('instructionsHint')}</span>
            </label>
            <textarea
              value={body}
              onChange={e => setBody(e.target.value)}
              placeholder={tEditor('bodyPlaceholder')}
              rows={12}
              className="w-full px-3 py-2 border border-gray-200 rounded-lg text-sm font-mono resize-y focus:outline-none focus:ring-2 focus:ring-emerald-500/20 focus:border-emerald-500 transition-all"
            />
          </div>

          {/* Error display */}
          {(localError || backendError) && (
            <div className="flex items-start gap-2 p-3 bg-red-50 border border-red-200 rounded-lg text-sm text-red-700">
              <AlertCircle size={16} className="shrink-0 mt-0.5" />
              <span className="whitespace-pre-wrap">{localError || backendError}</span>
            </div>
          )}

          {/* Security-scan override: only for a refusal the scan made, never for any error */}
          {backendError && scanBlocked && (
            <div className="flex flex-col gap-2 p-3 bg-amber-50 border border-amber-200 rounded-lg">
              <label className="flex items-center gap-2 text-xs text-amber-800 cursor-pointer">
                <input type="checkbox" checked={override} onChange={e => setOverride(e.target.checked)} />
                {tEditor('overrideLabel')}
              </label>
              {lastUpload && override && (
                <button
                  type="button"
                  onClick={() => onUploadZip?.(lastUpload.filename, lastUpload.base64, true)}
                  className="self-start inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium bg-amber-600 text-white rounded-lg hover:bg-amber-700 transition-colors"
                >
                  <Upload size={13} />
                  {tEditor('reupload', { filename: lastUpload.filename })}
                </button>
              )}
            </div>
          )}
        </div>

        {/* ── Footer ── */}
        <div className="h-16 border-t border-gray-100 flex items-center justify-between px-6 shrink-0 bg-gray-50/50 max-md:h-auto max-md:min-h-16 max-md:flex-wrap max-md:gap-y-2 max-md:py-2">
          <div className="max-md:w-full max-md:empty:hidden">
            {isEdit && builtin && (
              <span className="text-[11px] text-gray-400">
                {tEditor('builtinNote')}
              </span>
            )}
            {isEdit && !builtin && onDelete && (
              showDeleteConfirm ? (
                <div className="flex items-center gap-2">
                  <span className="text-xs text-red-600">{tEditor('deleteConfirm')}</span>
                  <button
                    onClick={() => { onDelete(skillId!); }}
                    className="px-3 py-1.5 text-xs font-medium bg-red-600 text-white rounded-lg hover:bg-red-700 transition-colors"
                  >
                    {tEditor('delete')}
                  </button>
                  <button
                    onClick={() => setShowDeleteConfirm(false)}
                    className="px-3 py-1.5 text-xs font-medium text-gray-500 hover:bg-gray-100 rounded-lg transition-colors"
                  >
                    {tCommon('cancel')}
                  </button>
                </div>
              ) : (
                <button
                  onClick={() => setShowDeleteConfirm(true)}
                  className="px-3 py-1.5 text-xs font-medium text-red-500 hover:bg-red-50 rounded-lg transition-colors"
                >
                  {tEditor('deleteSkill')}
                </button>
              )
            )}
          </div>

          <div className="flex items-center gap-3 max-md:ml-auto">
            <button
              onClick={onClose}
              className="px-4 py-2 text-sm font-medium text-gray-600 hover:bg-gray-100 rounded-lg transition-colors"
            >
              {tCommon('cancel')}
            </button>
            <button
              onClick={handleSave}
              disabled={isSaving}
              className="flex items-center gap-2 px-4 py-2 text-sm font-medium bg-emerald-600 text-white rounded-lg hover:bg-emerald-700 disabled:opacity-60 disabled:cursor-not-allowed transition-colors"
            >
              {isSaving && <Loader2 size={14} className="animate-spin" />}
              {isEdit ? tCommon('saveChanges') : tSkills('editorCreateTitle')}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
