'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

import React, { useState, useCallback, useEffect, useMemo, useRef } from 'react';
import { useTranslations } from 'next-intl';
import { useDialogFocus } from '@/hooks/useDialogFocus';
import { X, Plus, Trash2, AlertCircle, Loader2, GitBranch, Upload, Download, ChevronDown } from 'lucide-react';
import { cn } from '@/lib/utils';

// ─── Types ───────────────────────────────────────────────────────────────────

export interface WorkflowStep {
  /** Unique key for React, not sent to backend */
  _id: string;
  /** Prompt / instruction for this step. Supports {variable} placeholders. */
  input: string;
  /** Tool the agent should use (e.g. "coding_agent", "web_search") */
  tool: string;
  /** Short human-readable description of what the step does */
  description: string;
}

export interface WorkflowSaveData {
  workflow_id: string;
  name: string;
  description: string;
  triggers: string[];
  steps: Array<{
    input: string;
    tool: string;
    description: string;
    output: string;
  }>;
}

export interface WorkflowCreatorProps {
  /** null = create mode; string = edit mode (the workflow ID) */
  workflowId: string | null;
  initialData?: {
    name?: string;
    description?: string;
    triggers?: string[];
    steps?: Array<{ input?: string; tool?: string; description?: string }>;
  };
  /** Full tool list from the agent: populates the tool picker */
  availableTools: Array<{ name: string; description?: string }>;
  onSave: (data: WorkflowSaveData) => void;
  onDelete?: (id: string) => void;
  onClose: () => void;
  isSaving?: boolean;
  backendError?: string | null;
}

// ─── Helpers ─────────────────────────────────────────────────────────────────

/** Convert "My Cool Workflow" → "my_cool_workflow" */
function nameToId(name: string): string {
  const slug = name
    .toLowerCase()
    .replace(/[^a-z0-9\s]/g, '')
    .trim()
    .replace(/\s+/g, '_');
  return slug || 'my_workflow';
}

/** The description stored for a step the author left without one.
 *  Deliberate: stays English in every interface language. It is written into the workflow
 *  file, which every account shares and which export and import carry between machines, and
 *  the engine prints it in its English progress lines; the interface label `stepLabel` is
 *  only what the editor draws. */
function storedStepDescription(i: number): string {
  return `Step ${i + 1}`;
}

let _uid = 0;
function uid(): string { return `s${++_uid}_${Date.now()}`; }

function emptyStep(): WorkflowStep {
  return { _id: uid(), input: '', tool: 'coding_agent', description: '' };
}

/** Tools always shown first in the picker regardless of what the backend provides */
const PINNED_TOOLS = [
  'coding_agent',
  'research_agent',
  'web_search',
  'python_sandbox',
  'read_file',
  'write_file',
  'list_files',
];

// ─── Component ───────────────────────────────────────────────────────────────

export default function WorkflowCreator({
  workflowId,
  initialData,
  availableTools,
  onSave,
  onDelete,
  onClose,
  isSaving = false,
  backendError = null,
}: WorkflowCreatorProps) {
  const isEdit = workflowId !== null;
  const tWorkflows = useTranslations('modals.workflows');
  const tEditor = useTranslations('modals.workflows.editor');
  const tCommon = useTranslations('common');
  const dialogRef = useRef<HTMLDivElement>(null);
  useDialogFocus(dialogRef, true);

  // ── form state ──────────────────────────────────────────────────────────────
  const [name, setName]               = useState(initialData?.name ?? '');
  const [wfId, setWfId]               = useState(isEdit ? workflowId : nameToId(initialData?.name ?? ''));
  const [idEdited, setIdEdited]       = useState(false);   // did user manually change ID?
  const [description, setDescription] = useState(initialData?.description ?? '');
  const [triggers, setTriggers]       = useState<string[]>(initialData?.triggers ?? []);
  const [triggerInput, setTriggerInput] = useState('');
  const [steps, setSteps] = useState<WorkflowStep[]>(() => {
    const initial = initialData?.steps;
    if (initial && initial.length > 0) {
      return initial.map(s => ({
        _id:         uid(),
        input:       s.input ?? '',
        tool:        s.tool  ?? 'coding_agent',
        description: s.description ?? '',
      }));
    }
    return [emptyStep()];
  });
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);
  // Custom tool dropdown: native <select> popups get dismissed by QtWebEngine on every page repaint
  // (this modal re-renders constantly behind the chat), so the picker is a React-state menu that stays
  // open across re-renders. Holds the _id of the step whose menu is open, or null.
  const [openToolMenu, setOpenToolMenu] = useState<string | null>(null);
  const toolMenuRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!openToolMenu) return;
    const onDown = (e: MouseEvent) => {
      if (!toolMenuRef.current?.contains(e.target as Node)) setOpenToolMenu(null);
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [openToolMenu]);

  // Auto-generate ID from name (create mode only, until user edits ID manually)
  useEffect(() => {
    if (!isEdit && !idEdited) setWfId(nameToId(name));
  }, [name, isEdit, idEdited]);

  // ── tool list ────────────────────────────────────────────────────────────────
  const toolNames = useMemo(() => {
    const backendNames = availableTools.map(t => t.name).filter(Boolean);
    const all = new Set([...PINNED_TOOLS, ...backendNames]);
    return Array.from(all).sort((a, b) => {
      // Pinned tools first
      const ai = PINNED_TOOLS.indexOf(a);
      const bi = PINNED_TOOLS.indexOf(b);
      if (ai !== -1 && bi !== -1) return ai - bi;
      if (ai !== -1) return -1;
      if (bi !== -1) return 1;
      return a.localeCompare(b);
    });
  }, [availableTools]);

  // ── triggers ─────────────────────────────────────────────────────────────────
  const addTrigger = useCallback(() => {
    const t = triggerInput.trim();
    if (t && !triggers.includes(t)) setTriggers(prev => [...prev, t]);
    setTriggerInput('');
  }, [triggerInput, triggers]);

  // ── steps ────────────────────────────────────────────────────────────────────
  const addStepAfter = (idx: number) => {
    setSteps(prev => {
      const next = [...prev];
      next.splice(idx + 1, 0, emptyStep());
      return next;
    });
  };

  const removeStep = (id: string) => {
    setSteps(prev => prev.length === 1 ? prev : prev.filter(s => s._id !== id));
  };

  const updateStep = (id: string, field: keyof WorkflowStep, value: string) => {
    setSteps(prev => prev.map(s => s._id === id ? { ...s, [field]: value } : s));
  };

  // ── save ─────────────────────────────────────────────────────────────────────
  const handleSave = () => {
    setLocalError(null);
    const finalId = isEdit ? workflowId! : wfId;

    if (!name.trim()) {
      setLocalError(tEditor('nameRequired'));
      return;
    }
    if (!isEdit && !/^[a-z][a-z0-9_]*$/.test(finalId)) {
      setLocalError(tEditor('idInvalid'));
      return;
    }
    const emptyPrompt = steps.findIndex(s => !s.input.trim());
    if (emptyPrompt !== -1) {
      setLocalError(tEditor('stepPromptRequired', { number: emptyPrompt + 1 }));
      return;
    }

    onSave({
      workflow_id: finalId,
      name:        name.trim(),
      description: description.trim(),
      triggers,
      steps: steps.map((s, i) => ({
        input:       s.input,
        tool:        s.tool,
        description: s.description.trim() || storedStepDescription(i),
        output:      `step_${i + 1}_output`,
      })),
    });
  };

  // ── import / export (interchange format = the stored WORKFLOW dict) ───────────
  const fileInputRef = useRef<HTMLInputElement>(null);

  const handleImportFile = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';            // allow re-importing the same file
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      try {
        const wf = JSON.parse(String(reader.result));
        if (!wf || typeof wf !== 'object' || !Array.isArray(wf.steps) || wf.steps.length === 0) {
          setLocalError(tEditor('invalidFile'));
          return;
        }
        setName(String(wf.name ?? '').trim());
        setDescription(String(wf.description ?? ''));
        setTriggers(Array.isArray(wf.triggers) ? wf.triggers.map(String).filter(Boolean) : []);
        setSteps(wf.steps.map((s: any) => ({
          _id:         uid(),
          input:       String(s?.input ?? s?.prompt ?? ''),
          tool:        String(s?.tool ?? 'coding_agent'),
          description: String(s?.description ?? ''),
        })));
        if (!isEdit) {
          const wid = String(wf.workflow_id ?? '').trim();
          if (wid) { setIdEdited(true); setWfId(wid); }
          else { setIdEdited(false); }   // let the name-derived id regenerate
        }
        setLocalError(null);
      } catch {
        setLocalError(tEditor('parseFailed'));
      }
    };
    reader.readAsText(file);
  };

  const handleExport = () => {
    const wf = {
      name:        name.trim() || (isEdit ? workflowId! : wfId),
      description: description.trim(),
      triggers,
      steps: steps.map((s, i) => ({
        input:       s.input,
        tool:        s.tool,
        description: s.description.trim() || storedStepDescription(i),
        output:      `step_${i + 1}_output`,
      })),
    };
    const blob = new Blob([JSON.stringify(wf, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${(isEdit ? workflowId : wfId) || 'workflow'}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  // ─── render ─────────────────────────────────────────────────────────────────
  return (
    <div ref={dialogRef} role="dialog" aria-labelledby="workflow-creator-title" aria-modal="true" tabIndex={-1} className="fixed inset-0 z-[80] flex items-center justify-center p-4 max-md:p-0 focus:outline-none">
      <div className="absolute inset-0 bg-black/50 backdrop-blur-sm" onClick={onClose} />

      <div
        className="relative bg-white w-full max-w-2xl max-h-[90vh] rounded-2xl shadow-2xl border border-gray-200 flex flex-col animate-in fade-in zoom-in-95 duration-200 overflow-hidden max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0"
        onClick={e => e.stopPropagation()}
      >
        {/* ── Header ── */}
        <div className="h-16 border-b border-gray-100 flex items-center justify-between px-6 shrink-0">
          <div className="flex items-center gap-3">
            <div className="w-8 h-8 rounded-lg bg-purple-100 text-purple-600 flex items-center justify-center">
              <GitBranch size={16} />
            </div>
            <h2 id="workflow-creator-title" className="text-lg font-semibold text-gray-800">
              {isEdit ? tWorkflows('editorEditTitle', { name: initialData?.name || workflowId || '' }) : tWorkflows('editorCreateTitle')}
            </h2>
          </div>
          <div className="flex items-center gap-1">
            <input
              ref={fileInputRef}
              type="file"
              accept="application/json,.json"
              onChange={handleImportFile}
              className="hidden"
            />
            {!isEdit && (
              <button
                onClick={() => fileInputRef.current?.click()}
                title={tEditor('importTitle')}
                className="flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium text-gray-600 hover:bg-gray-100 rounded-lg transition-colors"
              >
                <Upload size={14} /> <span className="max-md:sr-only">{tEditor('import')}</span>
              </button>
            )}
            <button
              onClick={handleExport}
              title={tEditor('exportTitle')}
              className="flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium text-gray-600 hover:bg-gray-100 rounded-lg transition-colors"
            >
              <Download size={14} /> <span className="max-md:sr-only">{tEditor('export')}</span>
            </button>
            <button onClick={onClose} aria-label={tCommon('close')} className="p-2 text-gray-400 hover:text-gray-600 rounded-full hover:bg-gray-100 transition-colors">
              <X size={20} />
            </button>
          </div>
        </div>

        {/* ── Scrollable body ── */}
        <div className="flex-1 overflow-y-auto p-6 space-y-5">

          {/* Name + ID */}
          <div className="grid grid-cols-2 gap-4 max-md:grid-cols-1">
            <div>
              <label className="block text-xs font-medium text-gray-500 mb-1">{tEditor('name')} *</label>
              <input
                type="text"
                value={name}
                onChange={e => setName(e.target.value)}
                placeholder={tEditor('namePlaceholder')}
                className="w-full h-10 px-3 border border-gray-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-purple-500/20 focus:border-purple-500 transition-all"
              />
            </div>
            <div>
              <label className="block text-xs font-medium text-gray-500 mb-1">
                {tEditor('id')}{isEdit && <span className="text-gray-400 font-normal ml-1">{tEditor('readOnly')}</span>}
              </label>
              <input
                type="text"
                value={isEdit ? workflowId! : wfId}
                onChange={e => { if (!isEdit) { setIdEdited(true); setWfId(e.target.value); } }}
                readOnly={isEdit}
                placeholder="my_workflow"
                className={`w-full h-10 px-3 border border-gray-200 rounded-lg text-sm font-mono focus:outline-none focus:ring-2 focus:ring-purple-500/20 focus:border-purple-500 transition-all ${isEdit ? 'bg-gray-50 text-gray-400 cursor-default' : ''}`}
              />
            </div>
          </div>

          {/* Description */}
          <div>
            <label className="block text-xs font-medium text-gray-500 mb-1">{tEditor('description')}</label>
            <input
              type="text"
              value={description}
              onChange={e => setDescription(e.target.value)}
              placeholder={tEditor('descriptionPlaceholder')}
              className="w-full h-10 px-3 border border-gray-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-purple-500/20 focus:border-purple-500 transition-all"
            />
          </div>

          {/* Trigger phrases */}
          <div>
            <label className="block text-xs font-medium text-gray-500 mb-1">{tEditor('triggers')}</label>
            {triggers.length > 0 && (
              <div className="flex flex-wrap gap-1.5 mb-2">
                {triggers.map(t => (
                  <span key={t} className="inline-flex items-center gap-1 px-2.5 py-1 bg-purple-50 text-purple-700 text-xs font-medium rounded-full">
                    {t}
                    <button onClick={() => setTriggers(prev => prev.filter(x => x !== t))} aria-label={tEditor('removeTrigger', { phrase: t })} className="text-purple-300 hover:text-purple-700 transition-colors">
                      <X size={10} />
                    </button>
                  </span>
                ))}
              </div>
            )}
            <div className="flex gap-2">
              <input
                type="text"
                value={triggerInput}
                onChange={e => setTriggerInput(e.target.value)}
                onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); addTrigger(); } }}
                placeholder={tEditor('triggerPlaceholder')}
                className="flex-1 h-9 px-3 border border-gray-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-purple-500/20 focus:border-purple-500 transition-all"
              />
              <button onClick={addTrigger} className="px-3 py-1.5 text-xs font-medium bg-purple-50 text-purple-700 rounded-lg hover:bg-purple-100 transition-colors">
                {tEditor('addTrigger')}
              </button>
            </div>
          </div>

          {/* Steps chain */}
          <div>
            <label className="block text-xs font-medium text-gray-500 mb-3">{tEditor('steps')}</label>

            {steps.map((step, idx) => (
              <React.Fragment key={step._id}>
                {/* Step card */}
                <div className="border border-gray-200 rounded-xl bg-white shadow-sm overflow-hidden">
                  {/* Step header bar */}
                  <div className="flex items-center justify-between px-4 py-2 bg-gray-50 border-b border-gray-100">
                    <span className="text-[11px] font-semibold text-gray-400 uppercase tracking-widest">
                      {tEditor('stepLabel', { number: idx + 1 })}
                    </span>
                    <button
                      onClick={() => removeStep(step._id)}
                      disabled={steps.length === 1}
                      aria-label={tEditor('removeStep')}
                      title={tEditor('removeStep')}
                      className="p-1 text-gray-300 hover:text-red-500 disabled:opacity-20 disabled:cursor-not-allowed transition-colors"
                    >
                      <Trash2 size={13} />
                    </button>
                  </div>

                  {/* Step body */}
                  <div className="p-4 space-y-3">
                    {/* Prompt textarea */}
                    <div>
                      <label className="block text-[11px] font-medium text-gray-400 mb-1">
                        {tEditor('prompt')}<span className="text-gray-300 font-normal ml-1">{tEditor('promptHint', { example: '{variable}' })}</span>
                      </label>
                      <textarea
                        value={step.input}
                        onChange={e => updateStep(step._id, 'input', e.target.value)}
                        placeholder={tEditor('promptPlaceholder', { number: idx + 1 })}
                        rows={3}
                        className="w-full px-3 py-2 border border-gray-200 rounded-lg text-sm resize-none focus:outline-none focus:ring-2 focus:ring-purple-500/20 focus:border-purple-500 transition-all"
                      />
                    </div>

                    {/* Tool + Description */}
                    <div className="grid grid-cols-2 gap-3 max-md:grid-cols-1">
                      <div>
                        <label className="block text-[11px] font-medium text-gray-400 mb-1">{tEditor('tool')}</label>
                        <div className="relative" ref={openToolMenu === step._id ? toolMenuRef : null}>
                          <button
                            type="button"
                            onClick={() => setOpenToolMenu(openToolMenu === step._id ? null : step._id)}
                            className="w-full h-8 px-2 border border-gray-200 rounded-lg text-sm bg-white flex items-center justify-between gap-2 focus:outline-none focus:ring-2 focus:ring-purple-500/20 focus:border-purple-500 transition-all"
                          >
                            <span className="truncate">{step.tool}</span>
                            <ChevronDown size={14} className={cn('text-gray-400 shrink-0 transition-transform', openToolMenu === step._id && 'rotate-180')} />
                          </button>
                          {openToolMenu === step._id && (
                            <div className="absolute left-0 right-0 top-full mt-1 z-20 max-h-52 overflow-y-auto bg-white border border-gray-200 rounded-lg shadow-lg py-1">
                              {toolNames.map(t => (
                                <button
                                  key={t}
                                  type="button"
                                  onClick={() => { updateStep(step._id, 'tool', t); setOpenToolMenu(null); }}
                                  className={cn('w-full text-left px-2.5 py-1.5 text-sm hover:bg-purple-50', t === step.tool ? 'bg-purple-50 font-medium text-purple-700' : 'text-gray-700')}
                                >
                                  {t}
                                </button>
                              ))}
                            </div>
                          )}
                        </div>
                      </div>
                      <div>
                        <label className="block text-[11px] font-medium text-gray-400 mb-1">{tEditor('description')}<span className="font-normal text-gray-300 ml-1">{tEditor('optional')}</span></label>
                        <input
                          type="text"
                          value={step.description}
                          onChange={e => updateStep(step._id, 'description', e.target.value)}
                          placeholder={tEditor('stepDescriptionPlaceholder')}
                          className="w-full h-8 px-2 border border-gray-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-purple-500/20 focus:border-purple-500 transition-all"
                        />
                      </div>
                    </div>
                  </div>
                </div>

                {/* Add step connector */}
                <div className="flex justify-center py-3">
                  <button
                    onClick={() => addStepAfter(idx)}
                    className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-gray-400 hover:text-purple-600 hover:bg-purple-50 rounded-full border border-dashed border-gray-200 hover:border-purple-300 transition-all"
                  >
                    <Plus size={12} />
                    {tEditor('addStep')}
                  </button>
                </div>
              </React.Fragment>
            ))}
          </div>

          {/* Error display */}
          {(localError || backendError) && (
            <div className="flex items-start gap-2 p-3 bg-red-50 border border-red-200 rounded-lg text-sm text-red-700">
              <AlertCircle size={16} className="shrink-0 mt-0.5" />
              <span>{localError || backendError}</span>
            </div>
          )}
        </div>

        {/* ── Footer ── */}
        <div className="h-16 border-t border-gray-100 flex items-center justify-between px-6 shrink-0 bg-gray-50/50 max-md:h-auto max-md:min-h-16 max-md:flex-wrap max-md:gap-y-2 max-md:py-2">
          {/* Left: delete */}
          <div className="max-md:w-full max-md:empty:hidden">
            {isEdit && onDelete && (
              showDeleteConfirm ? (
                <div className="flex items-center gap-2">
                  <span className="text-xs text-red-600">{tEditor('deleteConfirm')}</span>
                  <button
                    onClick={() => { onDelete(workflowId!); }}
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
                  {tEditor('deleteWorkflow')}
                </button>
              )
            )}
          </div>

          {/* Right: cancel + save */}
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
              className="flex items-center gap-2 px-4 py-2 text-sm font-medium bg-purple-600 text-white rounded-lg hover:bg-purple-700 disabled:opacity-60 disabled:cursor-not-allowed transition-colors"
            >
              {isSaving && <Loader2 size={14} className="animate-spin" />}
              {isEdit ? tCommon('saveChanges') : tWorkflows('editorCreateTitle')}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
