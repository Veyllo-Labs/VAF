'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

import React, { useState, useEffect, useCallback, lazy, Suspense, useMemo, useRef } from 'react';
import { useDialogFocus } from '@/hooks/useDialogFocus';
import { useTranslations } from 'next-intl';
import { motion, AnimatePresence } from 'framer-motion';
// PERFORMANCE: Lazy load ReactFlow - it's heavy and only needed for specific modals
const ReactFlow = lazy(() => import('reactflow').then(mod => ({ default: mod.default })));
import {
    Background,
    Controls,
    MiniMap,
    useNodesState,
    useEdgesState,
    Position,
    MarkerType
} from 'reactflow';
import 'reactflow/dist/style.css';
import TTSSettings from './settings/TTSSettings';
import InferenceProfileSection from './settings/InferenceProfileSection';
import ModelRolesOverview from './settings/ModelRolesOverview';
import type { ModelRoleRow } from './settings/ModelRolesOverview';
import BackupSection from './settings/BackupSection';
import MemoryGraph from './memory/MemoryGraph';
import { useMemoryStore } from './memory/stores/memoryStore';
import { SpeakerTest } from './SpeakerTest';
import CustomToolEditor from './settings/CustomToolEditor';
import McpServerEditor from './settings/McpServerEditor';
import type { McpServerInfo, McpTestConfig, McpTestResult } from './settings/McpServerEditor';
import { mcpFailure } from '@/lib/mcpServer';
import WorkflowCreator from './settings/WorkflowCreator';
import type { WorkflowSaveData } from './settings/WorkflowCreator';
import SkillsEditor from './settings/SkillsEditor';
import type { PlannerState } from '@/lib/plannerAnswer';
import UpdateRepairModal from './settings/UpdateRepairModal';
import LanguagePicker from './settings/LanguagePicker';
import SecretsSection from './settings/SecretsSection';
import SshSection from './settings/SshSection';
import FtpSection from './settings/FtpSection';
import AccountSection from './settings/AccountSection';
import SecondFactorSection from './settings/SecondFactorSection';
import { clearOwnSignOut, markOwnSignOut } from '@/lib/ownSignOut';
import SessionsSection from './settings/SessionsSection';
import { MIN_PASSWORD_LEN } from '@/lib/passwordPolicy';
import { codedText } from '@/lib/apiRefusal';
import SandboxSection from './settings/SandboxSection';
import RemoteAccessSection from './settings/RemoteAccessSection';
import CertificateSection from './settings/CertificateSection';
import StandingGrantsSection from './settings/StandingGrantsSection';
import DeleteUserDialog from './settings/DeleteUserDialog';
import KeptAccountsSection from './settings/KeptAccountsSection';
import { SilentKeyringDialog } from './settings/AccountLeftovers';
import { Input, NumberInput, Select } from './settings/SettingsFields';
import LocalEngineSection from './settings/LocalEngineSection';
import { PickerSelect } from '@/components/ui/PickerDialog';
import ConfirmDialog from '@/components/ui/ConfirmDialog';
import Skeleton, { SkeletonBar, SkeletonRows } from '@/components/ui/Skeleton';
import { groupToolsIntoBundles, bundleColor, bundleLabel, bundleIconKey } from '@/lib/toolBundles';
import { type AccessPreset, type ToolUniverseState, asStored, emptyListMeaning, mergePickerTools, presetSaveBlocked, ticked, useAccessPreset, useToolUniverse } from '@/lib/accessPresets';
import { deepseekInUse, effortSelectValue } from '@/lib/deepseekEffort';
import type { SkillSaveData } from './settings/SkillsEditor';
import type { CreateAutomationPayload } from './CreateAutomationPopup';

// Loading fallback for lazy-loaded ReactFlow
const ReactFlowFallback = () => {
    const t = useTranslations('settings');
    return (
        <div className="flex items-center justify-center h-full bg-gray-50">
            <div className="animate-pulse text-gray-400">{t('loadingVisualization')}</div>
        </div>
    );
};

import {
    X, Globe, Cpu, Volume2, Monitor, Shield, Save, RotateCcw,
    Check, ChevronRight, Zap, Search, Download, RefreshCw, Workflow, GitBranch, Loader2,
    Brain, Database, Link2, MessageSquare, Network, Users, User, Lock, Server, Laptop, Smartphone,
    Edit, Trash2, Plus, Filter, MoreHorizontal, CheckCircle, XCircle, ShieldAlert, Copy, Wand2, LogOut, Calendar,
    Eye, EyeOff, ExternalLink, Sparkles, ShieldCheck, BarChart3, Folder, ArrowLeft, Unlock,
    Mail, Phone, Cloud, Terminal, FileText, Clock, Send, List, Plug, Github
} from 'lucide-react';
import { cn } from '@/lib/utils';
import { copyText } from '@/lib/clipboard';
import { displayOAuthValue, BUILTIN_GOOGLE_CLIENT_ID } from '@/lib/oauth_defaults';
import { useLocaleStore } from '@/lib/localeStore';
import { veylloDashboardUrl } from '@/lib/veyllo';
import { useCursorStore } from '@/lib/cursorStore';
import { useThemeStore } from '@/lib/themeStore';
import { ConnectionsPanel, DiscordSetupWizard, DiscordConfig, TelegramSetupWizard, TelegramConfig, TelegramDashboard, DiscordDashboard, MailClient, CloudDashboard, CloudSetupWizard, WhatsAppSetupWizard, WhatsAppDashboard, VeylloAppSetupWizard, ContactsDashboard, FrontOfficeDashboard, CalendarSetupWizard, CalendarDashboard, GitHubSetupWizard, GitHubDashboard } from './connections';
import SoulWizard from './SoulWizard';
import AutomationCalendarModal from './AutomationCalendarModal';
import TrainingDashboard from './TrainingDashboard';
import CreateAutomationPopup, { type EditAutomationTask } from './CreateAutomationPopup';
import { vafLicenseText, thirdPartyLicenses } from '@/lib/licenses_data';
import { Markdown } from '@/components/Markdown';

/** Where the inbox sends the person: a chat in a channel window, or a mail thread in the mail client. */
export type SettingsChatJump =
    | { channel: 'whatsapp' | 'telegram' | 'discord'; chatId: string; draft?: boolean }
    | { channel: 'mail'; threadId: number; draft?: boolean }
    // The inbox's gear: Settings opens on Connections with the Inbound window up.
    | { channel: 'front_office' };

export interface SettingsModalProps {
    isOpen: boolean;
    onClose: () => void;
    config: any;
    onSave: (newConfig: any) => void;
    availableModels: string[];
    apiModels: Record<string, string[]>;
    onFetchApiModels: (provider: string, apiKey: string) => void;
    onRefreshLocalModels: () => void;
    /** Request model preview (card + GGUF list) before download. */
    onRequestModelPreview?: (repoId: string) => void;
    /** Confirm download after preview: start download with chosen filename. */
    onConfirmModelDownload?: (repoId: string, filename?: string) => void;
    /** Close the model preview dialog. */
    onCloseModelPreview?: () => void;
    /** Data for the "Download this model?" dialog (repo_id, card_content, gguf_files, error). */
    modelPreviewData?: { repo_id: string; card_content?: string; gguf_files: { filename: string; size_bytes: number }[]; error?: string } | null;
    /** Status of the last model download (idle / downloading / done / error) and progress. */
    downloadModelStatus?: {
        status: 'idle' | 'downloading' | 'done' | 'error';
        message?: string;
        progress_pct?: number;
        bytes_done?: number;
        bytes_total?: number;
        speed_str?: string;
        repo_id?: string;
    };
    /** Cancel the current model download. */
    onCancelModelDownload?: () => void;
    tools?: Array<{
        name: string;
        description: string;
        category: string;
        /** True for user-uploaded custom tools */
        is_custom?: boolean;
        /** True when the current user is admin and may edit/delete this tool */
        can_manage?: boolean;
        /** Which users can see this custom tool ("*" = all, [] = admin only, or scope IDs) */
        shared_with?: string[];
        created_by?: string;
        updated_at?: string;
        /** Whare Wananga learned state: unlearned | learning | learned | stale */
        learned_state?: string;
        /** True if the tool depends on a connection that must be configured */
        requires_config?: boolean;
        /** False when a required connection is not configured yet */
        configured?: boolean;
    }>;
    /** Request fresh tool list from backend (e.g. after installing PyGithub and restarting VAF). */
    onRefreshTools?: () => void;
    /** Create a brand-new custom tool (admin only) */
    onCreateCustomTool?: (name: string, code: string, sharedWith: string[]) => void;
    /** Overwrite the source of an existing custom tool (admin only) */
    onUpdateCustomTool?: (name: string, code: string, sharedWith: string[]) => void;
    /** Delete a custom tool permanently (admin only) */
    onDeleteCustomTool?: (name: string) => void;
    /** Full list of non-admin users for the share picker */
    customToolUsers?: Array<{ id: string; username: string; user_scope_id: string; role: string }>;
    /** Trigger a backend fetch of all users for the share picker */
    onGetCustomToolUsers?: () => void;
    /** Whether a custom-tool save/delete is in progress */
    isCustomToolSaving?: boolean;
    /** Last error from the backend for a custom-tool operation */
    customToolBackendError?: string | null;
    workflows?: Array<{ id: string; name: string; description: string; steps: number; is_custom?: boolean }>;
    /** Create a new user-defined workflow (admin only) */
    onCreateWorkflow?: (data: WorkflowSaveData) => void;
    /** Update an existing user-defined workflow (admin only) */
    onUpdateWorkflow?: (data: WorkflowSaveData) => void;
    /** Delete a user-defined workflow (admin only) */
    onDeleteWorkflow?: (id: string) => void;
    /** Whether a workflow save/delete is in progress */
    isWorkflowSaving?: boolean;
    /** Last error from the backend for a workflow operation */
    workflowBackendError?: string | null;
    /** Skills (Anthropic Agent Skills / SKILL.md) visible to this user */
    skills?: Array<{ id: string; name: string; title?: string; description: string; valid?: boolean; error?: string | null; shared_with?: string[]; created_by?: string; can_manage?: boolean; builtin?: boolean; source?: string; scan?: { score?: number; level?: string; count?: number } | null }>;
    /** Increments when a skill op (create/update/delete) succeeds — closes the editor. */
    skillSavedTick?: number;
    /** Create a new skill (admin only) */
    onCreateSkill?: (data: SkillSaveData) => void;
    /** Update an existing skill (admin only) */
    onUpdateSkill?: (data: SkillSaveData) => void;
    /** Delete a skill (admin only) */
    onDeleteSkill?: (id: string) => void;
    /** Upload a skill folder bundle as a .zip (admin only) */
    onUploadSkill?: (filename: string, base64: string, override: boolean) => void;
    /** Whether a skill save/delete is in progress */
    isSkillSaving?: boolean;
    /** Last error from the backend for a skill operation */
    skillBackendError?: string | null;
    /** The last skill refusal was the security scan's (`blocked`): the editor offers the override. */
    skillScanBlocked?: boolean;
    /** Configured MCP servers + live connection status (admin only) */
    mcpServers?: McpServerInfo[];
    /** Re-fetch the MCP server list (sent when the MCP modal opens) */
    onRefreshMcpServers?: () => void;
    /** Add or edit an MCP server (admin only) */
    onSaveMcpServer?: (data: McpServerInfo) => void;
    /** Remove an MCP server (admin only) */
    onDeleteMcpServer?: (name: string) => void;
    /** Whether an MCP server save/delete is in progress */
    isMcpSaving?: boolean;
    /** Last error from the backend for an MCP server operation */
    mcpBackendError?: string | null;
    /** Probe a server config (test connection) without saving */
    onTestMcpServer?: (cfg: McpTestConfig) => void;
    /** Result of the last test connection */
    mcpTestResult?: McpTestResult | null;
    /** Whether a test connection is in progress */
    isMcpTesting?: boolean;
    trustedSources?: { categories: Array<{ id: string; name: string; description: string; is_custom?: boolean; sources: Array<{ name: string; url: string; domains: string[]; trust_score: number; is_custom: boolean }> }> };
    onAddTrustedSource?: (categoryId: string, name: string, url: string) => void;
    onRemoveTrustedSource?: (domain: string, is_custom: boolean) => void;
    onDeleteTrustedCategory?: (categoryId: string) => void;
    onRequestTrustedSources?: () => void;
    onCreateTrustedCategory?: (name: string) => void;
    trustedSourcesError?: string | null;
    automations?: Array<{ id: string; name: string; description: string; prompt?: string; frequency: string; time: string; weekday?: string | null; day?: number | null; enabled: boolean; foreign_record?: boolean; schedule?: string }>;
    currentUser?: { id: string; username: string; role: string };
    onLogout?: () => void;
    apiBase?: string;
    /** When set, open the modal with this tab active (e.g. 'automations'). */
    initialTab?: string;
    /** A jump from the inbox into a channel window or the mail client; consumed once, the parent resets it to null. */
    initialChatJump?: SettingsChatJump | null;
    onChatJumpConsumed?: () => void;
    /** The Inbound window's "Open inbox": the page closes Settings and opens the inbox. */
    onOpenInbox?: () => void;
    /** Callback to refresh config (e.g. after OAuth/cloud connection) */
    onRefreshConfig?: () => void;
    /** Connection status for indicator above Logout in sidebar */
    connectionLabel?: string;
    isConnected?: boolean;
    showIdleState?: boolean;
    onReconnect?: () => void;
    /** Submit create-automation from calendar popup (WebSocket). */
    onCreateAutomationSubmit?: (payload: CreateAutomationPayload) => Promise<{ ok: boolean; error?: string }>;
    /** Called after an automation was created (e.g. refresh list). */
    onAutomationCreated?: () => void;
    /** Delete automation by id (WebSocket). */
    onDeleteAutomation?: (taskId: string) => void;
    /** Id of automation currently playing delete animation (so list can animate it out). */
    deletingAutomationId?: string | null;
    /** Called when delete exit animation finishes; parent should remove item from state. */
    onDeleteAutomationAnimationEnd?: (taskId: string) => void;
    /** Automation planner notes (per user). Passed to calendar modal. */
    automationNotes?: Array<{ id: string; title?: string | null; content: string; created_at: string }>;
    /** Automation planner todos (per user). Passed to calendar modal. */
    automationTodos?: Array<{ id: string; text: string; created_at: string; due_at?: string | null; done: boolean }>;
    /** Send WebSocket message for planner (notes/todos). */
    onSendPlannerMessage?: (msg: object) => boolean;
    plannerState?: PlannerState;
    /** User time format for planner timestamps. */
    userTimeFormat?: '24h' | '12h';
    /** Called when automation calendar is opened (e.g. to load notes/todos). */
    onOpenAutomationCalendar?: () => void;
    /** Bumped by the page on every calendar_changed frame; the calendar window and the dashboard refetch. */
    calendarVersion?: number;
    // Voice-profile (speaker identification)
    speakerProfile?: any;
    onStartVoiceEnrollment?: () => void;
    onDeleteSpeakerProfile?: () => void;
    onRefreshSpeakerProfile?: () => void;
}

const CATEGORIES = [
    { id: 'general', labelKey: 'general', icon: Globe, adminOnly: true },
    { id: 'persona', labelKey: 'persona', icon: Users },
    { id: 'ai', labelKey: 'ai', icon: Cpu, adminOnly: true },
    { id: 'voice', labelKey: 'voice', icon: Volume2 },
    { id: 'interface', labelKey: 'interface', icon: Monitor },
    { id: 'connections', labelKey: 'connections', icon: MessageSquare },
    // Not adminOnly: the tab shows the caller their OWN consumption, and only an
    // admin's view lists other accounts (two endpoints, /api/usage vs /usage/me).
    { id: 'usage', labelKey: 'usage', icon: BarChart3 },
    { id: 'advanced', labelKey: 'advanced', icon: Zap, adminOnly: true },
    { id: 'automations', labelKey: 'automations', icon: Check },
    { id: 'local_network', labelKey: 'localNetwork', icon: Network, adminOnly: true },
    // Every account's own: its password, its signed-in devices and tokens, its standing grants.
    { id: 'account', labelKey: 'account', icon: Lock },
    { id: 'about', labelKey: 'about', icon: Globe },
];

// Provider display labels + order. The model lists (default + fallback) come only
// from the backend's model catalog (GET /api/provider-models → Config.PROVIDER_MODELS,
// derived from vaf/core/model_catalog.py); there is no copy here to go stale. The
// live /v1/models list still wins in the UI.
// Listed alphabetically by label so no provider is positioned preferentially.
// ("Local" is prepended separately in the dropdown as the default option.)
const PROVIDER_META: { id: string; label: string }[] = [
    { id: 'anthropic', label: 'Anthropic' },
    { id: 'deepseek', label: 'DeepSeek' },
    { id: 'google', label: 'Google' },
    { id: 'openai', label: 'OpenAI' },
    { id: 'openrouter', label: 'OpenRouter' },
    { id: 'veyllo', label: 'Veyllo' },
];

type ProviderModelInfo = { default: string; fallback: string[] };

// Vision-capable providers (no static model lists — models are fetched dynamically via refresh button).
// Alphabetical by label, same as the primary provider list.
// The channels an owner can pick as main messenger: the ones with a bridge in the channel
// registry (vaf/core/channels.py, MAIN_MESSENGERS), in its order. The server heals any other
// value to "not set", so offering one here would store nothing and say otherwise.
// tests/test_channel_registry_sync.py holds this list against the registry.
const MAIN_MESSENGERS: { id: string; label: string }[] = [
    { id: 'whatsapp', label: 'WhatsApp' },
    { id: 'telegram', label: 'Telegram' },
    { id: 'discord', label: 'Discord' },
    { id: 'veyllo_app', label: 'Veyllo App' },
];

const VISION_PROVIDERS: { id: string; label: string }[] = [
    { id: 'anthropic',  label: 'Anthropic' },
    { id: 'google',     label: 'Google' },
    { id: 'openai',     label: 'OpenAI' },
    { id: 'openrouter', label: 'OpenRouter' },
    { id: 'veyllo',     label: 'Veyllo' },
];

// Common IANA timezones for Date & Time (Interface). Used in system prompt and user context.
const DATE_TIME_TIMEZONES: { value: string; label: string }[] = [
    { value: '', label: 'Server default' },
    { value: 'UTC', label: 'UTC' },
    { value: 'Europe/Berlin', label: 'Europe/Berlin' },
    { value: 'Europe/London', label: 'Europe/London' },
    { value: 'Europe/Paris', label: 'Europe/Paris' },
    { value: 'Europe/Vienna', label: 'Europe/Vienna' },
    { value: 'Europe/Zurich', label: 'Europe/Zurich' },
    { value: 'America/New_York', label: 'America/New_York' },
    { value: 'America/Chicago', label: 'America/Chicago' },
    { value: 'America/Los_Angeles', label: 'America/Los_Angeles' },
    { value: 'America/Denver', label: 'America/Denver' },
    { value: 'Asia/Tokyo', label: 'Asia/Tokyo' },
    { value: 'Asia/Shanghai', label: 'Asia/Shanghai' },
    { value: 'Asia/Singapore', label: 'Asia/Singapore' },
    { value: 'Australia/Sydney', label: 'Australia/Sydney' },
];

const DATE_TIME_DATE_FORMATS: { value: string; label: string }[] = [
    { value: '', label: 'Default (language-based)' },
    { value: 'dd.mm.yyyy', label: 'DD.MM.YYYY (e.g. 10.02.2026)' },
    { value: 'yyyy-mm-dd', label: 'YYYY-MM-DD (e.g. 2026-02-10)' },
    { value: 'mm/dd/yyyy', label: 'MM/DD/YYYY (e.g. 02/10/2026)' },
    { value: 'dd.mm.yy', label: 'DD.MM.YY (e.g. 10.02.26)' },
];

const DATE_TIME_TIME_FORMATS: { value: string; label: string }[] = [
    { value: '', label: 'Default (24h)' },
    { value: '24h', label: '24-hour' },
    { value: '12h', label: '12-hour (AM/PM)' },
];


/** Apple-simple access picker: preset chips (Standard / Full / Read-only / Custom); the granular tool +
 *  workflow grids appear only for 'Custom'. Used by both Add User and Edit User. Pure presentation —
 *  the preset->selection recompute lives in the parent. The parent holds both lists in their stored
 *  form: this section ticks and counts without the reserved entry, and reports every change through
 *  `asStored`, so a selection somebody emptied is never saved as "no restriction". */
function AccessPresetSection({
    role, tools, workflows, preset, storedTools, storedWorkflows, onPresetChange, onToolsChange, onWorkflowsChange,
    universe, onRetryUniverse,
}: {
    /** The role the form will save: an administrator is never limited by either list. */
    role: string;
    tools: { name: string; description?: string }[];
    workflows: { id: string; name: string; steps: number }[];
    preset: AccessPreset;
    storedTools: string[];
    storedWorkflows: string[];
    onPresetChange: (p: AccessPreset) => void;
    onToolsChange: (t: string[]) => void;
    onWorkflowsChange: (w: string[]) => void;
    /** Where the coding agent's own tool names stand; until 'ready' the list lacks them. */
    universe: ToolUniverseState;
    onRetryUniverse: () => void;
}) {
    const tModals = useTranslations('modals');
    const tCommon = useTranslations('common');
    const selectedTools = ticked(storedTools);
    const selectedWorkflows = ticked(storedWorkflows);
    const isAdmin = role.trim().toLowerCase() === 'admin';
    const toolsMeaning = isAdmin ? null : emptyListMeaning(storedTools);
    const workflowsMeaning = isAdmin ? null : emptyListMeaning(storedWorkflows);
    // Search over 117+ tools; purely visual - selection state and "Select All" keep
    // operating on the FULL list, so a filter can never silently shrink what a preset or
    // the button applies to.
    const [toolQuery, setToolQuery] = useState('');
    const [wfQuery, setWfQuery] = useState('');
    const q = toolQuery.trim().toLowerCase();
    const visibleTools = q
        ? tools.filter(t => t.name.toLowerCase().includes(q) || (t.description || '').toLowerCase().includes(q))
        : tools;
    const wq = wfQuery.trim().toLowerCase();
    const visibleWorkflows = wq ? workflows.filter(w => w.name.toLowerCase().includes(wq)) : workflows;
    return (
        <>
            <div className="space-y-3">
                <div>
                    <h4 className="text-sm font-medium text-gray-700">{tModals('addUser.access')}</h4>
                    <p className="text-xs text-gray-400">{tModals('addUser.accessDesc')}</p>
                </div>
                {/* Both halves are enforced now: TOOLS per turn in the dispatch funnel (chat,
                    coder child, non-spawn workflow steps), WORKFLOWS at the engine's start gate
                    (saved-template ids, checked where every entry lane converges).
                    An administrator is exempt from both, so the banner says that instead.
                    Amber 50/200/700 fold for dark mode via tailwind.config.ts. */}
                <div className="text-xs text-amber-700 px-3 py-2.5 bg-amber-50 border border-amber-200 rounded-xl">
                    {isAdmin ? tModals('addUser.accessAdmin') : tModals('addUser.accessNotEnforced')}
                </div>
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                    {(['standard', 'full', 'readonly', 'custom'] as const).map(p => (
                        <button
                            key={p}
                            type="button"
                            onClick={() => onPresetChange(p)}
                            className={cn(
                                "px-3 py-2 rounded-xl border text-sm font-medium text-center transition-colors",
                                preset === p ? "bg-gray-900 dark:bg-[#3a3a3a] text-white dark:text-white border-gray-900" : "bg-white text-gray-700 border-gray-200 hover:border-gray-300"
                            )}
                        >
                            {p === 'full' ? tModals('addUser.preset_full')
                                : p === 'readonly' ? tModals('addUser.preset_readonly')
                                    : p === 'custom' ? tModals('addUser.preset_custom')
                                        : tModals('addUser.preset_standard')}
                        </button>
                    ))}
                </div>
                <p className="text-xs text-gray-400">
                    {preset === 'full' ? tModals('addUser.preset_full_desc')
                        : preset === 'readonly' ? tModals('addUser.preset_readonly_desc')
                            : preset === 'custom' ? tModals('addUser.preset_custom_desc')
                                : tModals('addUser.preset_standard_desc')}
                </p>
                {universe === 'failed' ? (
                    <div role="alert" className="flex items-center justify-between gap-3 text-xs text-amber-700 px-3 py-2.5 bg-amber-50 border border-amber-200 rounded-xl max-md:flex-col max-md:items-stretch">
                        <span>{tModals('addUser.toolUniverseFailed')}</span>
                        <button
                            type="button"
                            onClick={onRetryUniverse}
                            className="text-xs px-3 py-1 rounded-lg bg-white border border-amber-200 hover:border-amber-300 text-amber-700 transition-colors whitespace-nowrap shrink-0"
                        >
                            {tModals('updateRepair.retry')}
                        </button>
                    </div>
                ) : universe !== 'ready' && (
                    <p role="status" className="text-xs text-gray-400">{tModals('addUser.toolUniverseLoading')}</p>
                )}
                {preset !== 'custom' && (
                    <div className="text-xs text-gray-500 px-3 py-2.5 bg-gray-50 border border-gray-200 rounded-xl">
                        {tModals('addUser.accessSummary', { tools: selectedTools.length, workflows: selectedWorkflows.length })}
                    </div>
                )}
            </div>

            {preset === 'custom' && (
                <div className="grid lg:grid-cols-2 gap-4 items-start">
                    <div className="space-y-3">
                        <div className="flex items-start justify-between gap-2 min-h-[3.25rem]">
                            <div>
                                <h4 className="text-sm font-medium text-gray-700">{tModals('addUser.availableTools')}</h4>
                                <p className="text-xs text-gray-400">{tModals('addUser.availableToolsDesc')}</p>
                            </div>
                            <button
                                type="button"
                                onClick={() => {
                                    const all = tools.map(t => t.name);
                                    onToolsChange(asStored(all.every(n => selectedTools.includes(n)) ? [] : all));
                                }}
                                disabled={tools.length === 0}
                                className="text-xs px-3 py-1 rounded-lg bg-gray-100 hover:bg-gray-200 text-gray-600 transition-colors whitespace-nowrap shrink-0 disabled:opacity-50 disabled:cursor-not-allowed"
                            >
                                {tools.length > 0 && tools.every(t => selectedTools.includes(t.name)) ? tCommon('deselectAll') : tCommon('selectAll')}
                            </button>
                        </div>
                        <input
                            type="text"
                            value={toolQuery}
                            onChange={(e) => setToolQuery(e.target.value)}
                            placeholder={tCommon('search')}
                            className="w-full px-3 py-1.5 text-sm border border-gray-200 rounded-lg bg-white focus:outline-none focus:ring-2 focus:ring-gray-400"
                        />
                        <div className="max-h-44 overflow-y-auto border border-gray-200 rounded-xl p-3 bg-gray-50 grid grid-cols-2 gap-2">
                            {visibleTools.length > 0 ? visibleTools.map(tool => (
                                <label key={tool.name} className="flex items-center gap-2 p-2 rounded-lg hover:bg-white cursor-pointer transition-colors border border-transparent hover:border-gray-200">
                                    <input
                                        type="checkbox"
                                        checked={selectedTools.includes(tool.name)}
                                        onChange={(e) => onToolsChange(asStored(e.target.checked ? [...selectedTools, tool.name] : selectedTools.filter(t => t !== tool.name)))}
                                        className="rounded border-gray-300 text-gray-900 focus:ring-gray-400 accent-gray-900"
                                    />
                                    <span className="text-sm text-gray-700 truncate" title={tool.description}>{tool.name}</span>
                                </label>
                            )) : (
                                <div className="col-span-2 text-center py-4 text-sm text-gray-400">{tModals('addUser.noToolsAvailable')}</div>
                            )}
                        </div>
                        <p className="text-xs text-gray-400">{tModals('addUser.toolsSelected', { selected: selectedTools.length, total: tools.length })}</p>
                        {toolsMeaning && (
                            <p className="text-xs text-amber-700 px-3 py-2.5 bg-amber-50 border border-amber-200 rounded-xl">
                                {toolsMeaning === 'noLimit' ? tModals('addUser.noToolLimit') : tModals('addUser.noToolsChosen')}
                            </p>
                        )}
                    </div>

                    <div className="space-y-3">
                        <div className="flex items-start justify-between gap-2 min-h-[3.25rem]">
                            <div>
                                <h4 className="text-sm font-medium text-gray-700">{tModals('addUser.availableWorkflows')}</h4>
                                <p className="text-xs text-gray-400">{tModals('addUser.availableWorkflowsDesc')}</p>
                            </div>
                            <button
                                type="button"
                                onClick={() => {
                                    const all = workflows.map(w => w.id);
                                    onWorkflowsChange(asStored(all.every(id => selectedWorkflows.includes(id)) ? [] : all));
                                }}
                                disabled={workflows.length === 0}
                                className="text-xs px-3 py-1 rounded-lg bg-gray-100 hover:bg-gray-200 text-gray-600 transition-colors whitespace-nowrap shrink-0 disabled:opacity-50 disabled:cursor-not-allowed"
                            >
                                {workflows.length > 0 && workflows.every(w => selectedWorkflows.includes(w.id)) ? tCommon('deselectAll') : tCommon('selectAll')}
                            </button>
                        </div>
                        <input
                            type="text"
                            value={wfQuery}
                            onChange={(e) => setWfQuery(e.target.value)}
                            placeholder={tCommon('search')}
                            className="w-full px-3 py-1.5 text-sm border border-gray-200 rounded-lg bg-white focus:outline-none focus:ring-2 focus:ring-gray-400"
                        />
                        <div className="max-h-44 overflow-y-auto border border-gray-200 rounded-xl p-3 bg-gray-50 grid grid-cols-1 gap-2">
                            {visibleWorkflows.length > 0 ? visibleWorkflows.map(workflow => (
                                <label key={workflow.id} className="flex items-center gap-2 p-2 rounded-lg hover:bg-white cursor-pointer transition-colors border border-transparent hover:border-gray-200">
                                    <input
                                        type="checkbox"
                                        checked={selectedWorkflows.includes(workflow.id)}
                                        onChange={(e) => onWorkflowsChange(asStored(e.target.checked ? [...selectedWorkflows, workflow.id] : selectedWorkflows.filter(w => w !== workflow.id)))}
                                        className="rounded border-gray-300 text-gray-900 focus:ring-gray-400 accent-gray-900"
                                    />
                                    <div className="flex-1 min-w-0">
                                        <span className="text-sm text-gray-700 truncate block">{workflow.name}</span>
                                        <span className="text-xs text-gray-400">{tModals('addUser.workflowSteps', { count: workflow.steps })}</span>
                                    </div>
                                </label>
                            )) : (
                                <div className="col-span-1 text-center py-4 text-sm text-gray-400">{tModals('addUser.noWorkflowsAvailable')}</div>
                            )}
                        </div>
                        <p className="text-xs text-gray-400">{tModals('addUser.workflowsSelected', { selected: selectedWorkflows.length, total: workflows.length })}</p>
                        {workflowsMeaning && (
                            <p className="text-xs text-amber-700 px-3 py-2.5 bg-amber-50 border border-amber-200 rounded-xl">
                                {workflowsMeaning === 'noLimit' ? tModals('addUser.noWorkflowLimit') : tModals('addUser.noWorkflowsChosen')}
                            </p>
                        )}
                    </div>
                </div>
            )}
        </>
    );
}

export default function SettingsModal({ isOpen, onClose, config, onSave, availableModels, apiModels, onFetchApiModels, onRefreshLocalModels, onRequestModelPreview, onConfirmModelDownload, onCloseModelPreview, modelPreviewData, downloadModelStatus, onCancelModelDownload, tools = [], onRefreshTools, onCreateCustomTool, onUpdateCustomTool, onDeleteCustomTool, customToolUsers = [], onGetCustomToolUsers, isCustomToolSaving = false, customToolBackendError = null, workflows = [], onCreateWorkflow, onUpdateWorkflow, onDeleteWorkflow, isWorkflowSaving = false, workflowBackendError = null, skills = [], onCreateSkill, onUpdateSkill, onDeleteSkill, onUploadSkill, isSkillSaving = false, skillBackendError = null, skillScanBlocked = false, skillSavedTick = 0, mcpServers = [], onRefreshMcpServers, onSaveMcpServer, onDeleteMcpServer, isMcpSaving = false, mcpBackendError = null, onTestMcpServer, mcpTestResult = null, isMcpTesting = false, trustedSources = { categories: [] }, onAddTrustedSource, onRemoveTrustedSource, onDeleteTrustedCategory, onRequestTrustedSources, onCreateTrustedCategory, trustedSourcesError, automations = [], currentUser, onLogout, apiBase, initialTab: initialTabProp, initialChatJump = null, onChatJumpConsumed, onOpenInbox, onRefreshConfig, connectionLabel = 'Connected', isConnected = true, showIdleState = false, onReconnect, onCreateAutomationSubmit, onAutomationCreated, onDeleteAutomation, deletingAutomationId = null, onDeleteAutomationAnimationEnd, automationNotes = [], automationTodos = [], onSendPlannerMessage, plannerState, userTimeFormat, onOpenAutomationCalendar, calendarVersion = 0, speakerProfile = null, onStartVoiceEnrollment, onDeleteSpeakerProfile, onRefreshSpeakerProfile }: SettingsModalProps) {
    const t = useTranslations();
    const tTabs = useTranslations('settings.tabs');
    const tGrants = useTranslations('grants');
    const tCommon = useTranslations('common');
    const tGeneral = useTranslations('settings.general');
    const tPersona = useTranslations('settings.persona');
    const tAi = useTranslations('settings.ai');
    const tUsage = useTranslations('settings.usage');

    // Per-provider model metadata from the backend's model catalog (GET /api/provider-models).
    // Empty until it loads; the live /v1/models list fills the dropdown either way.
    const [providerModels, setProviderModels] = useState<Record<string, ProviderModelInfo>>({});
    useEffect(() => {
        const base = apiBase || (typeof window !== 'undefined' ? document.location.origin : '');
        fetch(`${base}/api/provider-models`, { credentials: 'include' })
            .then(r => (r.ok ? r.json() : null))
            .then(d => { if (d && typeof d === 'object' && !Array.isArray(d)) setProviderModels(prev => ({ ...prev, ...d })); })
            .catch(() => {});
    }, [apiBase]);
    // Effective provider list for the dropdowns — labels/order from PROVIDER_META,
    // default + fallback models from the backend.
    const PROVIDERS = useMemo(() => PROVIDER_META.map(m => ({
        id: m.id,
        label: m.label,
        defaultModel: providerModels[m.id]?.default || '',
        staticModels: providerModels[m.id]?.fallback || [],
    })), [providerModels]);
    const tVoice = useTranslations('settings.voice');
    const tInterface = useTranslations('settings.interface');
    const tAdvanced = useTranslations('settings.advanced');
    const tLocalEngine = useTranslations('localEngine');
    const tLocalNet = useTranslations('settings.localNetwork');
    const tAccountEnd = useTranslations('accountEnd');
    const tNames = useTranslations('accountNames');
    const tAutomations = useTranslations('settings.automations');
    const tAbout = useTranslations('settings.about');
    const tModals = useTranslations('modals');
    const uiLocale = useLocaleStore((s) => s.locale);
    const setUiLocale = useLocaleStore((s) => s.setLocale);
    const customCursorOn = useCursorStore((s) => s.enabled);
    const setCustomCursorOn = useCursorStore((s) => s.setEnabled);
    const uiTheme = useThemeStore((s) => s.theme);
    const setUiTheme = useThemeStore((s) => s.setTheme);
    const [localConfig, setLocalConfig] = useState<any>(config || {});
    // An installation without local models (inference_profile = api, vaf/core/inference_profile.py):
    // the local options stay listed but cannot be picked, so the page says what this machine runs.
    const leanProfile = localConfig.inference_profile === 'api';
    // Voice output is on and has a voice: without local models the local provider has none.
    const voiceOutputWorks = Boolean(localConfig.speech_tts_enabled)
        && !(leanProfile && (localConfig.speech_tts_provider || 'local') === 'local');
    const [appVersion, setAppVersion] = useState<string>('');
    const [activeTab, setActiveTab] = useState('general');

    // Context-effort ladder (GET /api/config/context-effort). Computed by the backend
    // from the model's REAL window, never rebuilt here: the rungs, the floor and the
    // "does this provider bill per token" answer live in vaf/core/context.py. Re-asked
    // when the provider/model selection changes, including before it is saved.
    const [contextEffort, setContextEffort] = useState<{
        current: number; min: number; max: number; steps: number[]; applies: boolean;
    } | null>(null);

    // Usage totals. An admin gets every account's line (/api/usage), everyone
    // else only their own (/api/usage/me) - the split is the backend's, not a
    // filter here. Fetched when the tab is opened, so an unused tab costs nothing.
    type UsageRow = { scope: string; username: string; input_tokens: number; output_tokens: number; tokens: number; usd?: number; currencies?: Record<string, number>; calls: number; token_share?: number; call_share?: number };
    type UsageLane = { tokens: number; calls: number; usd: number; currencies?: Record<string, number> };
    type UsageDay = { day: string; tokens: number; calls: number; usd: number; lanes?: Record<string, UsageLane>; providers?: Record<string, UsageLane> };
    const [usageDay, setUsageDay] = useState<UsageDay | null>(null);
    const [usage, setUsage] = useState<{
        days: number; users: UsageRow[]; daily: UsageDay[];
        totals: { tokens: number; input_tokens: number; output_tokens: number; usd?: number; currencies?: Record<string, number>; calls: number; providers?: Record<string, UsageLane>; estimated_usd_incomplete?: boolean };
        costs_visible?: boolean;
    } | null>(null);
    // Price comparison: list prices from the backend (same table the ledger
    // estimates with), plus one row the reader defines themselves. The custom
    // row only asks for numbers once it is opened - an empty form beside the
    // real providers reads as something that must be filled in.
    const [prices, setPrices] = useState<Array<{
        provider: string; label: string; currency: string;
        models: Array<{ model: string; input_per_1m: number; output_per_1m: number }>;
    }>>([]);
    // When the price list was last checked. Rendered next to every price, so a
    // figure is never read as "today's" when it was verified months ago.
    const [pricesAsOf, setPricesAsOf] = useState<string>('');
    // Archived chats: kept out of the sidebar but still the user's own, and
    // readable only by them (the endpoint scopes on the authenticated caller).
    type ArchivedChat = { id: string; name: string; updated_at: string; message_count: number };
    type ArchivedMsg = { role: string; content: string; timestamp?: string };
    const [showArchive, setShowArchive] = useState(false);
    // null until the first answer: "loading" and "the archive is empty" are different screens.
    const [archiveChats, setArchiveChats] = useState<ArchivedChat[] | null>(null);
    const [archiveQuery, setArchiveQuery] = useState('');
    const [archiveOpenId, setArchiveOpenId] = useState<string | null>(null);
    type ArchiveHit = { chat_id: string; name: string; index: number; line: string; words?: string[]; span?: [number, number] };
    const [archiveHits, setArchiveHits] = useState<ArchiveHit[]>([]);
    // Jump target inside the opened chat, so a hit lands on its message and the
    // phrase is highlighted there rather than left to be found again.
    const [archiveJump, setArchiveJump] = useState<{ index: number; words: string[]; span?: [number, number] } | null>(null);
    // Removing an archived chat is the end of the line - it is the last copy,
    // and the memory lane reads the archive, so the agent stops being able to
    // recall it. Same arming delay as the other destructive dialogs: a red
    // button under the cursor gets pressed before the sentence above it is read.
    const [archiveToDelete, setArchiveToDelete] = useState<ArchivedChat | null>(null);
    const [archiveArmedIn, setArchiveArmedIn] = useState(0);
    useEffect(() => {
        if (!archiveToDelete) { setArchiveArmedIn(0); return; }
        setArchiveArmedIn(3);
        const t = setInterval(() => setArchiveArmedIn(n => (n <= 1 ? 0 : n - 1)), 1000);
        return () => clearInterval(t);
    }, [archiveToDelete]);

    // One highlighter for the hit list and the message body. It marks the words
    // the SERVER reported as matched, not what was typed: a search for
    // "Pruefung" matches "Prüfung", and marking the typed word would mark
    // nothing - which is what made a hit impossible to read.
    const markMatches = useCallback((text: string, words: string[] | undefined) => {
        const list = (words || []).filter(Boolean);
        if (!list.length) return text;
        const escaped = list.map(w => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
        const parts = text.split(new RegExp(`(${escaped.join('|')})`, 'gi'));
        const lower = new Set(list.map(w => w.toLowerCase()));
        return parts.map((part, k) => (
            lower.has(part.toLowerCase())
                ? <mark key={k} className="bg-black text-white dark:bg-yellow-300 dark:text-black rounded px-0.5 font-medium">{part}</mark>
                : <span key={k}>{part}</span>
        ));
    }, []);

    const [archiveMsgs, setArchiveMsgs] = useState<ArchivedMsg[]>([]);
    // Which chat `archiveMsgs` belongs to: while it is not the opened one, the messages are
    // on their way (an empty chat and a loading one look alike otherwise).
    const [archiveMsgsFor, setArchiveMsgsFor] = useState<string | null>(null);
    const archiveBase = apiBase || (typeof window !== 'undefined' ? document.location.origin : '');
    useEffect(() => {
        if (!showArchive) return;
        fetch(`${archiveBase}/api/archive/chats`, { credentials: 'include' })
            .then(r => (r.ok ? r.json() : null))
            .then(d => {
                if (d && Array.isArray(d.chats)) setArchiveChats(d.chats);
                else setArchiveChats(list => list ?? []);
            })
            .catch(() => setArchiveChats(list => list ?? []));
    }, [showArchive, archiveBase]);
    useEffect(() => {
        // Searching happens on the server: the browser only holds the chat it has
        // open, so a client-side filter could only ever confirm a chat the reader
        // had already found. Debounced, because it reads every archived file.
        const q = archiveQuery.trim();
        if (!showArchive || q.length < 2) { setArchiveHits([]); return; }
        const t = setTimeout(() => {
            fetch(`${archiveBase}/api/archive/search?q=${encodeURIComponent(q)}`, { credentials: 'include' })
                .then(r => (r.ok ? r.json() : null))
                .then(d => { if (d && Array.isArray(d.hits)) setArchiveHits(d.hits); })
                .catch(() => {});
        }, 250);
        return () => clearTimeout(t);
    }, [archiveQuery, showArchive, archiveBase]);

    useEffect(() => {
        if (!archiveOpenId) { setArchiveMsgs([]); setArchiveMsgsFor(null); return; }
        // An answer for a chat that is no longer open is dropped.
        let current = true;
        fetch(`${archiveBase}/api/archive/chats/${encodeURIComponent(archiveOpenId)}`, { credentials: 'include' })
            .then(r => (r.ok ? r.json() : null))
            .then(d => { if (current) setArchiveMsgs(d && Array.isArray(d.messages) ? d.messages : []); })
            .catch(() => { if (current) setArchiveMsgs([]); })
            .finally(() => { if (current) setArchiveMsgsFor(archiveOpenId); });
        return () => { current = false; };
    }, [archiveOpenId, archiveBase]);
    const asOfLabel = pricesAsOf
        ? new Date(pricesAsOf).toLocaleDateString(undefined, { year: 'numeric', month: '2-digit', day: '2-digit' })
        : '';
    const [openPrice, setOpenPrice] = useState<string | null>(null);
    const [customPrice, setCustomPrice] = useState({ label: '', input: '', output: '' });
    const effortProvider = localConfig.provider || '';
    const effortModel = effortProvider ? (localConfig[`api_model_${effortProvider}`] || '') : '';
    useEffect(() => {
        const base = apiBase || (typeof window !== 'undefined' ? document.location.origin : '');
        const qs = effortProvider
            ? `?provider=${encodeURIComponent(effortProvider)}&model=${encodeURIComponent(String(effortModel))}`
            : '';
        fetch(`${base}/api/config/context-effort${qs}`, { credentials: 'include' })
            .then(r => (r.ok ? r.json() : null))
            .then(d => { if (d && Array.isArray(d.steps)) setContextEffort(d); })
            .catch(() => {});
    }, [apiBase, effortProvider, effortModel]);

    // Does the stored tool / workflow model belong to the provider it runs on? Asked of
    // the backend (GET /api/config/model-fit, the predicate every API call passes), so
    // the hint and the runtime cannot disagree. Re-asked when the provider or the model
    // changes, including before it is saved.
    // What sub-agents run on: the stored name only while its gate is on
    // (`subagent_use_separate_provider`, config.subagent_provider_override). A name
    // without the gate is inert, so the select and the tool-model list show "inherit".
    const subagentChoice = (localConfig.subagent_use_separate_provider && String(localConfig.subagent_provider || '').trim())
        ? String(localConfig.subagent_provider).trim()
        : 'inherit';
    const toolModelProvider = subagentChoice !== 'inherit'
        ? subagentChoice
        : String(localConfig.provider || 'local');
    const toolModel = String(localConfig.subagent_model || '');
    // null while the current selection has not been answered: a failed or pending lookup
    // must not leave the previous selection's verdict on the new one.
    const [toolModelFits, setToolModelFits] = useState<boolean | null>(null);
    useEffect(() => {
        setToolModelFits(null);
        if (!toolModel) return;
        let live = true;
        const base = apiBase || (typeof window !== 'undefined' ? document.location.origin : '');
        fetch(`${base}/api/config/model-fit?provider=${encodeURIComponent(toolModelProvider)}&model=${encodeURIComponent(toolModel)}`, { credentials: 'include' })
            .then(r => (r.ok ? r.json() : null))
            .then(d => { if (live && d && typeof d.fits === 'boolean') setToolModelFits(d.fits); })
            .catch(() => {});
        return () => { live = false; };
    }, [apiBase, toolModelProvider, toolModel]);

    // Who does which job (POST /api/config/model-roles): the backend resolver every lane asks,
    // never rebuilt here. The draft is what the form holds and the saved config does not, cut
    // down to the keys the last answer named (`keys`), so a choice shows up in the overview
    // before it is saved and no other value leaves the form. Asked when the AI tab opens, after
    // a save, and 300 ms after the last change of such a key; a newer question cancels an older
    // one. Admin only, like the route and the tab.
    const [modelRoles, setModelRoles] = useState<{ rows: ModelRoleRow[]; keys: string[] } | null>(null);
    const [modelRolesFailed, setModelRolesFailed] = useState(false);
    // Set by a failure, cleared only by a fresh answer: a retry clears the error at once, but the
    // old rows must not come back before the new answer replaces them.
    const [modelRolesStale, setModelRolesStale] = useState(false);
    const [modelRolesRetry, setModelRolesRetry] = useState(0);
    const modelRolesShown = isOpen && activeTab === 'ai' && currentUser?.role === 'admin';
    const modelRolesDraft = JSON.stringify(Object.fromEntries((modelRoles?.keys || [])
        .filter(k => k in localConfig && JSON.stringify(localConfig[k]) !== JSON.stringify(config?.[k]))
        .map(k => [k, localConfig[k]])));
    const modelRolesAsked = useRef(false);
    useEffect(() => {
        if (!modelRolesShown) return;
        const ctl = new AbortController();
        const base = apiBase || document.location.origin;
        const timer = setTimeout(() => {
            modelRolesAsked.current = true;
            fetch(`${base}/api/config/model-roles`, {
                method: 'POST',
                credentials: 'include',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ draft: JSON.parse(modelRolesDraft) }),
                signal: ctl.signal,
            })
                .then(r => (r.ok ? r.json() : null))
                .then(d => {
                    if (d && Array.isArray(d.roles)) {
                        setModelRoles({ rows: d.roles, keys: Array.isArray(d.keys) ? d.keys : [] });
                        setModelRolesFailed(false);
                        setModelRolesStale(false);
                    } else {
                        setModelRolesFailed(true);
                        setModelRolesStale(true);
                    }
                })
                .catch(() => { if (!ctl.signal.aborted) { setModelRolesFailed(true); setModelRolesStale(true); } });
        }, modelRolesAsked.current ? 300 : 0);
        return () => { clearTimeout(timer); ctl.abort(); };
    }, [apiBase, modelRolesShown, modelRolesDraft, config, modelRolesRetry]);
    // A failed question leaves the previous answer in state (its `keys` drive the retry's
    // draft), but its rows describe a configuration the form may no longer hold: neither the
    // overview nor the vision hint shows them while the failure stands.
    const modelRoleRows = (modelRolesFailed || modelRolesStale) ? null : (modelRoles?.rows ?? null);
    const visionRole = modelRoleRows?.find(r => r.role === 'vision');

    // One fetch, two callers: opening the tab and the refresh button. The button
    // exists because the ledger keeps being written while this dialog is open -
    // a figure read five minutes ago is not the figure now.
    // Money is printed from the per-currency map, never from the legacy total:
    // Veyllo publishes EUR and the others USD, so one number with one symbol
    // would be wrong for whichever provider is not the one the symbol names.
    // Mixed periods print both amounts rather than a sum that means nothing.
    // A cost is ONE number or it is nothing. Two amounts joined with a plus is
    // not a figure a reader can act on, and adding euros to dollars - or to an
    // amount whose currency was never recorded - would be a number that means
    // nothing. Those cases show a dash, and the reason is stated where there is
    // room for it rather than crammed into the value.
    // Converting is a VIEW, never a stored value: the ledger keeps what each
    // provider billed, in its own currency. Off by default, because a converted
    // figure is one step further from the invoice than the recorded one.
    const [fx, setFx] = useState<{ rate: number; date: string; source: string; base: string; quote: string } | null>(null);
    // The choice is a preference, not a session detail: a reader who works in
    // one currency should not have to say so again on every visit.
    const [convertTo, setConvertToState] = useState<'EUR' | 'USD' | null>(null);
    useEffect(() => {
        try {
            const saved = window.localStorage.getItem('vaf.usage.currency');
            if (saved === 'EUR' || saved === 'USD') setConvertToState(saved);
        } catch { /* private mode: the default is simply not remembered */ }
    }, []);
    const setConvertTo = useCallback((cur: 'EUR' | 'USD' | null) => {
        setConvertToState(cur);
        try {
            if (cur) window.localStorage.setItem('vaf.usage.currency', cur);
            else window.localStorage.removeItem('vaf.usage.currency');
        } catch { /* ignore */ }
    }, []);

    const NO_FIGURE = '-';
    // EUR<->USD at the ECB reference rate, applied only when the reader asked
    // for it. Amounts with no recorded currency ("?") are never converted -
    // there is nothing to convert FROM.
    const toTarget = useCallback((entries: [string, number][]): [string, number][] | null => {
        if (!convertTo || !fx) return null;
        if (entries.some(([c]) => c === '?')) return null;
        let sum = 0;
        for (const [cur, v] of entries) {
            if (cur === convertTo) sum += v;
            else if (cur === 'EUR' && convertTo === 'USD') sum += v * fx.rate;
            else if (cur === 'USD' && convertTo === 'EUR') sum += v / fx.rate;
            else return null;   // a currency the rate does not cover
        }
        return [[convertTo, sum]];
    }, [convertTo, fx]);
    const money = useCallback((currencies?: Record<string, number>, legacy?: number) => {
        // Below half a cent an amount rounds to 0.00 and is not a figure - a
        // rounding residue must not turn a clean total into "no single figure".
        let entries = Object.entries(currencies || {}).filter(([, v]) => v >= 0.005);
        if (!entries.length) return `~$${(legacy ?? 0).toFixed(2)}`;
        entries = toTarget(entries) ?? entries;
        if (entries.length > 1) return NO_FIGURE;      // mixed currencies
        const [cur, v] = entries[0];
        if (cur === '?') return NO_FIGURE;             // currency never recorded
        return `~${cur === 'EUR' ? '€' : '$'}${v.toFixed(2)}`;
    }, []);

    // One renderer for both breakdowns - by lane (what part of the product) and
    // by provider/model (where it ran and at which price). They answer two
    // halves of the same question, so they look the same on purpose.
    const breakdownRows = useCallback((
        entries: Record<string, { tokens: number; calls: number; usd: number; currencies?: Record<string, number> }> | undefined,
        total: number,
        showCost: boolean,
        label: (key: string) => React.ReactNode,
    ) => {
        const rows = Object.entries(entries || {}).sort((a, b) => b[1].tokens - a[1].tokens);
        if (!rows.length) return null;
        return (<div className="space-y-3">
            {rows.map(([key, v]) => (
                <div key={key}>
                    <div className="flex justify-between text-xs gap-3">
                        <span className="text-gray-700 dark:text-gray-300 truncate">{label(key)}</span>
                        <span className="text-gray-500 tabular-nums shrink-0">
                            {v.tokens.toLocaleString()} · {v.calls}
                            {showCost ? ` · ${money(v.currencies, v.usd)}` : ''}
                        </span>
                    </div>
                    <div className="h-1.5 mt-1 rounded bg-gray-200 dark:bg-gray-700 overflow-hidden">
                        <div className="h-full bg-gray-500 dark:bg-[#d9d9d9]"
                             style={{ width: `${Math.max(2, (v.tokens / Math.max(1, total)) * 100)}%` }} />
                    </div>
                </div>
            ))}
        </div>);
    }, [money]);

    // The unattributed amount is real and must not vanish, but inline it read
    // like a defect ("~10.81 (?) + ~EUR0.03"). Split: the figure shows what has
    // a currency, and the rest is stated underneath in words.
    const moneyParts = useCallback((currencies?: Record<string, number>, legacy?: number) => {
        const raw = Object.entries(currencies || {}).filter(([, v]) => v >= 0.005);
        const all = toTarget(raw) ?? raw;
        const known = all.filter(([c]) => c !== '?');
        const unknown = all.find(([c]) => c === '?')?.[1] ?? 0;
        // Same rule as `money`, with room underneath to say why: one currency and
        // nothing unattributed gives a figure; anything else gives a dash.
        const head = (known.length === 1 && !unknown)
            ? `~${known[0][0] === 'EUR' ? '€' : '$'}${known[0][1].toFixed(2)}`
            : (all.length ? NO_FIGURE : `~$${(legacy ?? 0).toFixed(2)}`);
        return { head, unknown, mixed: known.length > 1 };
    }, [toTarget]);

    const [usageLoading, setUsageLoading] = useState(false);
    // The last usage request answered with nothing usable (an error status, a network failure,
    // or no `totals`). With figures on screen they simply stay; without any, the card says so
    // with its refresh button instead of a placeholder that would pulse forever.
    const [usageFailed, setUsageFailed] = useState(false);
    const loadUsage = useCallback(() => {
        const base = apiBase || (typeof window !== 'undefined' ? document.location.origin : '');
        const path = currentUser?.role === 'admin' ? '/api/usage' : '/api/usage/me';
        setUsageLoading(true);
        setUsageFailed(false);
        Promise.all([
            fetch(`${base}${path}`, { credentials: 'include', cache: 'no-store' })
                .then(r => (r.ok ? r.json() : null))
                .then(d => {
                    if (d && d.totals) setUsage(d);
                    else setUsageFailed(true);
                })
                .catch(() => setUsageFailed(true)),
            fetch(`${base}/api/usage/fx`, { credentials: 'include' })
                .then(r => (r.ok ? r.json() : null))
                .then(d => { if (d && d.rate) setFx(d.rate); })
                .catch(() => {}),
            fetch(`${base}/api/usage/prices`, { credentials: 'include' })
                .then(r => (r.ok ? r.json() : null))
                .then(d => {
                    if (d && Array.isArray(d.providers)) setPrices(d.providers);
                    if (d && d.as_of) setPricesAsOf(String(d.as_of));
                })
                .catch(() => {}),
        ]).finally(() => setUsageLoading(false));
    }, [apiBase, currentUser?.role]);

    useEffect(() => {
        if (activeTab !== 'usage') return;
        loadUsage();
    }, [activeTab, loadUsage]);
    // ElevenLabs catalogs, fetched via the admin-only backend proxy
    // (/api/voice/elevenlabs/*; the API key never reaches the browser).
    // Empty arrays = fetch unavailable -> the UI falls back to hardcoded
    // model options and a plain voice-ID input.
    const [elevenVoices, setElevenVoices] = useState<Array<{ voice_id: string; name: string; category?: string }>>([]);
    const [elevenModels, setElevenModels] = useState<Array<{ model_id: string; name: string }>>([]);

    // WHICH providers have a key. Booleans from `GET /api/config/api-keys`, never a value.
    // Needed because keys live in the encrypted store now: `GET /api/config` answers
    // `api_key_<provider>` with the empty default, so a working key reads here as "not
    // configured" and the field below looks empty. `null` = not loaded yet, 'error' = the
    // store could not be read, which must NOT render as "nothing configured".
    const [storedKeys, setStoredKeys] = useState<Record<string, boolean> | 'error' | null>(null);
    // Lossy display hints per provider ("vaf_live_q0•••••••••••Ab4d") so "key stored" can
    // also answer WHICH key. Rendered as PLACEHOLDERS only - a hint in the form value
    // would be echoed by the next save and stored as the key, the exact loop that already
    // poisoned a stored key once.
    const [keyHints, setKeyHints] = useState<Record<string, string>>({});
    const [revoking, setRevoking] = useState<string | null>(null);
    const [revokeConfirm, setRevokeConfirm] = useState<string | null>(null);
    const [revokeError, setRevokeError] = useState<string | null>(null);
    // A stored key's field is LOCKED until the user says "change" (being
    // able to click into a field that already holds a key read as confusing). This map holds
    // the per-provider unlock. Deliberately NOT "delete first, then type": between a delete
    // and the save of its replacement there would be NO key at all, and anything
    // interrupting that window - a failed check, a closed laptop - leaves the installation
    // keyless. Unlock keeps the old key valid until the new one is actually saved.
    const [keyEditing, setKeyEditing] = useState<Record<string, boolean>>({});
    // UI-managed config secrets (OAuth client secrets): config-key -> lossy hint. Same
    // contract as the provider keys - the value never travels, the state does.
    const [keySecrets, setKeySecrets] = useState<Record<string, string>>({});
    const refreshStoredKeys = useCallback(() => {
        fetch('/api/config/api-keys', { credentials: 'include' })
            .then(r => (r.ok ? r.json() : Promise.reject(r.status)))
            .then(d => { setStoredKeys(d.providers || {}); setKeyHints(d.hints || {}); setKeySecrets(d.secrets || {}); })
            .catch(() => setStoredKeys('error'));
        setKeyEditing({});   // a fresh state re-locks every stored field
    }, []);
    const [secretConfirm, setSecretConfirm] = useState<string | null>(null);
    const [secretDeleting, setSecretDeleting] = useState<string | null>(null);
    const deleteSecretGroup = useCallback(async (keys: string[]) => {
        setSecretDeleting(keys[0]);
        setRevokeError(null);
        try {
            for (const k of keys) {
                const res = await fetch(`/api/config/secrets/${encodeURIComponent(k)}`, {
                    method: 'DELETE', credentials: 'include',
                });
                if (!res.ok) {
                    const body = await res.json().catch(() => null);
                    throw new Error(body?.detail || `HTTP ${res.status}`);
                }
            }
            // Clear the local mirror too, or the next Save would re-send the old value.
            setLocalConfig((prev: any) => {
                const next = { ...prev };
                keys.forEach(k => { next[k] = ''; });
                return next;
            });
            refreshStoredKeys();
        } catch (e: any) {
            setRevokeError(String(e?.message || e));
        } finally {
            setSecretDeleting(null);
            setSecretConfirm(null);
        }
    }, [refreshStoredKeys]);
    // `isOpen` belongs in here, and leaving it out was a real defect rather than a missing
    // optimisation: this modal is rendered unconditionally by the page, so closing it does
    // NOT unmount the component. `storedKeys` therefore survives a close, and with the
    // effect keyed on `activeTab` alone it never ran again - a key saved while the modal was
    // open kept reading "no key stored" until the tab was switched away and back, or the
    // page was reloaded. Live-found immediately after shipping the state line it belongs to.
    // The AI & Model tab reads the same state (the DeepSeek thinking effort is shown when a
    // DeepSeek key is stored, the vision picker greys out keyless providers), so it loads it
    // too: opened directly, `storedKeys` was still null there and a stored key read as none.
    useEffect(() => {
        if (!isOpen || (activeTab !== 'general' && activeTab !== 'ai') || currentUser?.role !== 'admin') return;
        refreshStoredKeys();
    }, [isOpen, activeTab, currentUser?.role, refreshStoredKeys]);

    // Revoking is its own call, never an empty field on save: a blank field means "not
    // re-sent" everywhere else, and making it mean "delete" would rest on this component
    // transmitting cleared-vs-untouched intact - the layer that has silently dropped a
    // field twice. Clearing the local field afterwards matters: a stale value left in form
    // state would be re-absorbed by the next Save and resurrect the key we just revoked.
    const revokeApiKey = useCallback(async (provider: string) => {
        setRevoking(provider);
        setRevokeError(null);
        try {
            const res = await fetch(`/api/config/api-keys/${encodeURIComponent(provider)}`, {
                method: 'DELETE', credentials: 'include',
            });
            if (!res.ok) {
                const body = await res.json().catch(() => null);
                throw new Error(body?.detail || `HTTP ${res.status}`);
            }
            setLocalConfig((prev: any) => ({ ...prev, [`api_key_${provider}`]: '' }));
            refreshStoredKeys();
        } catch (e: any) {
            setRevokeError(String(e?.message || e));
        } finally {
            setRevoking(null);
            setRevokeConfirm(null);
        }
    }, [refreshStoredKeys]);

    // Result of asking a provider whether the key it now has is usable. Per provider:
    // 'checking' while in flight, then the server's verdict. The server distinguishes a
    // REJECTED key from an UNREACHABLE provider, and so does this - reporting an outage as
    // "your key is wrong" would send the user chasing a key that is fine.
    const [keyCheck, setKeyCheck] = useState<Record<string, { result: string; status?: number }>>({});
    const checkApiKeys = useCallback(async (providers: string[]) => {
        setKeyCheck(prev => {
            const next = { ...prev };
            providers.forEach(p => { next[p] = { result: 'checking' }; });
            return next;
        });
        await Promise.all(providers.map(async (p) => {
            try {
                const res = await fetch(`/api/config/api-keys/${encodeURIComponent(p)}/check`, {
                    method: 'POST', credentials: 'include',
                });
                const body = res.ok ? await res.json() : { result: 'unreachable', status: res.status };
                setKeyCheck(prev => ({ ...prev, [p]: body }));
            } catch {
                setKeyCheck(prev => ({ ...prev, [p]: { result: 'unreachable' } }));
            }
        }));
    }, []);

    // One OAuth client secret group: the same lock/state/change/delete contract as the
    // provider keys, over one or more MIRRORED config keys (Google and Microsoft write an
    // email_ and a cloud_ variant in one stroke, so state, delete and unlock all operate on
    // the group). No provider check: unlike an API key there is nothing to ask "does this
    // secret work" without running a full OAuth exchange.
    const oauthSecretField = (keys: string[], label: string, placeholder?: string) => {
        const group = keys[0];
        const value = keys.map(k => localConfig[k]).find(v => v) || '';
        const hint = keys.map(k => keySecrets[k]).find(h => h) || '';
        const isSet = !!hint;
        const typed = String(value).trim().length > 0;
        const locked = isSet && !keyEditing[group] && !typed;
        const confirming = secretConfirm === group;
        const state = (
            // On a phone the state takes a line of its own under the label, held from the first
            // frame: beside the label it squeezed the name onto two lines, and arriving after
            // the load it pushed every field below down.
            <span className="flex items-center gap-2 text-[11px] leading-none max-md:basis-full max-md:min-h-[11px]">
                {isSet ? (
                    <>
                        <span className="inline-flex items-center gap-1 text-emerald-600">
                            <ShieldCheck size={11} />{tGeneral('keyStored')}
                        </span>
                        <span className="text-gray-300">·</span>
                        {confirming ? (
                            <>
                                <span className="text-gray-500">{tGeneral('keyRevokeConfirm')}</span>
                                <button type="button" disabled={secretDeleting === group}
                                    onClick={() => deleteSecretGroup(keys)}
                                    className="font-semibold text-red-600 hover:underline disabled:opacity-50">
                                    {secretDeleting === group ? tGeneral('keyRevoking') : tCommon('yes')}
                                </button>
                                <button type="button" onClick={() => setSecretConfirm(null)}
                                    className="text-gray-500 hover:underline">{tCommon('cancel')}</button>
                            </>
                        ) : locked ? (
                            <>
                                <button type="button" onClick={() => setKeyEditing(prev => ({ ...prev, [group]: true }))}
                                    className="text-gray-500 hover:text-gray-300 hover:underline">
                                    {tGeneral('keyChange')}
                                </button>
                                <span className="text-gray-300">·</span>
                                <button type="button" onClick={() => { setRevokeError(null); setSecretConfirm(group); }}
                                    className="text-gray-500 hover:text-red-600 hover:underline">
                                    {tGeneral('keyRevoke')}
                                </button>
                            </>
                        ) : (
                            <>
                                {!typed && (
                                    <>
                                        <span className="text-gray-400">{tGeneral('keyChangeNow')}</span>
                                        <button type="button" onClick={() => setKeyEditing(prev => ({ ...prev, [group]: false }))}
                                            className="text-gray-500 hover:underline">{tCommon('cancel')}</button>
                                        <span className="text-gray-300">·</span>
                                    </>
                                )}
                                <button type="button" onClick={() => { setRevokeError(null); setSecretConfirm(group); }}
                                    className="text-gray-500 hover:text-red-600 hover:underline">
                                    {tGeneral('keyRevoke')}
                                </button>
                            </>
                        )}
                    </>
                ) : typed ? (
                    <span className="text-gray-400">{tGeneral('keyPendingSave')}</span>
                ) : storedKeys !== null ? (
                    <span className="text-gray-400">{tGeneral('keyNotStored')}</span>
                ) : null}
            </span>
        );
        return (
            <Input
                key={group}
                label={label}
                value={value}
                onChange={(v: string) => {
                    setLocalConfig((prev: any) => {
                        const next = { ...prev };
                        keys.forEach(k => { next[k] = v; });
                        return next;
                    });
                    setChanged(true);
                }}
                type="password"
                placeholder={isSet ? hint : placeholder}
                labelExtra={state}
                disabled={locked}
            />
        );
    };

    // One key field: the input, plus whether a key is actually stored and a way to revoke it.
    // The state sits in the LABEL row next to the provider link, not in a
    // line under the box: nine key fields each carrying their own status line turns the panel
    // into a column of three-line blocks, and the state belongs to the provider rather than
    // to the input. The state itself was the part missing entirely - without it an empty box
    // means both "no key" and "a key you cannot see", which are very different answers to
    // "is this configured".
    // ONE derivation of "does this provider have a key", for every render site outside
    // apiKeyField (which needs stored and typed as SEPARATE states). Six sites hand-rolled
    // this against localConfig - the source that stopped carrying stored keys when they
    // moved into the encrypted store, so a perfectly good key rendered as "API key
    // missing" in the provider section. Stored state comes from /api/config/api-keys;
    // something freshly typed counts too, because "no key" would be untrue while a key
    // sits in the box waiting for Save.
    const providerHasKey = (provider: string): boolean => {
        const stored = storedKeys !== null && storedKeys !== 'error' && storedKeys[provider] === true;
        const typed = String(localConfig[`api_key_${provider}`] || '').trim().length > 0;
        return stored || typed;
    };
    // Gate for every "key missing" claim: while the state is not loaded (null) or the
    // store is unreadable ('error'), "nothing configured" and "I cannot tell" must not
    // render as the same warning - the rule the whole stored-state lane is built on.
    const keyStateKnown = storedKeys !== null && storedKeys !== 'error';

    const apiKeyField = (provider: string, label: string, placeholder: string, link?: string) => {
        const isSet = storedKeys !== null && storedKeys !== 'error' && storedKeys[provider] === true;
        const unknown = storedKeys === 'error';
        const confirming = revokeConfirm === provider;
        // Something typed into the box that the store does not know about yet. Calling that
        // "no key stored" would be the same class of untrue statement this state exists to
        // remove, just pointing the other way.
        const typed = String(localConfig[`api_key_${provider}`] || '').trim().length > 0;
        const pending = !isSet && typed;
        // The verdict from the provider outranks the stored/not-stored state while it has
        // something to say: "key stored" is true and useless next to a key the provider just
        // refused. It is cleared as soon as the field is edited again, so a stale rejection
        // cannot sit under a key the user has since corrected.
        const check = keyCheck[provider];
        const verdict = check && check.result !== 'ok' ? check : null;
        // Locked while a key is stored and nobody asked to change it. `typed` keeps an
        // already-typed value editable even after a state refresh re-locks the map -
        // trapping a half-typed replacement inside a disabled box would eat it.
        const locked = isSet && !keyEditing[provider] && !typed;
        const state = (
            // On a phone the state takes a line of its own under the label, held from the first
            // frame: beside the label it squeezed the name onto two lines, and arriving after
            // the load it pushed every field below down.
            <span className="flex items-center gap-2 text-[11px] leading-none max-md:basis-full max-md:min-h-[11px]">
                {check?.result === 'checking' ? (
                    <span className="inline-flex items-center gap-1 text-gray-400">
                        <Loader2 size={11} className="animate-spin" />{tGeneral('keyChecking')}
                    </span>
                ) : verdict ? (
                    <span className={verdict.result === 'rejected' ? 'text-red-500' : 'text-amber-600'}>
                        {verdict.result === 'rejected'
                            ? tGeneral('keyRejected', { status: verdict.status ?? 401 })
                            : verdict.result === 'unreachable'
                                ? tGeneral('keyUnreachable', { status: verdict.status ?? 0 })
                                : verdict.result === 'unsupported'
                                    ? tGeneral('keyUnsupported')
                                    : tGeneral('keyStateUnknown')}
                    </span>
                ) : unknown ? (
                    <span className="text-amber-600">{tGeneral('keyStateUnknown')}</span>
                ) : isSet ? (
                    <>
                        <span className="inline-flex items-center gap-1 text-emerald-600">
                            <ShieldCheck size={11} />{tGeneral('keyStored')}
                        </span>
                        <span className="text-gray-300">·</span>
                        {confirming ? (
                            <>
                                <span className="text-gray-500">{tGeneral('keyRevokeConfirm')}</span>
                                <button type="button" disabled={revoking === provider}
                                    onClick={() => revokeApiKey(provider)}
                                    className="font-semibold text-red-600 hover:underline disabled:opacity-50">
                                    {revoking === provider ? tGeneral('keyRevoking') : tCommon('yes')}
                                </button>
                                <button type="button" onClick={() => setRevokeConfirm(null)}
                                    className="text-gray-500 hover:underline">{tCommon('cancel')}</button>
                            </>
                        ) : locked ? (
                            <>
                                <button type="button" onClick={() => setKeyEditing(prev => ({ ...prev, [provider]: true }))}
                                    className="text-gray-500 hover:text-gray-300 hover:underline">
                                    {tGeneral('keyChange')}
                                </button>
                                <span className="text-gray-300">·</span>
                                <button type="button" onClick={() => { setRevokeError(null); setRevokeConfirm(provider); }}
                                    className="text-gray-500 hover:text-red-600 hover:underline">
                                    {tGeneral('keyRevoke')}
                                </button>
                            </>
                        ) : (
                            <>
                                {!typed && (
                                    <>
                                        <span className="text-gray-400">{tGeneral('keyChangeNow')}</span>
                                        <button type="button" onClick={() => setKeyEditing(prev => ({ ...prev, [provider]: false }))}
                                            className="text-gray-500 hover:underline">{tCommon('cancel')}</button>
                                        <span className="text-gray-300">·</span>
                                    </>
                                )}
                                <button type="button" onClick={() => { setRevokeError(null); setRevokeConfirm(provider); }}
                                    className="text-gray-500 hover:text-red-600 hover:underline">
                                    {tGeneral('keyRevoke')}
                                </button>
                            </>
                        )}
                    </>
                ) : pending ? (
                    <span className="text-gray-400">{tGeneral('keyPendingSave')}</span>
                ) : storedKeys !== null ? (
                    <span className="text-gray-400">{tGeneral('keyNotStored')}</span>
                ) : null}
            </span>
        );
        return (
            <Input
                key={provider}
                label={label}
                value={localConfig[`api_key_${provider}`] || ''}
                onChange={(v: string) => {
                    // Editing invalidates the verdict. Leaving a rejection under a key the
                    // user is in the middle of correcting would be a claim about a value
                    // that no longer exists.
                    setKeyCheck(prev => (prev[provider] ? { ...prev, [provider]: undefined as any } : prev));
                    handleChange(`api_key_${provider}`, v);
                }}
                type="password"
                placeholder={isSet ? (keyHints[provider] || tGeneral('keyStoredPlaceholder')) : placeholder}
                link={link}
                labelExtra={state}
                disabled={locked}
            />
        );
    };
    useEffect(() => {
        if (activeTab !== 'voice' || currentUser?.role !== 'admin') return;
        if (localConfig.speech_tts_provider !== 'elevenlabs') return;
        let cancelled = false;
        fetch('/api/voice/elevenlabs/voices')
            .then(r => (r.ok ? r.json() : Promise.reject(r.status)))
            .then(d => { if (!cancelled) setElevenVoices(d.voices || []); })
            .catch(() => { if (!cancelled) setElevenVoices([]); });
        fetch('/api/voice/elevenlabs/models')
            .then(r => (r.ok ? r.json() : Promise.reject(r.status)))
            .then(d => { if (!cancelled) setElevenModels(d.models || []); })
            .catch(() => { if (!cancelled) setElevenModels([]); });
        return () => { cancelled = true; };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [activeTab, localConfig.speech_tts_provider, localConfig.api_key_elevenlabs, currentUser?.role]);
    // Voice-profile status is served over WS; refresh it when the tab opens.
    useEffect(() => {
        if (activeTab === 'voice') onRefreshSpeakerProfile?.();
        setProfileConfirm(null);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [activeTab]);
    // Two-step inline confirmation for destructive voice-profile actions.
    const [profileConfirm, setProfileConfirm] = useState<null | 'delete' | 'redo'>(null);
    const [settingsSearch, setSettingsSearch] = useState('');
    // Searchable index of settings: every accessible category (jumps to its top) plus each of its
    // sections (jumps + scrolls), all localized via the same translation hooks the UI uses.
    const settingsSearchEntries: { tab: string; label: string; sectionSlug?: string }[] = (() => {
        const out: { tab: string; label: string; sectionSlug?: string }[] = [];
        const accessible = (tab: string) => { const c = CATEGORIES.find(x => x.id === tab); return !!c && !(c.adminOnly && currentUser?.role !== 'admin'); };
        CATEGORIES.forEach(c => { if (accessible(c.id)) out.push({ tab: c.id, label: tTabs(c.labelKey) }); });
        const addSecs = (tab: string, titles: string[]) => { if (accessible(tab)) titles.forEach(label => out.push({ tab, label, sectionSlug: slugifySection(label) })); };
        addSecs('general', [tGeneral('apiKeys'), tGeneral('webSearch'), tGeneral('centralCredentials')]);
        addSecs('persona', [tPersona('identity'), tPersona('soul'), tPersona('longTermMemory')]);
        addSecs('ai', [tAi('provider'), tAi('localModelSettings'), tAi('visionModel'), tAdvanced('subAgents'), tAdvanced('thinker')]);
        addSecs('voice', currentUser?.role === 'admin'
            ? [tVoice('provider'), tVoice('stt'), tVoice('tts')]
            : [tVoice('stt'), tVoice('tts')]);
        addSecs('interface', [tInterface('language'), tInterface('dateTime'),
            ...(currentUser?.role === 'admin' ? [tInterface('automation')] : [])]);
        addSecs('advanced', [tAdvanced('failover'), tAdvanced('attachments'), tAdvanced('system'), tAdvanced('updateRepair'), tAdvanced('backups'), tAdvanced('browserPool')]);
        addSecs('automations', [tAutomations('scheduled')]);
        addSecs('local_network', [tLocalNet('networkSettings'), tLocalNet('remoteAccess.title'), tLocalNet('certificate.title'), tLocalNet('userManagement'), tLocalNet('connectionDetails'), tLocalNet('networkTopology')]);
        addSecs('account', [tGrants('title')]);
        addSecs('about', [tAbout('principles'), tAbout('credits')]);
        return out;
    })();
    const settingsSearchQuery = settingsSearch.trim().toLowerCase();
    const settingsSearchResults = settingsSearchQuery
        ? settingsSearchEntries.filter(e => {
            const c = CATEGORIES.find(x => x.id === e.tab);
            const catLabel = c ? tTabs(c.labelKey).toLowerCase() : '';
            return e.label.toLowerCase().includes(settingsSearchQuery) || (!!e.sectionSlug && catLabel.includes(settingsSearchQuery));
        })
        : [];
    // One jump for the search and the "who does what" overview: switch the tab, then, once
    // that tab has rendered, scroll the target into view and (for the overview) light it up
    // briefly. The target is found by a selector, not by a translated title: the overview
    // passes `[data-setting-role="<role>"]`, which is the same in every language.
    const [pendingJump, setPendingJump] = useState<{ tab: string; selector: string; highlight: boolean } | null>(null);
    const jumpToSetting = (tab: string, selector: string | null, highlight: boolean) => {
        setActiveTab(tab);
        setPendingJump(selector ? { tab, selector, highlight } : null);
    };
    // The element glowing right now. Outside the effect: clearing the pending jump re-runs the
    // effect's cleanup, which must not cut the glow short.
    const settingFlash = useRef<{ el: Element; timer: ReturnType<typeof setTimeout> } | null>(null);
    const endSettingFlash = () => {
        if (!settingFlash.current) return;
        clearTimeout(settingFlash.current.timer);
        settingFlash.current.el.classList.remove('vaf-setting-flash');
        settingFlash.current = null;
    };
    useEffect(() => endSettingFlash, []);
    useEffect(() => {
        if (!pendingJump) return;
        const { tab, selector, highlight } = pendingJump;
        // One frame after the commit: the tab that was switched to has its layout by then.
        const frame = requestAnimationFrame(() => {
            setPendingJump(null);
            // On a phone the tabs are a horizontal strip: bring the tab the jump switched to
            // into it. Instant, so it cannot cancel the smooth scroll of the content below.
            document.querySelector(`[data-settings-tab="${tab}"]`)?.scrollIntoView({ block: 'nearest', inline: 'center', behavior: 'auto' });
            const target = document.querySelector(selector);
            if (!target) return;
            const still = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
            target.scrollIntoView({ block: 'start', behavior: still ? 'auto' : 'smooth' });
            if (!highlight) return;
            endSettingFlash();
            void (target as HTMLElement).offsetWidth; // a second click on the same row restarts the glow
            target.classList.add('vaf-setting-flash');
            settingFlash.current = { el: target, timer: setTimeout(endSettingFlash, 1600) };
        });
        return () => cancelAnimationFrame(frame);
    }, [activeTab, pendingJump]);
    const goToSearchResult = (e: { tab: string; sectionSlug?: string }) => {
        setSettingsSearch('');
        jumpToSetting(e.tab, e.sectionSlug ? `#${CSS.escape(e.sectionSlug)}` : null, false);
    };
    const [changed, setChanged] = useState(false);
    const [hfQuery, setHfQuery] = useState('');
    const [hfDownloadRepo, setHfDownloadRepo] = useState('');
    const [selectedPreviewFilename, setSelectedPreviewFilename] = useState<string | null>(null);
    const [fetchingProvider, setFetchingProvider] = useState<string | null>(null);
    
    // Modals State
    const [showToolsModal, setShowToolsModal] = useState(false);
    // Custom tool editor state
    // null = editor closed; { toolName: null } = create mode; { toolName: "x", ... } = edit mode
    const [customToolEditor, setCustomToolEditor] = useState<{
        toolName: string | null;
        initialCode?: string;
        initialSharedWith?: string[];
    } | null>(null);
    const [showWorkflowsModal, setShowWorkflowsModal] = useState(false);
    // MCP servers modal + editor state: null = closed; { server: null } = add; { server: {...} } = edit
    const [showMcpModal, setShowMcpModal] = useState(false);
    const [mcpServerEditor, setMcpServerEditor] = useState<{ server: McpServerInfo | null } | null>(null);
    const [mcpSearch, setMcpSearch] = useState('');
    const mcpConnectedCount = mcpServers.filter((s) => s.connected).length;
    // Tools modal header counters. Strict equality on the LEARNED side with
    // unlearned as the remainder, so the two always sum to the total: the
    // backend annotator swallows its failures in one try/except and can leave
    // learned_state absent entirely, and `=== 'unlearned'` would then count
    // none of them. `stale` folds into unlearned on the framework's own wording,
    // where an invalidated record is no longer counted as learned until the tool
    // is re-trained (vaf/whare_wananga/store.py, invalidate_stale).
    const toolsLearnedCount = tools.filter((t) => t.learned_state === 'learned').length;
    const toolsUnlearnedCount = tools.length - toolsLearnedCount;
    // Workflow creator state: null = closed; { workflowId: null } = create; { workflowId: "x" } = edit
    const [workflowCreator, setWorkflowCreator] = useState<{
        workflowId: string | null;
        initialData?: {
            name: string;
            description: string;
            triggers: string[];
            steps: Array<{ input: string; tool: string; description: string }>;
        };
    } | null>(null);
    // Skills modal + editor state: null = closed; { skillId: null } = create; { skillId: "x", initialData } = edit
    const [showSkillsModal, setShowSkillsModal] = useState(false);
    const [skillsEditor, setSkillsEditor] = useState<{
        skillId: string | null;
        builtin?: boolean;
        initialData?: { name?: string; description?: string; source?: string; shared_with?: string[] };
    } | null>(null);
    const [showTrustedSourcesModal, setShowTrustedSourcesModal] = useState(false);
    const [showUpdateRepairModal, setShowUpdateRepairModal] = useState(false);
    const [showNetworkModal, setShowNetworkModal] = useState(false);
    const [showMemoryModal, setShowMemoryModal] = useState(false);
    const [showUserIdentityModal, setShowUserIdentityModal] = useState(false);
    const [showDiscordWizard, setShowDiscordWizard] = useState(false);
    const [showTelegramWizard, setShowTelegramWizard] = useState(false);
    const [showWhatsAppWizard, setShowWhatsAppWizard] = useState(false);
    const [showWhatsAppDashboard, setShowWhatsAppDashboard] = useState(false);
    const [showVeylloAppWizard, setShowVeylloAppWizard] = useState(false);
    // Closing the Veyllo App window refreshes its card: a phone paired or removed there.
    const [veylloAppRefresh, setVeylloAppRefresh] = useState(0);
    const [showTelegramDashboard, setShowTelegramDashboard] = useState(false);
    const [showContactsDashboard, setShowContactsDashboard] = useState(false);
    const [showFrontOfficeDashboard, setShowFrontOfficeDashboard] = useState(false);
    // A jump from the contact book or the inbox into a channel chat. Cleared once the
    // channel windows are closed rather than in onClose: the WhatsApp window also closes
    // through onOpenSetupWizard and onOpenContacts, which never call onClose.
    const [chatJump, setChatJump] = useState<{ channel: 'whatsapp' | 'telegram' | 'discord'; chatId: string; draft?: boolean } | null>(null);
    const [showDiscordDashboard, setShowDiscordDashboard] = useState(false);
    const [showMailClient, setShowMailClient] = useState(false);
    // The mail thread a jump from the inbox lands on; cleared with the client.
    const [mailJump, setMailJump] = useState<{ threadId: number; draft: boolean } | null>(null);
    useEffect(() => {
        if (!showWhatsAppDashboard && !showTelegramDashboard && !showDiscordDashboard) setChatJump(null);
    }, [showWhatsAppDashboard, showTelegramDashboard, showDiscordDashboard]);
    useEffect(() => {
        if (!showMailClient) setMailJump(null);
    }, [showMailClient]);
    // The inbox's jump: the parent hands it in once and resets it after this effect consumed
    // it, so a repeat jump to the same chat fires again without a sequence number.
    useEffect(() => {
        if (!isOpen || !initialChatJump) return;
        if (initialChatJump.channel === 'front_office') {
            setShowFrontOfficeDashboard(true);
        } else if (initialChatJump.channel === 'mail') {
            setMailJump({ threadId: initialChatJump.threadId, draft: !!initialChatJump.draft });
            setShowMailClient(true);
        } else {
            setChatJump({ channel: initialChatJump.channel, chatId: initialChatJump.chatId, draft: initialChatJump.draft });
            if (initialChatJump.channel === 'whatsapp') setShowWhatsAppDashboard(true);
            else if (initialChatJump.channel === 'telegram') setShowTelegramDashboard(true);
            else setShowDiscordDashboard(true);
        }
        onChatJumpConsumed?.();
    }, [isOpen, initialChatJump]); // eslint-disable-line react-hooks/exhaustive-deps
    const [showCloudWizard, setShowCloudWizard] = useState(false);
    const [showCloudDashboard, setShowCloudDashboard] = useState(false);
    const [cloudDashboardRefresh, setCloudDashboardRefresh] = useState(0);
    const [cloudWizardProvider, setCloudWizardProvider] = useState<string | undefined>(undefined);
    const [showCalendarWizard, setShowCalendarWizard] = useState(false);
    const [showCalendarDashboard, setShowCalendarDashboard] = useState(false);
    // A jump from a contact's appointment into the calendar window lands on that day.
    const [calendarInitialDayTs, setCalendarInitialDayTs] = useState<number | null>(null);
    const [calendarWizardProvider, setCalendarWizardProvider] = useState<'google_calendar' | 'outlook_calendar' | undefined>(undefined);
    const [showGitHubWizard, setShowGitHubWizard] = useState(false);
    const [showGitHubDashboard, setShowGitHubDashboard] = useState(false);
    const [gitHubDashboardRefresh, setGitHubDashboardRefresh] = useState(0);
    const [showCreateAutomationModal, setShowCreateAutomationModal] = useState(false);
    const [editingAutomation, setEditingAutomation] = useState<EditAutomationTask | null>(null);

    const [showLicenseModal, setShowLicenseModal] = useState(false);
    const [licenseModalContent, setLicenseModalContent] = useState<string | null>(null);
    const [licenseModalTitle, setLicenseModalTitle] = useState('');

    // Coder-internal tool names (bash, git tools, ...) for the per-user access picker.
    // Several, bash above all, are deliberately NOT in the main registry, so without this
    // the admin could never express "this user does not get bash": the allowlist cannot omit
    // a name the picker never showed. Served by the backend from the coder's own declaration.
    // 'local_network' is the tab that renders the user manager and its picker.
    const toolUniverse = useToolUniverse(activeTab === 'local_network' && currentUser?.role === 'admin');
    // One merged list for BOTH the preset expansion and the picker grid - two lists would
    // let 'full' omit what the grid shows, and a full-preset user would silently lose bash.
    // Merged by name: the git tools, update_codex and add_memory are in both lists.
    const pickerTools = useMemo(() => mergePickerTools(tools, toolUniverse.names), [tools, toolUniverse.names]);

    const [toolsSearch, setToolsSearch] = useState('');


    // ── Tool bundles ───────────────────────────────────────────────────────
    // Which bundle a tool belongs to is DECLARED on the tool class and
    // resolved by vaf/core/tool_contract.py; the frontend only decides how a
    // bundle looks. Order/colour/icon live in web/lib/toolBundles.ts.
    const [openBundle, setOpenBundle] = useState<string | null>(null);
    const toolsGridRef = useRef<HTMLDivElement | null>(null);
    const [toolCols, setToolCols] = useState(5);

    // Material 3 motion: what enters is decelerated, what leaves is
    // accelerated, and leaving is the shorter of the two.
    // Shelf and content are ONE motion: same start, same duration, same curve.
    // A stagger on the contents reads as two phases, the box first and the
    // cards after it, which is the opposite of what an expanding surface
    // should look like.
    const EASE_EMPHASIZED: [number, number, number, number] = [0.2, 0, 0, 1];
    const EASE_ACCELERATE: [number, number, number, number] = [0.3, 0, 0.8, 0.15];

    // The shelf grows with its content, so a fixed duration would make a shelf
    // four card rows tall collapse four times as fast as a one-row shelf. The
    // surcharge per extra row is sub-linear on purpose - a linear one makes
    // large bundles feel sluggish.
    const shelfRows = (count: number) => Math.max(1, Math.ceil(count / Math.max(toolCols, 1)));
    const openMs = (rows: number) => Math.min(700, 450 + (rows - 1) * 80);
    const closeMs = (rows: number) => Math.min(460, 233 + (rows - 1) * 80);

    // How many columns does the grid actually have right now? Only the browser
    // knows - the count comes from Tailwind breakpoints, not from our state.
    useEffect(() => {
        if (!showToolsModal) return;
        const el = toolsGridRef.current;
        if (!el || typeof ResizeObserver === 'undefined') return;
        const read = () => {
            const n = getComputedStyle(el).gridTemplateColumns.split(' ').filter(Boolean).length;
            if (n > 0) setToolCols(n);
        };
        read();
        const ro = new ResizeObserver(read);
        ro.observe(el);
        return () => ro.disconnect();
    }, [showToolsModal, tools.length, toolsSearch]);

    // Closing the window must not leave a shelf open behind it.
    useEffect(() => { if (!showToolsModal) setOpenBundle(null); }, [showToolsModal]);

    const filteredTools = useMemo(() => {
        const q = toolsSearch.trim().toLowerCase();
        if (!q) return tools;
        return tools.filter(t => t.name.toLowerCase().includes(q)
            || (t.description || '').toLowerCase().includes(q));
    }, [tools, toolsSearch]);

    const toolBundles = useMemo(() => groupToolsIntoBundles(tools), [tools]);

    const BUNDLE_ICONS: Record<string, React.ElementType> = {
        sparkles: Sparkles, github: Github, mail: Mail, phone: Phone, chat: MessageSquare,
        send: Send, network: Network, calendar: Calendar, users: Users, cloud: Cloud,
        zap: Zap, clock: Clock, workflow: Workflow, database: Database, brain: Brain,
        terminal: Terminal, branch: GitBranch, folder: Folder, file: FileText,
        globe: Globe, list: List, plug: Plug, cpu: Cpu,
    };
    const bundleIcon = (key: string): React.ElementType =>
        BUNDLE_ICONS[bundleIconKey(key) || ''] || Cpu;

    /** One tool card. Shared by the search results and the shelf, so the two
     *  can never drift apart the way two copies of a card always do. */
    const renderToolCard = (tool: typeof tools[number], idx: number) => (
                                    <div
                                        key={tool.name}
                                        onClick={() => {
                                            // Custom tools that the admin can manage: open the editor
                                            if (tool.is_custom && tool.can_manage) {
                                                if (onGetCustomToolUsers) onGetCustomToolUsers();
                                                // Fetch source code from backend first, then open editor
                                                setCustomToolEditor({
                                                    toolName: tool.name,
                                                    initialSharedWith: tool.shared_with ?? ['*'],
                                                    // Source is loaded asynchronously via get_custom_tool_source WS;
                                                    // the editor will show an empty string until it arrives.
                                                    initialCode: undefined,
                                                });
                                            } else {
                                                // Built-in tools: open the read-only code viewer
                                                handleViewCode(tool.name);
                                            }
                                        }}
                                        className={`group relative aspect-square bg-white rounded-2xl border-2 hover:shadow-xl hover:-translate-y-1 transition-all cursor-pointer overflow-hidden flex flex-col
                                            ${tool.is_custom
                                                ? 'border-purple-200 hover:border-purple-500'
                                                : 'border-gray-200 hover:border-blue-500'
                                            }`}
                                    >
                                        {/* Decoration: Floppy Disk Icon Background */}
                                        <div className="absolute -right-4 -top-4 opacity-[0.03] group-hover:opacity-[0.08] transition-opacity rotate-12">
                                            <Save size={160} />
                                        </div>

                                        {/* Content */}
                                        <div className="p-5 flex-1 flex flex-col relative z-10">
                                            <div className="flex items-start justify-between mb-2">
                                                <div className={`w-10 h-10 rounded-lg flex items-center justify-center shadow-sm transition-colors
                                                    ${tool.is_custom
                                                        ? 'bg-purple-50 text-purple-600 group-hover:bg-purple-600 group-hover:text-white'
                                                        : 'bg-blue-50 text-blue-600 group-hover:bg-blue-600 group-hover:text-white'
                                                    }`}>
                                                    <Cpu size={20} />
                                                </div>
                                                <div className="flex flex-col items-end gap-1">
                                                    {/* Custom badge */}
                                                    {tool.is_custom && (
                                                        <span className="px-2 py-0.5 bg-purple-100 text-purple-700 text-[10px] font-bold uppercase tracking-wider rounded-md">
                                                            Custom
                                                        </span>
                                                    )}
                                                    {/* Category badge (built-in tools) */}
                                                    {!tool.is_custom && tool.category && (
                                                        <span className="px-2 py-1 bg-gray-100 text-gray-600 text-[10px] font-bold uppercase tracking-wider rounded-md">
                                                            {tool.category}
                                                        </span>
                                                    )}
                                                    {/* Whare Wananga learned-state badge (neutral) */}
                                                    {tool.learned_state && (
                                                        <span className={`px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider rounded-md ${
                                                            tool.learned_state === 'learned' ? 'bg-emerald-100 text-emerald-700'
                                                            : tool.learned_state === 'learning' ? 'bg-amber-100 text-amber-700'
                                                            : 'bg-gray-100 text-gray-400'
                                                        }`}>
                                                            {tool.learned_state === 'learned' ? 'Learned'
                                                             : tool.learned_state === 'learning' ? 'Learning'
                                                             : tool.learned_state === 'stale' ? 'Stale'
                                                             : 'Not learned'}
                                                        </span>
                                                    )}
                                                </div>
                                            </div>
                                        
                                            <h3 className={`text-lg font-bold text-gray-900 mb-1 transition-colors line-clamp-1 ${tool.is_custom ? 'group-hover:text-purple-600' : 'group-hover:text-blue-600'}`}>
                                                {tool.name}
                                            </h3>

                                            <div className="flex-1">
                                                <p className="text-xs text-gray-500 line-clamp-4 leading-relaxed">
                                                    {tool.description}
                                                </p>
                                            </div>

                                            <div className="mt-4 pt-3 border-t border-gray-100 flex items-center justify-between text-xs text-gray-400 group-hover:text-gray-600">
                                                {tool.is_custom && tool.updated_at ? (
                                                    // Custom tools: show last updated date instead of version
                                                    <span className="font-mono text-[10px]">
                                                        {new Date(tool.updated_at).toLocaleDateString()}
                                                    </span>
                                                ) : (
                                                    <span className="font-mono">v1.0.0</span>
                                                )}
                                                <div className={`flex items-center gap-1 opacity-0 group-hover:opacity-100 transition-opacity font-medium ${tool.is_custom ? 'text-purple-600' : 'text-blue-600'}`}>
                                                    {tool.is_custom && tool.can_manage ? 'Edit' : tModals('tools.viewCode')}
                                                    <ChevronRight size={12} />
                                                </div>
                                            </div>
                                        </div>

                                        {/* Bottom Bar (Floppy style) */}
                                        <div className={`h-2 border-t transition-colors ${tool.is_custom ? 'bg-purple-50 border-purple-100' : 'bg-gray-100 border-gray-200 group-hover:bg-blue-50 group-hover:border-blue-100'}`} />
                                    </div>
    );
    const [workflowsSearch, setWorkflowsSearch] = useState('');
    const [skillsSearch, setSkillsSearch] = useState('');
    const [trustedSourceForm, setTrustedSourceForm] = useState<{ categoryId: string; name: string; url: string }>({ categoryId: '', name: '', url: '' });
    const [addFormCategoryId, setAddFormCategoryId] = useState<string | null>(null);
    const [newCategoryName, setNewCategoryName] = useState('');
    const [showCreateCategoryForm, setShowCreateCategoryForm] = useState(false);
    const [codeModal, setCodeModal] = useState<{name: string, code: string} | null>(null);
    const [trainStatus, setTrainStatus] = useState<string | null>(null);
    const [trainingDashboard, setTrainingDashboard] = useState<string | null>(null);
    const [trainStateOverrides, setTrainStateOverrides] = useState<Record<string, string>>({});
    // Tool name waiting on the "train this now?" answer; null = no dialog open.
    const [trainConfirm, setTrainConfirm] = useState<string | null>(null);
    // Whatever Whare Wananga is training right now, from the framework's own
    // set-level reader. Four lanes can start a run (the web route, the eager
    // worker, the retrain drain, the teacher), so the header cannot infer this
    // from its own clicks. Process-local by construction: a `vaf ww train` in a
    // separate shell does not light this up.
    const [activeRuns, setActiveRuns] = useState<Array<{ tool: string; phase?: string; attempt?: number }>>([]);
    
    // Memory System State
    const [memoryStats, setMemoryStats] = useState<{ memories: number; chunks: number; connections: number; db_connected: boolean } | null>(null);
    // Graph data/selection live in the shared memoryStore; the modal renders
    // the same Sigma MemoryGraph as /memory instead of a second implementation.
    const fetchMemoryGraphAll = useMemoryStore((st) => st.fetchGraph);
    const memoryGraphEdgeCount = useMemoryStore((st) => st.edges.length);
    const memoryGraphLoading = useMemoryStore((st) => st.isLoading);

    
    // Workflow Visualization State
    const [workflowModal, setWorkflowModal] = useState<any>(null);
    const [selectedUser, setSelectedUser] = useState<any>(null);
    const [nodes, setNodes, onNodesChange] = useNodesState([]);
    const [edges, setEdges, onEdgesChange] = useEdgesState([]);
    
    // Local network: real host/port from browser (no dummy)
    const [displayHost, setDisplayHost] = useState('');
    const [displayPort, setDisplayPort] = useState('');

    // Sync selected GGUF file when model preview dialog opens
    useEffect(() => {
        if (modelPreviewData?.gguf_files?.length) {
            setSelectedPreviewFilename(modelPreviewData.gguf_files[0].filename);
        } else {
            setSelectedPreviewFilename(null);
        }
    }, [modelPreviewData?.repo_id, modelPreviewData?.gguf_files?.length]);

    // Logout flow
    const [showLogoutConfirm, setShowLogoutConfirm] = useState(false);
    const [isLoggingOut, setIsLoggingOut] = useState(false);
    const [logoutBarProgress, setLogoutBarProgress] = useState(0);

    // Network Topology: server node only; devices from API when available
    const [networkNodes, setNetworkNodes, onNetworkNodesChange] = useNodesState([
        {
            id: 'server',
            type: 'input',
            draggable: false,
            connectable: false,
            sourcePosition: Position.Bottom,
            data: {
                label: (
                    <div className="flex flex-col items-center px-4 py-3 rounded-2xl bg-white border border-gray-200 shadow-md shadow-gray-200/60 min-w-[150px]">
                        <div className="w-12 h-12 bg-gray-900 dark:bg-[#2e2e2e] rounded-xl flex items-center justify-center mb-2 shadow-lg shadow-gray-300 dark:shadow-none">
                            <Server size={24} className="text-white" />
                        </div>
                        <div className="font-bold text-gray-900 text-sm">VAF Host</div>
                        <div className="text-[10px] text-gray-500 font-mono mt-0.5">—</div>
                    </div>
                )
            },
            position: { x: 420, y: 40 },
            style: { border: 'none', background: 'transparent', width: 'auto' }
        },
    ]);
    
    const [networkEdges, setNetworkEdges, onNetworkEdgesChange] = useEdgesState([]);

    // User Management: loaded from API when Local Network tab is active (no dummy list)
    /** `status` is PRESENCE (a live WebSocket), `accountActive` is the is_active ACCOUNT flag.
     *  They are separate fields because they were once one, and the edit dialog then wrote
     *  presence back as the account state - saving an offline user deactivated them. */
    const [users, setUsers] = useState<Array<{ id: number; username: string; email?: string; role: string; lastActive: string; status: string; accountActive: boolean; tools: string[]; workflows: string[]; access: string; confirmation_bypass?: boolean; must_change_password?: boolean }>>([]);
    // Starts true: the user table is only drawn on the tab whose first render starts the load,
    // and a first frame reading "no users yet" before that would flash a false empty state.
    const [usersLoading, setUsersLoading] = useState(true);
    const [networkLinkCopied, setNetworkLinkCopied] = useState(false);
    /** LAN URL for other devices (from backend); e.g. https://192.168.1.100:8443 */
    /** From API /api/network/access-url: host, ports (access/backend), url (full URL for copy). */
    const [accessUrlData, setAccessUrlData] = useState<{ host: string | null; port: number; backend_port: number; url: string | null } | null>(null);
    // The access URL has answered at least once (with or without an address): before that the
    // LAN line is a placeholder, after it a missing address says so.
    const [accessUrlResolved, setAccessUrlResolved] = useState(false);
    /** Real runtime status from /api/network/status: did the integrated HTTPS proxy ACTUALLY bind, on
     *  which effective port, the resulting LAN URL, or the bind error — so the tab shows the truth. */
    const [networkStatus, setNetworkStatus] = useState<{ proxy_bound: boolean; effective_https_port: number | null; error: string | null; url: string | null; host: string | null } | null>(null);
    const [userSearch, setUserSearch] = useState('');
    const [showAddUserModal, setShowAddUserModal] = useState(false);
    const [editingUser, setEditingUser] = useState<any>(null);
    const [newUser, setNewUser] = useState({ username: '', email: '', role: 'User', password: '', tools: [] as string[], workflows: [] as string[], createDb: true });
    // Access preset for the Add-User form: pick a level instead of wading through ~95 checkboxes. The
    // presets are computed from the LIVE tool/workflow lists (which include the admin's custom entries),
    // so custom tools are covered automatically. 'custom' reveals the granular grids.
    const [accessPreset, setAccessPreset] = useState<'standard' | 'full' | 'readonly' | 'custom'>('standard');
    const [showNewUserPassword, setShowNewUserPassword] = useState(false);
    // The account whose deletion is being asked about, the count of deletions so far (the list of
    // kept data below the table reads itself again), and a name an old connection still blocks.
    const [deletingUser, setDeletingUser] = useState<any>(null);
    const [endedVersion, setEndedVersion] = useState(0);
    const [silentKeyring, setSilentKeyring] = useState<{ entry?: string; entries?: string[] } | null>(null);
    // Shown once, right after creation, when the server generated the password: it exists
    // nowhere else afterwards (only its hash is stored) and there is no mail delivery.
    const [createdUserCreds, setCreatedUserCreds] = useState<{ username: string; password: string } | null>(null);

    // Security Warning & Restart Animation
    const [showNetworkWarning, setShowNetworkWarning] = useState(false);
    const [isRestarting, setIsRestarting] = useState(false);
    const [showSoulWizard, setShowSoulWizard] = useState(false);

    // Persona State
    const [personaData, setPersonaData] = useState<{identity: any, user_identity?: any, soul: string} | null>(null);
    // Starts true: the two tabs that read it (Persona, Interface) start the fetch on their first
    // render, and a first frame of empty fields before the effect runs would flash.
    const [personaLoading, setPersonaLoading] = useState(true);
    // Only the FIRST load stands as a placeholder; a revisit refetches with the data on screen.
    const personaFirstLoad = personaLoading && !personaData;
    // Date & Time (Interface tab) – synced from user_identity when on interface tab
    const [dateTimeTimezone, setDateTimeTimezone] = useState<string>('');
    const [dateTimeDateFormat, setDateTimeDateFormat] = useState<string>('');
    const [dateTimeTimeFormat, setDateTimeTimeFormat] = useState<string>('');
    const [dateTimeSaving, setDateTimeSaving] = useState(false);

    // User Identity Edit State - Text-based editing
    const [isEditingUserIdentity, setIsEditingUserIdentity] = useState(false);
    const [userIdentityDraft, setUserIdentityDraft] = useState<{
        name: string;
        preferred_language: string;
        city: string;
        country: string;
        main_messenger: string;
        preferences: string;
        dos: string;
        donts: string;
        quiet_hours_enabled: boolean;
        quiet_hours_start: string;
        quiet_hours_end: string;
    } | null>(null);
    const [newTimelineEntryCount, setNewTimelineEntryCount] = useState(0); // Track new entries for animation
    const timelineRef = useRef<HTMLDivElement>(null);

    // Counts the person's edits of the persona fields (name, symbol, soul, date and time). A
    // revisit refetches while the fields stay on screen and editable; an answer that lands
    // after an edit began was read before it, so applying it would put the stored value back
    // over the typing (and a blur would then save that old value). Such an answer is dropped:
    // the fields on screen are newer, and every edit is saved by its own request.
    const personaEditsRef = useRef(0);
    const editPersona = (next: { identity: any, user_identity?: any, soul: string }) => {
        personaEditsRef.current += 1;
        setPersonaData(next);
    };
    // A save's answer is the stored state AFTER the edit: it counts as a change too, so a
    // refetch that started before the save cannot put the old identity (and its change log)
    // back when it lands later.
    const applySavedUserIdentity = (userIdentity: any) => {
        personaEditsRef.current += 1;
        setPersonaData(prev => prev ? { ...prev, user_identity: userIdentity } : prev);
    };
    useEffect(() => {
        if (activeTab === 'persona' || activeTab === 'interface') {
            setPersonaLoading(true);
            const editsAtStart = personaEditsRef.current;
            fetch('/api/user/persona')
                .then(res => res.json())
                .then(data => {
                    if (personaEditsRef.current !== editsAtStart) return;
                    setPersonaData(data);
                })
                .catch(e => console.error("Failed to load persona", e))
                .finally(() => setPersonaLoading(false));
        }
    }, [activeTab]);

    // Sync Date & Time fields from user_identity when Interface tab has persona data
    useEffect(() => {
        if (activeTab !== 'interface' || !personaData?.user_identity) return;
        const ui = personaData.user_identity as { timezone?: string; date_format?: string; time_format?: string };
        setDateTimeTimezone(ui.timezone || '');
        setDateTimeDateFormat(ui.date_format || '');
        setDateTimeTimeFormat(ui.time_format || '');
    }, [activeTab, personaData?.user_identity]);

    useEffect(() => {
        setLocalConfig(config || {});
        setChanged(false);
    }, [config, isOpen]);

    // Open with a specific tab when initialTab is provided; redirect non-admins away from admin-only tabs
    useEffect(() => {
        if (!isOpen) return;
        if (initialTabProp) {
            setActiveTab(initialTabProp);
            return;
        }
        // If non-admin lands on an admin-only tab, redirect to first allowed tab
        const currentCat = CATEGORIES.find(c => c.id === activeTab);
        if (currentCat?.adminOnly && currentUser?.role !== 'admin') {
            const firstAllowed = CATEGORIES.find(c => !c.adminOnly);
            if (firstAllowed) setActiveTab(firstAllowed.id);
        }
    }, [isOpen, initialTabProp, currentUser?.role]);

    // OAuth callback: on return from a successful consent, open the surface that
    // consent belongs to. The account itself is already persisted by the callback,
    // so this is confirmation UI - mail lands on the mail client (whose account
    // panel shows the freshly connected account), cloud on the cloud wizard.
    useEffect(() => {
        if (!isOpen || activeTab !== 'connections') return;
        const params = typeof window !== 'undefined' ? new URLSearchParams(window.location.search) : null;
        if (!params) return;
        if (params.get('cloud_oauth') === 'success') {
            setCloudWizardProvider(params.get('provider') || 'google_drive');
            setShowCloudWizard(true);
        } else if (params.get('email_oauth') === 'success') {
            setShowMailClient(true);
        }
    }, [isOpen, activeTab]);

    // Reset user identity editing state when modal closes
    useEffect(() => {
        if (!isOpen) {
            setIsEditingUserIdentity(false);
            setUserIdentityDraft(null);
        }
    }, [isOpen]);

    // User Identity: Start editing - convert arrays to newline-separated text
    const startEditingUserIdentity = () => {
        if (!personaData?.user_identity) return;
        const ui = personaData.user_identity;
        setUserIdentityDraft({
            name: ui.name || '',
            preferred_language: ui.preferred_language || '',
            city: ui.city || '',
            country: ui.country || '',
            main_messenger: ui.main_messenger || '',
            preferences: (ui.preferences || []).join('\n'),
            dos: (ui.dos || []).join('\n'),
            donts: (ui.donts || []).join('\n'),
            quiet_hours_enabled: !!(ui as { quiet_hours_enabled?: boolean }).quiet_hours_enabled,
            quiet_hours_start: (ui as { quiet_hours_start?: string }).quiet_hours_start || '',
            quiet_hours_end: (ui as { quiet_hours_end?: string }).quiet_hours_end || '',
        });
        setIsEditingUserIdentity(true);
    };

    // User Identity: Save changes - convert text back to arrays
    const saveUserIdentity = async () => {
        if (!userIdentityDraft) return;

        // Parse text back to arrays (split by newline, filter empty)
        const parseList = (text: string) => text.split('\n').map(s => s.trim()).filter(s => s.length > 0);

        const rawMain = (userIdentityDraft.main_messenger || '').trim().toLowerCase();
        const main_messenger = MAIN_MESSENGERS.some(m => m.id === rawMain) ? rawMain : null;
        // Empty means CLEAR, and it has to travel as an empty string. The server treats
        // "absent" as "leave alone" (anything else lets a partial request wipe fields it
        // never mentioned - that is how closing the update dialog erased six of them), so
        // `undefined` or `null` here would silently make these fields impossible to empty.
        const updateData = {
            name: userIdentityDraft.name.trim() || undefined,
            preferred_language: userIdentityDraft.preferred_language.trim() || undefined,
            city: userIdentityDraft.city.trim(),
            country: userIdentityDraft.country.trim(),
            main_messenger: (main_messenger ?? '') as string,
            preferences: parseList(userIdentityDraft.preferences),
            dos: parseList(userIdentityDraft.dos),
            donts: parseList(userIdentityDraft.donts),
            quiet_hours_enabled: userIdentityDraft.quiet_hours_enabled,
            quiet_hours_start: userIdentityDraft.quiet_hours_start.trim() || null,
            quiet_hours_end: userIdentityDraft.quiet_hours_end.trim() || null,
        };

        // Get current change_log length to calculate how many new entries were added
        const prevChangeLogLength = personaData?.user_identity?.change_log?.length ?? 0;

        try {
            const res = await fetch('/api/user/user-identity', {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(updateData)
            });
            if (res.ok) {
                const data = await res.json();
                applySavedUserIdentity(data.user_identity);

                // Calculate new entries and trigger animation
                const newLength = data.user_identity?.change_log?.length ?? 0;
                const addedCount = newLength - prevChangeLogLength;
                if (addedCount > 0) {
                    setNewTimelineEntryCount(addedCount);
                    // Scroll timeline to top after a brief delay to let React render
                    setTimeout(() => {
                        timelineRef.current?.scrollTo({ top: 0, behavior: 'smooth' });
                    }, 50);
                    // Clear animation flag after animation completes
                    setTimeout(() => setNewTimelineEntryCount(0), 1500);
                }
            }
        } catch (e) {
            console.error("Failed to save user identity", e);
        }
        setIsEditingUserIdentity(false);
        setUserIdentityDraft(null);
    };

    // User Identity: Cancel editing
    const cancelEditingUserIdentity = () => {
        setIsEditingUserIdentity(false);
        setUserIdentityDraft(null);
    };

    // Date & Time (Interface tab): save timezone, date_format, time_format to user_identity
    const saveDateTimeSettings = async () => {
        setDateTimeSaving(true);
        try {
            const res = await fetch('/api/user/user-identity', {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                // Empty string, not undefined: an absent field means "leave alone" on the
                // server, so these three could never be cleared again (see the persona form).
                body: JSON.stringify({
                    timezone: dateTimeTimezone.trim(),
                    date_format: dateTimeDateFormat.trim(),
                    time_format: dateTimeTimeFormat.trim(),
                }),
            });
            if (res.ok) {
                const data = await res.json();
                applySavedUserIdentity(data.user_identity);
            }
        } catch (e) {
            console.error('Failed to save date/time settings', e);
        } finally {
            setDateTimeSaving(false);
        }
    };

    // Local network: real host/port from browser
    useEffect(() => {
        if (typeof window === 'undefined') return;
        setDisplayHost(window.location.hostname || '');
        // An empty port is the scheme's own (80, 443): nothing to show.
        setDisplayPort(window.location.port || '');
    }, [isOpen]);

    // Network map: poll the active connections and render every NON-localhost device as a node around the
    // VAF host — with its real IP + the logged-in user's name + a device-type icon. localhost IS the host,
    // so it isn't shown as a separate device. Polls fast while the map modal is open, slowly otherwise.
    useEffect(() => {
        if (!isOpen || (activeTab !== 'local_network' && !showNetworkModal)) return;
        const apiBase = typeof window !== 'undefined' ? (document.location.origin || '') : '';
        let cancelled = false;
        const hostLabel = (
            <div className="flex flex-col items-center px-4 py-3 rounded-2xl bg-white border border-gray-200 shadow-md shadow-gray-200/60 min-w-[150px]">
                <div className="w-12 h-12 bg-gray-900 dark:bg-[#2e2e2e] rounded-xl flex items-center justify-center mb-2 shadow-lg shadow-gray-300 dark:shadow-none">
                    <Server size={24} className="text-white" />
                </div>
                <div className="font-bold text-gray-900 text-sm">VAF Host</div>
                <div className="text-[10px] text-gray-500 font-mono mt-0.5">{displayHost || 'localhost'}{displayPort && displayPort !== '80' && displayPort !== '443' ? `:${displayPort}` : ''}</div>
            </div>
        );
        const poll = () => {
            fetch(`${apiBase}/api/network/connections`, { credentials: 'include' })
                .then((r) => (r.ok ? r.json() : []))
                .then((conns: any[]) => {
                    if (cancelled || !Array.isArray(conns)) return;
                    const isLocal = (ip: string) => !ip || ['127.0.0.1', '::1', 'localhost', 'unknown'].includes(ip);
                    const byIp = new Map<string, any>();
                    conns.forEach((c) => {
                        if (isLocal(c.ip)) return;
                        const prev = byIp.get(c.ip);
                        if (!prev || (c.last_active || 0) > (prev.last_active || 0)) byIp.set(c.ip, c);
                    });
                    const devices = Array.from(byIp.values());
                    // Tidy top-down topology: the VAF Host sits on top and its connected devices fan out in a
                    // row beneath it. Edges run host-bottom -> device-top (smoothstep) so a link never cuts
                    // through a node box. (The old radial layout placed a device directly above the host and
                    // the straight edge sliced vertically through both cards.) Both nodes use a transparent
                    // wrapper so only the styled card shows, and connection handles are hidden via CSS.
                    const cx = 420, hostY = 40, deviceY = 320, spacing = 210;
                    const n = devices.length;
                    const hostNode = {
                        id: 'server', type: 'input', draggable: false, connectable: false,
                        position: { x: cx, y: hostY }, sourcePosition: Position.Bottom,
                        style: { border: 'none', background: 'transparent', width: 'auto' },
                        data: { label: hostLabel },
                    };
                    const deviceNodes = devices.map((d, i) => {
                        const dt = String(d.device_type || 'unknown');
                        const Icon = dt === 'mobile' ? Smartphone : dt === 'tablet' ? Laptop : Monitor;
                        const cls = dt === 'mobile' ? 'bg-pink-100 text-pink-600 border-pink-200'
                            : dt === 'tablet' ? 'bg-purple-100 text-purple-600 border-purple-200'
                                : 'bg-green-100 text-green-600 border-green-200';
                        return {
                            id: `dev-${d.ip}`,
                            draggable: false, connectable: false,
                            position: { x: cx + (i - (n - 1) / 2) * spacing, y: deviceY },
                            targetPosition: Position.Top,
                            style: { border: 'none', background: 'transparent', width: 'auto' },
                            data: { label: (
                                <div className="relative flex flex-col items-center px-4 py-3 rounded-2xl bg-white border border-gray-200 shadow-md shadow-gray-200/60 min-w-[140px]">
                                    <span className="absolute top-2.5 right-2.5 w-2 h-2 rounded-full bg-green-500 ring-2 ring-green-100 animate-pulse" title="online" />
                                    <div className={cn('w-11 h-11 rounded-xl flex items-center justify-center mb-2 border', cls)}><Icon size={20} /></div>
                                    <div className="text-xs font-semibold text-gray-800 max-w-[130px] truncate">{d.username || '—'}</div>
                                    <div className="text-[10px] text-gray-500 font-mono mt-0.5">{d.ip}</div>
                                </div>
                            ) },
                        };
                    });
                    setNetworkNodes([hostNode, ...deviceNodes]);
                    setNetworkEdges(devices.map((d) => ({
                        id: `e-${d.ip}`, source: 'server', target: `dev-${d.ip}`,
                        type: 'smoothstep', animated: false,
                        style: { stroke: '#60a5fa', strokeWidth: 2.5 },
                    })));
                })
                .catch(() => {});
        };
        poll();
        const interval = setInterval(poll, showNetworkModal ? 4000 : 15000);
        return () => { cancelled = true; clearInterval(interval); };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [isOpen, activeTab, showNetworkModal, displayHost, displayPort]);

    // ONE loader for the user table. There were four fetch('/api/users') copies, and only the
    // first applied the row mapping - after any create/update/delete the list was raw API
    // shape, so `status` vanished and the edit modal read every account as deactivated.
    const loadUsers = useCallback(() => {
        setUsersLoading(true);
        fetch('/api/users')
            .then((res) => (res.ok ? res.json() : []))
            .then((data) => {
                if (!Array.isArray(data)) { setUsers([]); return; }
                // Two DIFFERENT truths, kept in two fields on purpose (live defect: they were
                // one). `status` is PRESENCE - a live WebSocket - and feeds the table's Status
                // column. `accountActive` is the is_active ACCOUNT flag - may this user sign in -
                // and feeds the edit modal's Account Status row. Writing presence into is_active
                // meant "edit any offline user + Save" silently deactivated their account.
                setUsers(data.map((u: any) => ({
                    ...u,
                    status: u.online ? 'active' : 'inactive',
                    accountActive: u.is_active !== false,
                    lastActive: u.online
                        ? tCommon('now')
                        : (u.last_login ? new Date(u.last_login).toLocaleString() : '—'),
                })));
            })
            .catch(() => setUsers([]))
            .finally(() => setUsersLoading(false));
    }, [tCommon]);

    // Fetch local network users when tab is active
    useEffect(() => {
        // 'advanced' needs the list too: the hands-off self-switch reads the
        // admin's own row from it.
        if (!isOpen || (activeTab !== 'local_network' && activeTab !== 'advanced')) return;
        loadUsers();
    }, [isOpen, activeTab, loadUsers]);

    // Apply the chosen access preset to the new user's tool/workflow lists (covers custom tools
    // too); 'custom' keeps the manual grid selection. Over pickerTools, not tools: the coder's
    // names arrive in a later render.
    const reapplyNewUserPreset = useAccessPreset(accessPreset, pickerTools, workflows,
        (resolved) => setNewUser(prev => ({ ...prev, tools: resolved.tools, workflows: resolved.workflows })));

    // Edit User: same preset mechanic, applied to the user being edited. Reset to 'custom' on open (below)
    // so the admin first sees the user's CURRENT tools/workflows, then can re-pick a preset or fine-tune.
    const [editAccessPreset, setEditAccessPreset] = useState<AccessPreset>('custom');
    // Edit User reset feedback (must be declared BEFORE the `if (!isOpen) return null` early return —
    // hooks have to run on every render or React throws "rendered more hooks than previous render").
    const [pwResetTemp, setPwResetTemp] = useState<string | null>(null);
    const [twoFaResetDone, setTwoFaResetDone] = useState(false);
    // How many sessions "Sign out everywhere" ended for the user on screen (null: not done).
    const [signedOutCount, setSignedOutCount] = useState<number | null>(null);
    // ONE way to open the user editor. Two entry points (table row, detail modal) each carried
    // their own reset list and the detail modal's was empty, so a preset picked for the PREVIOUS
    // user stayed selected and the effect below rewrote the newly opened user's tools to that
    // preset before the admin ever saw their real ones - a silent permission rewrite, same class
    // as the save that silently deactivated accounts. A stale temporary password from another
    // user was displayed in the same way.
    const openUserEditor = useCallback((user: any) => {
        setEditingUser(user);
        setEditAccessPreset('custom');
        setPwResetTemp(null);
        setTwoFaResetDone(false);
        setSignedOutCount(null);
    }, []);
    useAccessPreset(editAccessPreset, pickerTools, workflows,
        (resolved) => setEditingUser((prev: any) => prev ? { ...prev, tools: resolved.tools, workflows: resolved.workflows } : prev),
        editingUser?.id);

    // VAF version for the About tab — single source of truth is the backend
    // /api/version endpoint, which returns vaf/version.py. Never hardcode here.
    useEffect(() => {
        if (!isOpen || activeTab !== 'about') return;
        fetch('/api/version')
            .then((res) => (res.ok ? res.json() : null))
            .then((data) => { if (data?.version) setAppVersion(data.version); })
            .catch(() => {});
    }, [isOpen, activeTab]);

    // Poll the REAL runtime status of LAN hosting (did the integrated proxy actually bind, on which port,
    // or fail) so the tab shows the truth instead of a config-derived assumption. Polls while the tab is
    // open + hosting enabled, so it updates after enable once the proxy binds (or surfaces a bind error).
    useEffect(() => {
        if (!isOpen || activeTab !== 'local_network') return;
        if (!localConfig.local_network_enabled) { setNetworkStatus(null); return; }
        const apiBase = typeof window !== 'undefined' ? (document.location.origin || '') : '';
        let cancelled = false;
        const poll = () => {
            fetch(`${apiBase}/api/network/status`, { credentials: 'include' })
                .then((res) => (res.ok ? res.json() : null))
                .then((data) => { if (!cancelled && data) setNetworkStatus(data); })
                .catch(() => {});
        };
        poll();
        const id = setInterval(poll, 3000);
        return () => { cancelled = true; clearInterval(id); };
    }, [isOpen, activeTab, localConfig.local_network_enabled]);

    // Fetch LAN access URL from backend (IP for other devices); use same-origin so it works behind proxy (8443)
    useEffect(() => {
        if (!isOpen || activeTab !== 'local_network') return;
        const apiBase = typeof window !== 'undefined' ? (document.location.origin || '') : '';
        fetch(`${apiBase}/api/network/access-url`, { credentials: 'include' })
            .then((res) => (res.ok ? res.json() : {}))
            .then((data: { host?: string | null; port?: number; backend_port?: number; url?: string | null }) => {
                if (data.host !== undefined || data.url !== undefined)
                    setAccessUrlData({
                        host: data.host ?? null,
                        port: data.port ?? 8443,
                        backend_port: data.backend_port ?? 8001,
                        url: data.url ?? null,
                    });
                else
                    setAccessUrlData(null);
            })
            .catch(() => setAccessUrlData(null))
            .finally(() => setAccessUrlResolved(true));
    }, [isOpen, activeTab]);

    // Reset fetching state when apiModels update
    useEffect(() => {
        setFetchingProvider(null);
    }, [apiModels]);

    // Same-origin /api so Next.js rewrite proxies to backend (no CORS)
    const memoryApiBase = typeof window !== 'undefined' ? '' : (process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8001');

    // Fetch memory stats when modal opens
    useEffect(() => {
        if (isOpen && localConfig.memory_enabled) {
            fetch(`${memoryApiBase}/api/memory/stats`)
                .then(res => res.json())
                .then(data => setMemoryStats(data))
                .catch(() => setMemoryStats(null));
        }
    }, [isOpen, localConfig.memory_enabled, memoryApiBase]);


    const clearMemoryTagResults = useMemoryStore((st) => st.clearTagResults);
    useEffect(() => {
        if (showMemoryModal) {
            void fetchMemoryGraphAll();
        } else {
            // The preview shows the graph without the panels that would clear a
            // pinned tag, so closing it must not leave highlights behind.
            clearMemoryTagResults();
        }
    }, [showMemoryModal, fetchMemoryGraphAll, clearMemoryTagResults]);

    // Close the skills editor once the backend confirms a create/update/delete.
    // (A blocked save sends skill_error instead, leaving the editor open with findings.)
    useEffect(() => {
        setSkillsEditor(null);
    }, [skillSavedTick]);

    // Whare Wananga runs in flight, polled while the tools modal is open.
    // Deliberate: a polled route rather than a WebSocket frame. This indicator
    // lives inside a modal the reader has deliberately opened, not a machine-wide
    // banner, and a new live-view frame would cost a late-joiner handshake plus
    // the wire-type guards for a view that is invisible almost all of the time.
    useEffect(() => {
        if (!showToolsModal) { setActiveRuns([]); return; }
        const base = apiBase || (typeof window !== 'undefined' ? document.location.origin : '');
        let alive = true;
        let timer: ReturnType<typeof setTimeout> | undefined;
        const poll = async () => {
            try {
                const r = await fetch(`${base}/api/whare_wananga/active_runs`, { credentials: 'include' });
                const d = r.ok ? await r.json() : null;
                if (alive) setActiveRuns(Array.isArray(d?.runs) ? d.runs : []);
            } catch { /* the header simply stays empty */ }
            if (alive) timer = setTimeout(poll, 2000);
        };
        poll();
        return () => { alive = false; if (timer) clearTimeout(timer); };
    }, [showToolsModal, apiBase]);

    // Stacked Escape Key Handling
    useEffect(() => {
        const handleKeyDown = (e: KeyboardEvent) => {
            if (e.key === 'Escape') {
                // Escape is ONE step back, never a jump to the bottom: the
                // archive stacks three levels deep (window -> a chat -> a
                // dialog about that chat), and closing the lot from the
                // innermost one loses the reader's place for a keypress they
                // meant as "not this". Highest z-index first, like the rest of
                // this stack.
                if (archiveToDelete) {
                    setArchiveToDelete(null);
                    e.stopPropagation();
                    return;
                }
                if (usageDay) {
                    setUsageDay(null);
                    e.stopPropagation();
                    return;
                }
                if (openPrice) {
                    setOpenPrice(null);
                    e.stopPropagation();
                    return;
                }
                if (showArchive && archiveOpenId) {
                    setArchiveOpenId(null);
                    setArchiveJump(null);
                    e.stopPropagation();
                    return;
                }
                if (showArchive) {
                    setShowArchive(false);
                    e.stopPropagation();
                    return;
                }
                // ConfirmDialog is absent from this stack on purpose: it registers
                // an Escape layer at level 80 in the shared registry, which answers
                // the press and stops it there, so it always answers before this
                // handler. A branch here would be dead code that reads like a live
                // one. This whole stack is the largest site not yet converted to
                // that registry (see the Escape section in docs/web-ui/WEB_UI.md).
                // Check topmost modal first
                if (codeModal) {
                    setCodeModal(null);
                    e.stopPropagation();
                    return;
                }
                // Editor sits above the visualizer — close it first, keeping the flow behind.
                if (workflowCreator) {
                    setWorkflowCreator(null);
                    e.stopPropagation();
                    return;
                }
                if (skillsEditor) {
                    setSkillsEditor(null);
                    e.stopPropagation();
                    return;
                }
                if (workflowModal) {
                    setWorkflowModal(null);
                    e.stopPropagation();
                    return;
                }
                if (showMemoryModal) {
                    setShowMemoryModal(false);
                    e.stopPropagation();
                    return;
                }
                if (showCreateAutomationModal) {
                    setShowCreateAutomationModal(false);
                    e.stopPropagation();
                    return;
                }
                if (showUserIdentityModal) {
                    setShowUserIdentityModal(false);
                    setIsEditingUserIdentity(false);
                    setUserIdentityDraft(null);
                    e.stopPropagation();
                    return;
                }
                if (showToolsModal) {
                    setShowToolsModal(false);
                    e.stopPropagation();
                    return;
                }
                if (showMcpModal) {
                    setShowMcpModal(false);
                    e.stopPropagation();
                    return;
                }
                if (showWorkflowsModal) {
                    setShowWorkflowsModal(false);
                    e.stopPropagation();
                    return;
                }
                if (showSkillsModal) {
                    setShowSkillsModal(false);
                    e.stopPropagation();
                    return;
                }
                if (showTrustedSourcesModal) {
                    setShowTrustedSourcesModal(false);
                    e.stopPropagation();
                    return;
                }
                if (showUpdateRepairModal) {
                    setShowUpdateRepairModal(false);
                    e.stopPropagation();
                    return;
                }
                if (showCloudDashboard) {
                    setShowCloudDashboard(false);
                    e.stopPropagation();
                    return;
                }
                if (showCalendarDashboard) {
                    setShowCalendarDashboard(false);
                    e.stopPropagation();
                    return;
                }
                if (showCalendarWizard) {
                    setShowCalendarWizard(false);
                    setCalendarWizardProvider(undefined);
                    e.stopPropagation();
                    return;
                }
                // Finally close settings
                if (isOpen) {
                    onClose();
                }
            }
        };

        if (isOpen) {
            window.addEventListener('keydown', handleKeyDown);
        }
        return () => window.removeEventListener('keydown', handleKeyDown);
    }, [isOpen, codeModal, workflowCreator, skillsEditor, workflowModal, showMemoryModal, showCreateAutomationModal, showUserIdentityModal, showToolsModal, showMcpModal, showWorkflowsModal, showSkillsModal, showTrustedSourcesModal, showUpdateRepairModal, showCloudDashboard, showCalendarDashboard, showCalendarWizard, showArchive, archiveOpenId, archiveToDelete, usageDay, openPrice, onClose]);

    // When automation calendar is opened from Settings, request notes/todos so they are loaded
    useEffect(() => {
        if (showCreateAutomationModal) onOpenAutomationCalendar?.();
    }, [showCreateAutomationModal, onOpenAutomationCalendar]);

    // When Tools modal opens, request fresh tool list once (e.g. after restarting VAF with PyGithub)
    const prevShowToolsModal = useRef(false);
    useEffect(() => {
        if (showToolsModal && !prevShowToolsModal.current && onRefreshTools) onRefreshTools();
        prevShowToolsModal.current = showToolsModal;
    }, [showToolsModal, onRefreshTools]);

    const handleLogoutYes = useCallback(() => {
        setShowLogoutConfirm(false);
        setLogoutBarProgress(0);
        setIsLoggingOut(true);
        const base = apiBase || (typeof window !== 'undefined' ? '' : 'http://localhost:8001');
        // Before the request: the server closes the sockets, and a tab can notice before the answer
        // arrives here. The sign-in page then does not say that the session ended.
        markOwnSignOut();
        fetch(`${base}/api/auth/logout`, { method: 'POST', credentials: 'include' })
            .then((res) => {
                if (!res.ok) clearOwnSignOut();
                setTimeout(() => {
                    setIsLoggingOut(false);
                    setLogoutBarProgress(0);
                    onLogout?.();
                }, 1500);
            })
            .catch(() => {
                clearOwnSignOut();
                setIsLoggingOut(false);
                setLogoutBarProgress(0);
                onLogout?.();
            });
    }, [apiBase, onLogout]);

    // Animate logout progress bar 0 → 100% over 1500ms while token is invalidated
    useEffect(() => {
        if (!isLoggingOut) return;
        setLogoutBarProgress(0);
        const start = requestAnimationFrame(() => {
            setLogoutBarProgress(100);
        });
        return () => cancelAnimationFrame(start);
    }, [isLoggingOut]);

    // After an edit saved from the visualizer completes, re-fetch the workflow so the flow
    // visualization behind the editor reflects the new definition. MUST be declared before the
    // `if (!isOpen) return null` early return below — otherwise the hook count changes when the
    // modal opens (React #310 "Rendered more hooks than during the previous render").
    const prevWorkflowSavingRef = useRef(isWorkflowSaving);
    const [vizNeedsRefresh, setVizNeedsRefresh] = useState(false);
    useEffect(() => {
        const wasSaving = prevWorkflowSavingRef.current;
        prevWorkflowSavingRef.current = isWorkflowSaving;
        if (wasSaving && !isWorkflowSaving && vizNeedsRefresh) {
            setVizNeedsRefresh(false);
            if (!workflowBackendError && workflowModal?.id) {
                handleViewWorkflow({ id: workflowModal.id, is_custom: workflowModal.is_custom });
            }
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [isWorkflowSaving, vizNeedsRefresh, workflowBackendError]);

    const dialogRef = useRef<HTMLDivElement>(null);
    useDialogFocus(dialogRef, isOpen);

    if (!isOpen) return null;

    const handleChange = (key: string, value: any) => {
        setLocalConfig((prev: any) => {
            const next = { ...prev, [key]: value };
            // Auto-fetch model list when an API key looks complete (length > 20)
            if (key.startsWith('api_key_') && typeof value === 'string' && value.length > 20) {
                const provider = key.replace('api_key_', '');
                // LLM providers only - never add 'elevenlabs' here (speech-only
                // vendor; a model fetch against it would always fail).
                const dynamicProviders = ['veyllo', 'openai', 'anthropic', 'google', 'openrouter', 'deepseek'];
                const prevKey = prev[key] || '';
                // Only trigger when key changes from empty/short to long (not on every keystroke)
                if (dynamicProviders.includes(provider) && prevKey.length <= 20) {
                    setTimeout(() => {
                        setFetchingProvider(provider);
                        onFetchApiModels(provider, value);
                    }, 0);
                }
            }
            return next;
        });
        setChanged(true);
    };

    const handleDiscordComplete = async (discordConfig: DiscordConfig) => {
        handleChange('discord_config', discordConfig);
        setShowDiscordWizard(false);
        // Persist immediately and start the bridge so it shows as connected
        const merged = { ...config, discord_config: discordConfig };
        onSave(merged);
        // Brief delay so save_config is processed before we start the bridge
        await new Promise(r => setTimeout(r, 400));
        try {
            const base = apiBase || '';
            await fetch(`${base}/api/discord/start`, { method: 'POST', credentials: 'include' });
        } catch (e) {
            console.error('Discord bridge start failed:', e);
        }
    };

    const handleTelegramComplete = async (telegramConfig: TelegramConfig) => {
        // IMPORTANT: Keep whitelist entries that were created in the wizard via API
        // (telegram/whitelist-add) and avoid overwriting them with an incomplete local object.
        let serverTelegramConfig: any = null;
        try {
            const fullRes = await fetch(apiBase ? `${apiBase}/api/config` : '/api/config', { credentials: 'include' });
            const fullCfg = fullRes.ok ? await fullRes.json() : null;
            serverTelegramConfig = fullCfg?.telegram_config && typeof fullCfg.telegram_config === 'object'
                ? fullCfg.telegram_config
                : null;
        } catch {
            serverTelegramConfig = null;
        }

        const merged = {
            ...(serverTelegramConfig || localConfig.telegram_config || {}),
            ...telegramConfig,
            whitelist: (serverTelegramConfig?.whitelist ?? localConfig.telegram_config?.whitelist ?? []),
            relay_whitelist: (serverTelegramConfig?.relay_whitelist ?? localConfig.telegram_config?.relay_whitelist ?? []),
        };

        handleChange('telegram_config', merged);
        setShowTelegramWizard(false);
        // Persist immediately so the connection stays after closing/reopening the modal
        onSave({ ...config, telegram_config: merged });
        // Start bridge after save so status does not stay "Disconnected"
        try {
            await new Promise(r => setTimeout(r, 400));
            const base = apiBase || '';
            await fetch(`${base}/api/telegram/start`, { method: 'POST', credentials: 'include' });
        } catch (e) {
            console.error('Telegram bridge start failed:', e);
        }
        // Refetch to get latest whitelist from API; keep merged so connection stays visible
        fetch(apiBase ? `${apiBase}/api/config` : '/api/config', { credentials: 'include' })
            .then((r) => r.ok ? r.json() : null)
            .then((full) => {
                setLocalConfig((prev: any) => ({
                    ...prev,
                    telegram_config: {
                        ...(prev.telegram_config || {}),
                        whitelist: full?.telegram_config?.whitelist ?? prev.telegram_config?.whitelist,
                    },
                }));
            })
            .catch(() => {});
    };

    const handleViewCode = async (name: string) => {
        try {
            const res = await fetch(`/api/tools/${encodeURIComponent(name)}/source`);
            if (!res.ok) {
                const text = await res.text();
                alert(`API Error ${res.status}: ${text}`);
                return;
            }
            const data = await res.json();
            if (data.code) {
                setTrainStatus(null);
                setCodeModal({ name, code: data.code });
            } else {
                alert("Could not load code: " + (data.error || "Unknown error"));
            }
        } catch (e) {
            console.error(e);
            alert("Failed to fetch code: " + String(e));
        }
    };

    // Whare Wananga: request a training pass for a (not-yet-learned) tool. The runner is
    // not implemented yet -- the backend stub records the request and acknowledges.
    const handleTrainTool = async (name: string) => {
        if (!name) return;
        setTrainStatus('requesting');
        try {
            const res = await fetch(`/api/whare_wananga/train/${encodeURIComponent(name)}`, { method: 'POST' });
            const data = await res.json().catch(() => ({}));
            setTrainStatus((data && data.message) || (res.ok ? 'Training requested' : 'Request failed'));
        } catch (e) {
            console.error(e);
            setTrainStatus('Request failed');
        }
    };

    // Transform the API/visualizer workflow shape into the WorkflowCreator's initialData shape.
    const buildWorkflowEditorData = (data: any) => ({
        name:        data.name        ?? '',
        description: data.description ?? '',
        triggers:    data.triggers    ?? [],
        steps: (data.steps ?? []).map((s: { name: string; type: string; code: string }) => {
            let input = '';
            try { input = JSON.parse(s.code).input ?? ''; } catch { /* raw */ }
            return { input, tool: s.type, description: s.name };
        }),
    });

    // Open the editor for the workflow currently shown in the visualizer modal.
    // The visualizer stays mounted behind the editor (dimmed by the editor's
    // backdrop) so the user can see the result the moment editing is done.
    const handleEditWorkflowFromModal = () => {
        if (!workflowModal) return;
        setWorkflowCreator({
            workflowId: workflowModal.id,
            initialData: buildWorkflowEditorData(workflowModal),
        });
    };

    // (The workflow-saving viz-refresh hooks were moved ABOVE the `if (!isOpen) return null`
    //  early return — see Rules of Hooks. They must run on every render.)

    const handleViewWorkflow = async (wf: { id: string; is_custom?: boolean }) => {
        try {
            // Using ID (filename) is safer than name
            const res = await fetch(`/api/workflows/${encodeURIComponent(wf.id)}`);
            if (!res.ok) throw new Error(await res.text());
            const data = await res.json();
            
            // Build ReactFlow Nodes
            const newNodes = (data.steps || []).map((step: any, idx: number) => ({
                id: step.id,
                type: 'default', // Built-in node type
                data: { label: step.name, code: step.code },
                position: { x: 250, y: idx * 120 + 50 },
                style: { 
                    background: '#fff', 
                    // Highlight first node by default
                    border: idx === 0 ? '2px solid #9333ea' : '1px solid #e5e7eb', 
                    borderRadius: '12px', 
                    padding: '12px',
                    width: 250,
                    fontSize: '13px',
                    fontWeight: 500,
                    // Add glow to first node
                    boxShadow: idx === 0 ? '0 0 0 4px rgba(147, 51, 234, 0.2)' : '0 4px 6px -1px rgb(0 0 0 / 0.1)'
                },
                // Vertical layout
                sourcePosition: Position.Bottom,
                targetPosition: Position.Top,
            }));
            
            // Build Edges
            const newEdges = (data.steps || []).slice(0, -1).map((step: any, idx: number) => ({
                id: `e${idx}-${idx+1}`,
                source: step.id,
                target: data.steps[idx+1].id,
                animated: true,
                style: { stroke: '#9333ea', strokeWidth: 2 }, // Purple
                markerEnd: { type: MarkerType.ArrowClosed, color: '#9333ea' },
            }));

            setNodes(newNodes);
            setEdges(newEdges);
            setWorkflowModal({ ...data, id: data.id ?? wf.id, is_custom: wf.is_custom ?? false, selectedCode: data.steps[0]?.code || "// Select a step to view details" });
        } catch (e) {
            console.error(e);
            alert("Failed to load workflow: " + String(e));
        }
    };
    
    const onNodeClick = (_: any, clickedNode: any) => {
        setWorkflowModal((prev: any) => ({ ...prev, selectedCode: clickedNode.data.code }));
        
        // Highlight selected node
        setNodes((nds) =>
            nds.map((node) => {
                const isSelected = node.id === clickedNode.id;
                return {
                    ...node,
                    style: {
                        ...node.style,
                        border: isSelected ? '2px solid #9333ea' : '1px solid #e5e7eb',
                        boxShadow: isSelected ? '0 0 0 4px rgba(147, 51, 234, 0.2)' : '0 4px 6px -1px rgb(0 0 0 / 0.1)'
                    },
                };
            })
        );
    };

    const handleSave = () => {
        const networkChanged = localConfig.local_network_enabled !== (config?.local_network_enabled || false);
        // WHICH keys changed has to be read BEFORE the save, because `config` is what the
        // save replaces. Only these are checked against their provider afterwards: a save
        // touching an unrelated setting must not re-interrogate six providers.
        const changedKeys = Object.keys(localConfig)
            .filter(k => k.startsWith('api_key_'))
            .filter(k => String(localConfig[k] || '').trim())
            .filter(k => String(localConfig[k] || '') !== String((config as any)?.[k] || ''))
            .map(k => k.slice('api_key_'.length));

        onSave(localConfig);
        // A save is the one moment the stored-key state is guaranteed to have changed, and
        // it is not visible from anything this component already watches: the keys go into
        // the encrypted store, so nothing in the config that comes back reflects them.
        refreshStoredKeys();
        if (changedKeys.length) checkApiKeys(changedKeys);

        // SAVING DOES NOT CLOSE THIS. Closing is the user's action - ESC
        // or a click outside - and conflating it with "apply" costs them the result: a key
        // check reports back into this panel, and a panel that has closed cannot report
        // anything. The network branch still closes, because that path restarts the backend
        // and the window it belongs to is going away regardless.
        if (networkChanged) {
            setIsRestarting(true);
            setTimeout(() => {
                setIsRestarting(false);
                onClose();
            }, 5000);
        }
    };

    const handleSearchHF = () => {
        const query = hfQuery.trim() || "text-generation";
        window.open(`https://huggingface.co/models?pipeline_tag=text-generation&sort=downloads&search=${encodeURIComponent(query)}`, '_blank');
    };

    const handleFetchModels = (provider: string) => {
        // The form field only carries a key while the user is typing a NEW one - a stored
        // key never travels to the browser. An empty payload key is fine: the server
        // resolves the stored one itself. The refusal below is only for the case where
        // neither exists, which the state endpoint can tell us.
        const apiKey = localConfig[`api_key_${provider}`] || '';
        const stored = storedKeys !== null && storedKeys !== 'error' && storedKeys[provider] === true;
        if (!apiKey && !stored) {
            alert(`Please enter an API Key for ${provider} first.`);
            return;
        }
        setFetchingProvider(provider);
        onFetchApiModels(provider, apiKey);
    };

    const handleCreateUser = async () => {
        if (presetSaveBlocked(accessPreset, toolUniverse.state)) return;
        if (!newUser.username) {
            alert(tNames('nameMissing'));
            return;
        }

        try {
            const res = await fetch('/api/users', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    username: newUser.username,
                    password: newUser.password,
                    email: newUser.email,
                    role: newUser.role,
                    tools: newUser.tools,
                    workflows: newUser.workflows,
                    create_db: newUser.createDb
                })
            });

            if (res.ok) {
                // The generated password travels back EXACTLY ONCE (the server keeps only its
                // hash). This body used to go unread: the form advertised "auto-generated if
                // empty", the account was created, and the only credential for it was dropped
                // on the floor - the new user could not sign in until an admin ran a separate
                // password reset.
                const created = await res.json().catch(() => null);
                const tempPassword = created?.temporary_password || null;
                if (tempPassword) {
                    // The name as it was stored: trimmed, and in one Unicode form.
                    setCreatedUserCreds({ username: created.username || newUser.username, password: tempPassword });
                }
                setShowAddUserModal(false);
                loadUsers();

                // Reset form to the Standard preset. Never to an empty list, which is stored as
                // NO restriction, and never resolved here: this handler holds the lists of the
                // render that sent the request, and the coder's names may have arrived since.
                // reapply resolves on the next render, also when the preset already was
                // 'standard' (setting it again would not run the preset hook).
                setNewUser(prev => ({ username: '', email: '', role: 'User', password: '', tools: prev.tools, workflows: prev.workflows, createDb: true }));
                setAccessPreset('standard');
                reapplyNewUserPreset();
                setShowNewUserPassword(false);
            } else {
                const err = await res.json().catch(() => ({}));
                // Its own dialog: the way out is an old connection that is removed right there.
                if (err?.code === 'keyring_silent') { setSilentKeyring(err); return; }
                alert(passwordRefusal(err) || storeRefusal(err) || codedText(tNames, err, tNames('createFailed')));
            }
        } catch (error) {
            console.error('Error creating user:', error);
            alert(tNames('createFailed'));
        }
    };

    const handleUpdateUser = async () => {
        if (!editingUser || presetSaveBlocked(editAccessPreset, toolUniverse.state)) return;

        try {
            const res = await fetch(`/api/users/${editingUser.id}`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    email: editingUser.email,
                    role: editingUser.role,
                    is_active: editingUser.accountActive !== false,
                    tools: editingUser.tools || [],
                    workflows: editingUser.workflows || [],
                    confirmation_bypass: editingUser.confirmation_bypass ?? false,
                })
            });

            if (res.ok) {
                setEditingUser(null);
                loadUsers();
            } else {
                const err = await res.json();
                alert(`Failed to update user: ${err.detail || 'Unknown error'}`);
            }
        } catch (error) {
            console.error('Error updating user:', error);
            alert('Error updating user');
        }
    };

    // A password the rule refused, in the admin's language (vaf/auth/user_admin.py
    // validate_password); '' for any other refusal, which keeps the server's own sentence.
    const passwordRefusal = (err: { code?: string }): string => {
        if (err?.code === 'password_too_short') return t('account.tooShort', { n: MIN_PASSWORD_LEN });
        if (err?.code === 'password_common') return t('account.errCommonPassword');
        return '';
    };

    // A stored file VAF cannot read keeps it from creating an account (vaf/auth/user_admin.py
    // _unreadable); '' for any other refusal.
    const storeRefusal = (err: { code?: string; file?: string }): string => {
        const values = { file: err?.file || '' };
        if (err?.code === 'passwords_unreadable') return tModals('addUser.errPasswordsUnreadable', values);
        if (err?.code === 'ended_accounts_unreadable') return tModals('addUser.errRecordUnreadable', values);
        return '';
    };

    // Admin-only: reset a user's password to a fresh temporary one (shown once) or clear their 2FA.
    const handleResetPassword = async () => {
        if (!editingUser) return;
        if (!confirm(tModals('editUser.confirmResetPassword'))) return;
        const target = editingUser.id;
        try {
            const res = await fetch(`/api/users/${target}/reset-password`, { method: 'POST' });
            if (res.ok) {
                const data = await res.json();
                setPwResetTemp(data.temporary_password || null);
                setEditingUser((u: any) => (u && u.id === target ? { ...u, must_change_password: true } : u));
                loadUsers();
            } else {
                const err = await res.json().catch(() => ({}));
                alert(passwordRefusal(err) || codedText(tNames, err, tModals('editUser.resetPasswordFailed')));
            }
        } catch {
            alert(tModals('editUser.resetPasswordFailed'));
        }
    };
    const handleReset2fa = async () => {
        if (!editingUser) return;
        if (!confirm(tModals('editUser.confirmResetTwoFa'))) return;
        try {
            const res = await fetch(`/api/users/${editingUser.id}/reset-2fa`, { method: 'POST' });
            if (res.ok) {
                setTwoFaResetDone(true);
            } else {
                const err = await res.json();
                alert(`${tModals('editUser.resetTwoFaFailed')}${tCommon('labelSeparator')}${err.detail || ''}`);
            }
        } catch {
            alert(tModals('editUser.resetTwoFaFailed'));
        }
    };

    // Admin-only: every session of the account ends (devices, this computer, tokens for programs)
    // and its open chats disconnect (POST /api/users/<id>/sign-out).
    const handleSignOutEverywhere = async () => {
        if (!editingUser) return;
        if (!confirm(tModals('editUser.confirmSignOutEverywhere'))) return;
        const target = editingUser.id;
        try {
            const res = await fetch(`/api/users/${target}/sign-out`, { method: 'POST', credentials: 'include' });
            const data = await res.json().catch(() => ({}));
            if (res.ok) {
                setSignedOutCount(Number(data.ended) || 0);
            } else {
                alert(`${tModals('editUser.signOutFailed')}${tCommon('labelSeparator')}${data.detail || ''}`);
            }
        } catch {
            alert(tModals('editUser.signOutFailed'));
        }
    };

    const accountsChanged = () => {
        setEditingUser(null);
        loadUsers();
        setEndedVersion(v => v + 1);
    };

    // ── The choice behind each "who does what" row ─────────────────────────────────────────
    // The provider and, where the job has one, the model: one element each, rendered by the
    // section that holds the setting AND by the overview's open row, so both show the same
    // value from the same draft and the normal Save stores it. Rendered as elements, not as
    // components declared here: a component type created per render would remount its select
    // on every keystroke.

    const chatProviderSelect = (
        <Select
            label={tAi('primaryProvider')}
            value={localConfig.provider || 'local'}
            onChange={(v: string) => handleChange('provider', v)}
            options={[
                { value: 'local', label: leanProfile ? tAi('localLlamaUnavailable') : tAi('localProvider'), disabled: leanProfile },
                { value: 'veyllo', label: 'Veyllo' },
                ...PROVIDERS.filter(p => p.id !== 'veyllo').map(p => ({ value: p.id, label: p.label }))
            ]}
        />
    );

    const localModelField = (
        <div className="flex gap-2 items-end">
            <div className="flex-1">
                <Select
                    label={tAi('localModelFile')}
                    value={localConfig.model || ''}
                    onChange={(v: string) => handleChange('model', v)}
                    options={[
                        { value: '', label: tAi('selectModel') },
                        ...availableModels.map(m => ({ value: m, label: m }))
                    ]}
                />
            </div>
            <button
                onClick={onRefreshLocalModels}
                className="px-3 bg-gray-100 text-gray-600 hover:bg-gray-200 rounded-lg transition-colors h-10 flex items-center justify-center"
                title={tAi('refreshLocalModels')}
            >
                <RefreshCw size={18} />
            </button>
        </div>
    );

    // Under the vLLM engine every local lane rides the one vLLM model (vaf/core/model_roles.py
    // _local_model): a GGUF picked in one of them would be stored and never run, so those
    // fields show this line instead. The engine is not a draft value: it changes through the
    // engine switch (LocalEngineSection), never with Save changes.
    const vllmEngine = localConfig.local_engine === 'vllm';
    const vllmModelName = localConfig.vllm_model && localConfig.vllm_model !== 'auto'
        ? String(localConfig.vllm_model) : tLocalEngine('automatic');
    const vllmModelLine = (label: string, extra?: React.ReactNode) => (
        <div data-vllm-line className="flex flex-col gap-1.5 w-full">
            <span className="text-sm font-medium text-gray-700 ml-1">{label}</span>
            <p className="text-sm text-gray-600 ml-1">{tLocalEngine('runsOnVllm', { model: vllmModelName })}</p>
            {extra}
        </div>
    );

    const chatApiProvider = PROVIDERS.find(p => p.id === localConfig.provider);

    const chatApiModelField = chatApiProvider ? (
        <div className="flex gap-2 items-end">
            <div className="flex-1">
                <Select
                    label={tAi('providerModel', { provider: chatApiProvider.label })}
                    value={localConfig[`api_model_${chatApiProvider.id}`] || chatApiProvider.defaultModel}
                    onChange={(v: string) => handleChange(`api_model_${chatApiProvider.id}`, v)}
                    options={(() => {
                        const fetched = apiModels[chatApiProvider.id];
                        const list = fetched && fetched.length > 0
                            ? fetched
                            : (chatApiProvider.staticModels || []);
                        const seen = new Set<string>();
                        return [
                            { value: chatApiProvider.defaultModel, label: `${chatApiProvider.defaultModel} (${tAdvanced('failoverProviderDefault')})` },
                            ...list
                                .filter(m => { if (m === chatApiProvider.defaultModel || seen.has(m)) return false; seen.add(m); return true; })
                                .map(m => ({ value: m, label: m }))
                        ];
                    })()}
                />
            </div>
            <button
                onClick={() => handleFetchModels(chatApiProvider.id)}
                className={cn(
                    "px-3 bg-gray-100 text-gray-600 hover:bg-gray-200 rounded-lg transition-colors h-10 flex items-center justify-center",
                    fetchingProvider === chatApiProvider.id && "animate-pulse"
                )}
                title={tAi('fetchModels')}
                disabled={!providerHasKey(chatApiProvider.id)}
            >
                <RefreshCw size={18} className={cn(fetchingProvider === chatApiProvider.id && "animate-spin")} />
            </button>
        </div>
    ) : null;

    const visionChoice = (localConfig.vision_provider || '') as string;

    const visionProviderSelect = (
        <Select
            label={tAi('visionProvider')}
            value={visionChoice}
            onChange={(v: string) => {
                handleChange('vision_provider', v);
                handleChange('vision_model', '');
            }}
            options={[
                { value: '', label: tAi('visionFollowMain') },
                /* 'local' added HERE, not in VISION_PROVIDERS:
                   the voice-agent select reuses that array and
                   adds its own local entry (would duplicate). */
                { value: 'local', label: leanProfile ? tAi('localLlamaUnavailable') : tAi('visionLocal'), disabled: leanProfile },
                { value: 'veyllo', label: 'Veyllo' },
                ...VISION_PROVIDERS.filter(p => p.id !== 'veyllo').map(p => ({ value: p.id, label: p.label }))
            ]}
        />
    );

    const visionModelField = visionChoice && visionChoice !== 'local' ? (
        <div className="flex gap-2 items-end">
            <div className="flex-1">
                <Select
                    label={tAi('visionModelLabel')}
                    value={localConfig.vision_model || ''}
                    onChange={(v: string) => handleChange('vision_model', v)}
                    options={(() => {
                        const fetched = apiModels[visionChoice] || [];
                        const seen = new Set<string>();
                        return [
                            { value: '', label: fetched.length === 0 ? tAi('fetchModels') + ' →' : tAi('visionModelDesc') },
                            ...fetched
                                .filter(m => { if (seen.has(m)) return false; seen.add(m); return true; })
                                .map(m => ({ value: m, label: m }))
                        ];
                    })()}
                />
            </div>
            <button
                onClick={() => handleFetchModels(visionChoice)}
                className={cn(
                    "px-3 bg-gray-100 text-gray-600 hover:bg-gray-200 rounded-lg transition-colors h-10 flex items-center justify-center",
                    fetchingProvider === visionChoice && "animate-pulse"
                )}
                title={tAi('fetchModels')}
                disabled={!providerHasKey(visionChoice)}
            >
                <RefreshCw size={18} className={cn(fetchingProvider === visionChoice && "animate-spin")} />
            </button>
        </div>
    ) : null;

    const browserChoice = (localConfig.browser_agent_provider || '') as string;

    const browserProviderSelect = (
        <Select
            label={tAi('browserAgentProvider')}
            value={browserChoice}
            onChange={(v: string) => {
                handleChange('browser_agent_provider', v);
                handleChange('browser_agent_model', '');
            }}
            options={[
                { value: '', label: tAi('browserAgentMain') },
                { value: 'veyllo', label: 'Veyllo' },
                ...VISION_PROVIDERS.filter(p => p.id !== 'veyllo').map(p => ({ value: p.id, label: p.label }))
            ]}
        />
    );

    const browserModelField = browserChoice ? (
        <div className="flex gap-2 items-end">
            <div className="flex-1">
                <Select
                    label={tAi('browserAgentModelLabel')}
                    value={localConfig.browser_agent_model || ''}
                    onChange={(v: string) => handleChange('browser_agent_model', v)}
                    options={(() => {
                        const fetched = apiModels[browserChoice] || [];
                        const seen = new Set<string>();
                        return [
                            { value: '', label: fetched.length === 0 ? tAi('fetchModels') + ' →' : tAi('browserAgentModelDesc') },
                            ...fetched
                                .filter(m => { if (seen.has(m)) return false; seen.add(m); return true; })
                                .map(m => ({ value: m, label: m }))
                        ];
                    })()}
                />
            </div>
            <button
                onClick={() => handleFetchModels(browserChoice)}
                className={cn(
                    "px-3 bg-gray-100 text-gray-600 hover:bg-gray-200 rounded-lg transition-colors h-10 flex items-center justify-center",
                    fetchingProvider === browserChoice && "animate-pulse"
                )}
                title={tAi('fetchModels')}
                disabled={!providerHasKey(browserChoice)}
            >
                <RefreshCw size={18} className={cn(fetchingProvider === browserChoice && "animate-spin")} />
            </button>
        </div>
    ) : null;

    const ocrEngineSelect = (
        <Select
            label={tAi('ocrEngine')}
            value={localConfig.ocr_engine || 'auto'}
            onChange={(v: string) => handleChange('ocr_engine', v)}
            options={[
                { value: 'auto', label: tAi('ocrAuto') },
                { value: 'tesseract', label: tAi('ocrTesseract') },
                { value: 'vision', label: tAi('ocrVision') },
            ]}
        />
    );

    const subagentProviderSelect = (
        <Select
            label={tAdvanced('subAgentProvider')}
            value={subagentChoice}
            onChange={(v: string) => {
                handleChange('subagent_provider', v);
                // The name and its gate together: a name alone is
                // inert (config.subagent_provider_override).
                handleChange('subagent_use_separate_provider', v !== 'inherit');
                // The model list changes under the value. '' and not
                // undefined: the save merges, so an absent key keeps the old one.
                handleChange('subagent_model', '');
            }}
            options={[
                { value: 'inherit', label: tAdvanced('sameAsMain') },
                { value: 'veyllo', label: 'Veyllo' },
                { value: 'openai', label: 'OpenAI' },
                { value: 'anthropic', label: 'Anthropic' },
                { value: 'deepseek', label: 'DeepSeek' },
                { value: 'google', label: 'Google' },
                { value: 'openrouter', label: 'OpenRouter' },
                { value: 'local', label: leanProfile ? tAi('localLlamaUnavailable') : 'Local', disabled: leanProfile },
            ]}
        />
    );

    const thinkingProviderSelect = (
        <Select
            label={tAdvanced('thinkerProvider')}
            value={localConfig.thinking_provider || 'inherit'}
            onChange={(v: string) => {
                handleChange('thinking_provider', v);
                // '' and not undefined: the save merges, so an absent key
                // keeps the previous provider's model.
                handleChange('thinking_model', '');
            }}
            options={[
                { value: 'inherit', label: tAdvanced('sameAsMain') },
                { value: 'veyllo', label: 'Veyllo' },
                { value: 'openai', label: 'OpenAI' },
                { value: 'anthropic', label: 'Anthropic' },
                { value: 'deepseek', label: 'DeepSeek' },
                { value: 'google', label: 'Google' },
                { value: 'openrouter', label: 'OpenRouter' },
                { value: 'local', label: leanProfile ? tAi('localLlamaUnavailable') : 'Local', disabled: leanProfile },
            ]}
        />
    );

    const thinkingModelSelect = (() => {
        const tp = localConfig.thinking_provider;
        if (!tp || tp === 'inherit') return null;
        const isLocal = tp === 'local';
        if (isLocal && vllmEngine) return vllmModelLine(tAdvanced('thinkerModel'));
        const defaultModel = isLocal
            ? (availableModels?.[0] ?? '')
            : (() => { const p = PROVIDERS.find(pr => pr.id === tp); return p ? (localConfig[`api_model_${p.id}`] || p.defaultModel) : ''; })();
        const options = isLocal
            ? (availableModels ?? []).map(m => ({ value: m, label: m }))
            : (() => {
                const p = PROVIDERS.find(pr => pr.id === tp);
                if (!p) return [];
                const list = apiModels?.[p.id] ?? [];
                const def = localConfig[`api_model_${p.id}`] || p.defaultModel;
                const rest = list.filter(m => m !== def);
                return [
                    { value: def, label: list.includes(def) ? def : `${def} (${tAdvanced('failoverProviderDefault')})` },
                    ...rest.map(m => ({ value: m, label: m }))
                ];
            })();
        return (
            <Select
                key={tp}
                label={tAdvanced('thinkerModel')}
                value={localConfig.thinking_model || defaultModel}
                onChange={(v: string) => handleChange('thinking_model', v || '')}
                options={options}
            />
        );
    })();

    const voiceProviderSelect = (
        <Select
            label={tVoice('agentLlm')}
            value={localConfig.voice_agent_provider || ''}
            onChange={(v: string) => {
                handleChange('voice_agent_provider', v);
                handleChange('voice_agent_model', '');
            }}
            options={[
                { value: '', label: tVoice('agentLlmMain') },
                { value: 'local', label: leanProfile ? tVoice('localUnavailable') : tVoice('agentLlmLocal'), disabled: leanProfile },
                { value: 'veyllo', label: 'Veyllo' },
                ...VISION_PROVIDERS.filter(p => p.id !== 'veyllo').map(p => ({ value: p.id, label: p.label })),
            ]}
        />
    );

    const voiceModelField = (() => {
        const vChoice = (localConfig.voice_agent_provider || '') as string;
        if (!vChoice) return null;
        // Pick from already-downloaded GGUFs (same availableModels source as the main
        // "Modelldatei" dropdown). Downloading beliebiger Refs lives only under AI & Model;
        // the empty "" option = the recommended Gemma default, which is fetched on save (see
        // voice_model + web_server save_config trigger). A previously-saved HF ref stays
        // selectable via Select's current-value fallback.
        if (vChoice === 'local' && vllmEngine) return vllmModelLine(tVoice('agentLlmLocalFile'),
            (localConfig.provider || 'local') !== 'local'
                ? <p className="text-xs text-amber-700 ml-1">{tAi('roleReason.vllm_voice_api_main')}</p>
                : undefined);
        if (vChoice === 'local') return (
            <Select
                label={tVoice('agentLlmLocalFile')}
                value={localConfig.voice_agent_model || ''}
                onChange={(v: string) => handleChange('voice_agent_model', v)}
                options={[
                    { value: '', label: tVoice('agentLlmLocalDefault') },
                    ...(availableModels ?? []).map((m: string) => ({ value: m, label: m })),
                ]}
            />
        );
        // API model: dropdown of the provider's models (live /v1/models via the
        // refresh button, else the static fallback list), same source/pattern as
        // the main-agent per-provider selector. "" = provider default; a name
        // saved by an earlier version stays via Select's current-value fallback.
        const vProv = vChoice;
        const vp = PROVIDERS.find(pr => pr.id === vProv);
        const fetched = apiModels[vProv];
        const list = fetched && fetched.length > 0 ? fetched : (vp?.staticModels || []);
        const hasKey = providerHasKey(vProv);
        const seen = new Set<string>();
        return (
            <div className="flex gap-2 items-end">
                <div className="flex-1">
                    <Select
                        label={tVoice('agentLlmApiModel')}
                        value={localConfig.voice_agent_model || ''}
                        onChange={(v: string) => handleChange('voice_agent_model', v)}
                        options={[
                            { value: '', label: tVoice('agentLlmApiModelDefault') },
                            ...list
                                .filter(m => { if (!m || seen.has(m)) return false; seen.add(m); return true; })
                                .map(m => ({ value: m, label: m })),
                        ]}
                    />
                </div>
                <button
                    onClick={() => handleFetchModels(vProv)}
                    className={cn(
                        "px-3 bg-gray-100 text-gray-600 hover:bg-gray-200 rounded-lg transition-colors h-10 flex items-center justify-center",
                        fetchingProvider === vProv && "animate-pulse"
                    )}
                    title={tAi('fetchModels')}
                    disabled={!hasKey}
                >
                    <RefreshCw size={18} className={cn(fetchingProvider === vProv && "animate-spin")} />
                </button>
            </div>
        );
    })();

    const ttsProviderSelect = (
        <Select
            label={tVoice('ttsProvider')}
            value={localConfig.speech_tts_provider || 'local'}
            onChange={(v: string) => {
                if (v === 'local') {
                    handleChange('speech_tts_provider', '');
                } else {
                    // Model/voice defaults must match speech_api.py
                    // (_DEFAULT_TTS_MODEL / _DEFAULT_TTS_VOICE).
                    handleChange('speech_tts_provider', v);
                    handleChange('speech_tts_api_model', v === 'elevenlabs' ? 'eleven_flash_v2_5' : 'gpt-4o-mini-tts');
                    handleChange('speech_tts_api_voice', v === 'elevenlabs' ? '' : 'alloy');
                }
            }}
            options={[
                { value: 'local', label: leanProfile ? tVoice('localUnavailable') : tVoice('providerLocal'), disabled: leanProfile },
                { value: 'elevenlabs', label: 'ElevenLabs' },
                { value: 'openai', label: 'OpenAI' },
            ]}
        />
    );

    // Voice availability is model-dependent (verified 2026-07-14): tts-1/tts-1-hd accept only
    // the 9 classic voices; gpt-4o-mini-tts additionally accepts ballad/verse/marin/cedar
    // (marin and cedar are OpenAI's quality recommendation).
    const ttsOpenaiModel = localConfig.speech_tts_api_model || 'gpt-4o-mini-tts';
    const TTS_CLASSIC_VOICES = ['alloy', 'ash', 'coral', 'echo', 'fable', 'nova', 'onyx', 'sage', 'shimmer'];
    const ttsModelSelect = (() => {
        const tp = localConfig.speech_tts_provider || 'local';
        if (tp === 'elevenlabs') return (
            <Select
                label={tVoice('ttsModel')}
                value={localConfig.speech_tts_api_model || 'eleven_flash_v2_5'}
                onChange={(v: string) => handleChange('speech_tts_api_model', v)}
                options={elevenModels.length > 0
                    ? elevenModels.map(m => ({ value: m.model_id, label: m.name }))
                    : [
                        { value: 'eleven_flash_v2_5', label: 'Eleven Flash v2.5' },
                        { value: 'eleven_multilingual_v2', label: 'Eleven Multilingual v2' },
                    ]}
            />
        );
        if (tp === 'openai') return (
            <Select
                label={tVoice('ttsModel')}
                value={ttsOpenaiModel}
                onChange={(v: string) => {
                    handleChange('speech_tts_api_model', v);
                    // The 4 new voices only exist on gpt-4o-mini-tts.
                    if (v !== 'gpt-4o-mini-tts'
                        && !TTS_CLASSIC_VOICES.includes(localConfig.speech_tts_api_voice)) {
                        handleChange('speech_tts_api_voice', 'alloy');
                    }
                }}
                options={[
                    { value: 'gpt-4o-mini-tts', label: 'gpt-4o-mini-tts' },
                    { value: 'tts-1', label: 'tts-1' },
                    { value: 'tts-1-hd', label: 'tts-1-hd' },
                ]}
            />
        );
        return null;
    })();

    const sttProviderSelect = (
        <Select
            label={tVoice('sttProvider')}
            value={localConfig.speech_stt_provider
                ? localConfig.speech_stt_provider
                : ((localConfig.speech_stt_engine ?? 'docker') === 'local' ? 'local_whisper' : 'local_docker')}
            onChange={(v: string) => {
                if (v === 'local_docker') {
                    handleChange('speech_stt_provider', '');
                    handleChange('speech_stt_engine', 'docker');
                } else if (v === 'local_whisper') {
                    handleChange('speech_stt_provider', '');
                    handleChange('speech_stt_engine', 'local');
                } else {
                    // Defaults must match speech_api.py _DEFAULT_STT_MODEL.
                    handleChange('speech_stt_provider', v);
                    // Leave no contradictory engine behind: picking a
                    // cloud provider on top of an earlier "local" pick
                    // used to keep speech_stt_engine='local', so the
                    // day the key stopped resolving the audio dropped
                    // into faster-whisper while Settings showed a
                    // cloud provider. The documented fallback is the
                    // Docker lane.
                    handleChange('speech_stt_engine', 'docker');
                    handleChange('speech_stt_api_model',
                        v === 'elevenlabs' ? 'scribe_v2'
                        : v === 'veyllo' ? 'veyllo-transcribe'
                        : 'whisper-1');
                }
            }}
            options={[
                { value: 'local_docker', label: leanProfile ? tVoice('localUnavailable') : tVoice('dockerStt'), disabled: leanProfile },
                { value: 'local_whisper', label: leanProfile ? tVoice('localUnavailable') : tVoice('localStt'), disabled: leanProfile },
                { value: 'veyllo', label: 'Veyllo' },
                { value: 'elevenlabs', label: 'ElevenLabs' },
                { value: 'openai', label: 'OpenAI' },
            ]}
        />
    );

    const sttModelSelect = (() => {
        const sp = localConfig.speech_stt_provider;
        if (sp === 'veyllo') return (
            <Select
                label={tVoice('sttModel')}
                value={localConfig.speech_stt_api_model || 'veyllo-transcribe'}
                onChange={(v: string) => handleChange('speech_stt_api_model', v)}
                options={[{ value: 'veyllo-transcribe', label: 'veyllo-transcribe' }]}
            />
        );
        if (sp === 'elevenlabs') return (
            <Select
                label={tVoice('sttModel')}
                value={localConfig.speech_stt_api_model || 'scribe_v2'}
                onChange={(v: string) => handleChange('speech_stt_api_model', v)}
                options={[{ value: 'scribe_v2', label: 'Scribe v2' }]}
            />
        );
        if (sp === 'openai') return (
            <Select
                label={tVoice('sttModel')}
                value={localConfig.speech_stt_api_model || 'whisper-1'}
                onChange={(v: string) => handleChange('speech_stt_api_model', v)}
                options={[
                    { value: 'whisper-1', label: 'whisper-1' },
                    { value: 'gpt-4o-mini-transcribe', label: 'gpt-4o-mini-transcribe' },
                    { value: 'gpt-4o-transcribe', label: 'gpt-4o-transcribe' },
                ]}
            />
        );
        return null;
    })();

    // The failover level and backup: the overview's open row and the Advanced section render
    // the same picker and selects.
    const FAILOVER_LEVELS = ['off', 'basic', 'balanced', 'maximum'];
    const failoverLevel = (localConfig.failover_level as string) || 'off';
    const failoverIdx = Math.max(0, FAILOVER_LEVELS.indexOf(failoverLevel));
    const failoverShowBackup = failoverLevel === 'balanced' || failoverLevel === 'maximum';
    const FAILOVER_LEVEL_LABELS = [tAdvanced('failoverLevelOff'), tAdvanced('failoverLevelBasic'), tAdvanced('failoverLevelBalanced'), tAdvanced('failoverLevelMaximum')];
    const failoverPrimary = (localConfig.provider as string) || 'local';
    const failoverBp = (localConfig.failover_backup_provider as string) || '';
    const failoverBpMeta = PROVIDERS.find(p => p.id === failoverBp);
    const failoverBpDefault = failoverBpMeta ? (localConfig[`api_model_${failoverBp}`] || failoverBpMeta.defaultModel) : '';
    const failoverBpList = failoverBp ? (apiModels?.[failoverBp] ?? []) : [];
    const failoverBackupModelOpts = failoverBp ? [
        ...(failoverBpDefault ? [{ value: failoverBpDefault, label: failoverBpList.includes(failoverBpDefault) ? failoverBpDefault : `${failoverBpDefault} (${tAdvanced('failoverProviderDefault')})` }] : []),
        ...failoverBpList.filter((m: string) => m !== failoverBpDefault).map((m: string) => ({ value: m, label: m })),
    ] : [];
    // 4-stop selector: each dot + its label live in the SAME centered grid column, so the
    // marker is always exactly over its label (a native range thumb is inset by half its
    // width and never lines up with the labels).
    const failoverLevelPicker = (
        <div className="relative mt-2 select-none">
            {/* track between the first and last dot centers (12.5% .. 87.5%) */}
            <div className="pointer-events-none absolute left-[12.5%] right-[12.5%] top-[7px] h-1 -translate-y-1/2 rounded-full bg-gray-200" />
            <div
                className="pointer-events-none absolute left-[12.5%] top-[7px] h-1 -translate-y-1/2 rounded-full bg-gray-900 dark:bg-[#d9d9d9] transition-all"
                style={{ width: `${(75 * failoverIdx) / 3}%` }}
            />
            {/* relative z-10: paint the dots ABOVE the absolute track lines so the
                line never shows through the hollow (unselected) dots. */}
            <div className="relative z-10 grid grid-cols-4">
                {FAILOVER_LEVEL_LABELS.map((lbl, i) => (
                    <button
                        key={i}
                        type="button"
                        onClick={() => handleChange('failover_level', FAILOVER_LEVELS[i])}
                        aria-pressed={i === failoverIdx}
                        className="flex cursor-pointer flex-col items-center gap-1.5"
                    >
                        <span className={cn('h-3.5 w-3.5 rounded-full border-2 transition', i <= failoverIdx ? 'border-gray-900 bg-gray-900 dark:border-[#d9d9d9] dark:bg-[#d9d9d9]' : 'border-gray-300 bg-white')} />
                        <span className={cn('whitespace-nowrap text-[11px] max-md:whitespace-normal max-md:text-center max-md:leading-tight', i === failoverIdx ? 'font-semibold text-gray-900' : 'text-gray-400')}>{lbl}</span>
                    </button>
                ))}
            </div>
        </div>
    );
    const failoverBackupSelect = (
        <Select
            label={tAdvanced('failoverBackupProvider')}
            value={failoverBp}
            onChange={(v: string) => {
                handleChange('failover_backup_provider', v);
                handleChange('failover_backup_model', '');
            }}
            options={[{ value: '', label: tAdvanced('failoverNone') }, ...PROVIDERS.filter(p => p.id !== failoverPrimary).map(p => ({ value: p.id, label: p.label }))]}
        />
    );
    const failoverBackupModelSelect = failoverBp ? (
        <Select
            label={tAdvanced('failoverBackupModel')}
            value={(localConfig.failover_backup_model as string) || ''}
            onChange={(v: string) => handleChange('failover_backup_model', v)}
            options={[{ value: '', label: tAdvanced('failoverProviderDefault') }, ...failoverBackupModelOpts]}
        />
    ) : null;

    // A model field for a job that follows the main provider: shown, so the open row has the
    // same two fields for every job, and disabled, because the model is the main provider's.
    const followsMainModel = (label: string) => (
        <Select label={label} value="" onChange={() => {}} options={[{ value: '', label: tAi('rolesFollowsMain') }]} disabled />
    );
    // What the overview's open row offers for a job: the elements above, nothing of its own.
    // null keeps the plain jump: a speech job that is off is switched on in its section, next to
    // the device and engine settings the switch belongs with.
    const roleChoice = (row: ModelRoleRow): React.ReactNode => {
        switch (row.role) {
            case 'chat':
                return <>{chatProviderSelect}{chatApiModelField ?? (!leanProfile && (!localConfig.provider || localConfig.provider === 'local')
                    ? (vllmEngine ? vllmModelLine(tAi('localModelFile')) : localModelField) : null)}</>;
            case 'vision':
                return <>{visionProviderSelect}{visionModelField ?? (visionChoice ? null : followsMainModel(tAi('visionModelLabel')))}</>;
            case 'ocr':
                return ocrEngineSelect;
            case 'browser_agent':
                return <>{browserProviderSelect}{browserModelField ?? followsMainModel(tAi('browserAgentModelLabel'))}</>;
            case 'subagents':
                return subagentProviderSelect;
            case 'thinking':
                return <>{thinkingProviderSelect}{thinkingModelSelect ?? followsMainModel(tAdvanced('thinkerModel'))}</>;
            case 'voice_call':
                return <>{voiceProviderSelect}{voiceModelField ?? followsMainModel(tVoice('agentLlmApiModel'))}</>;
            case 'speech_to_text':
                return row.source === 'off' ? null : <>{sttProviderSelect}{sttModelSelect}</>;
            case 'text_to_speech':
                return row.source === 'off' ? null : <>{ttsProviderSelect}{ttsModelSelect}</>;
            case 'failover':
                return (
                    <>
                        <div className="col-span-2 max-md:col-span-1">{failoverLevelPicker}</div>
                        {failoverShowBackup && <>{failoverBackupSelect}{failoverBackupModelSelect}</>}
                    </>
                );
            default:
                return null;
        }
    };

    return (
        <div ref={dialogRef} role="dialog" aria-labelledby="settings-dialog-title" aria-modal="true" tabIndex={-1} className="fixed inset-0 z-50 flex items-center justify-center p-4 max-md:p-0 focus:outline-none">
            {/* Backdrop */}
            <div
                className="absolute inset-0 bg-black/20 backdrop-blur-sm transition-opacity"
                onClick={onClose}
            />

            {/* Modal Window. 720px tall so the sidebar (title, search, twelve categories,
                connection, log out: about 690px) fits without scrolling; never taller than
                the viewport, so the header and its close button stay on screen. */}
            <div className="relative bg-white/95 backdrop-blur-xl w-full max-w-[990px] h-[720px] max-h-[calc(100dvh-2rem)] rounded-2xl shadow-2xl border border-white/20 flex overflow-hidden animate-in fade-in zoom-in-95 duration-200 max-md:flex-col max-md:h-[100dvh] max-md:max-h-none max-md:max-w-none max-md:rounded-none max-md:border-0">

                {/* Sidebar */}
                <div className="w-64 bg-gray-50/50 border-r border-gray-200 flex flex-col pt-6 pb-4 px-3 gap-1 max-md:w-full max-md:flex-row max-md:items-center max-md:overflow-x-auto max-md:border-r-0 max-md:border-b max-md:pt-2 max-md:pb-2 max-md:shrink-0">
                    <div className="px-3 mb-3 max-md:hidden">
                        <h2 id="settings-dialog-title" className="text-sm font-bold text-gray-400 uppercase tracking-wider">{t('settings.title')}</h2>
                    </div>

                    {/* Settings search — filter to matching sections/categories and jump to them */}
                    <div className="px-1 mb-2 max-md:hidden">
                        <div className="relative">
                            <Search size={15} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-gray-400" />
                            <input
                                type="text"
                                value={settingsSearch}
                                onChange={(e) => setSettingsSearch(e.target.value)}
                                placeholder={t('settings.searchPlaceholder')}
                                className="w-full rounded-lg border border-gray-200 bg-white py-2 pl-8 pr-7 text-sm text-gray-700 placeholder:text-gray-400 focus:border-gray-400 focus:outline-none focus:ring-1 focus:ring-gray-300"
                            />
                            {settingsSearch && (
                                <button type="button" onClick={() => setSettingsSearch('')} className="absolute right-2 top-1/2 -translate-y-1/2 text-gray-400 hover:text-gray-600">
                                    <X size={14} />
                                </button>
                            )}
                        </div>
                    </div>

                    {settingsSearchQuery ? (
                        <div className="flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto">
                            {settingsSearchResults.length === 0 ? (
                                <div className="px-3 py-2 text-sm text-gray-400">{t('settings.searchNoResults')}</div>
                            ) : settingsSearchResults.map((e, i) => {
                                const c = CATEGORIES.find(x => x.id === e.tab);
                                const catLabel = c ? tTabs(c.labelKey) : '';
                                return (
                                    <button
                                        key={`${e.tab}-${e.label}-${i}`}
                                        onClick={() => goToSearchResult(e)}
                                        className="flex flex-col items-start gap-0.5 rounded-lg px-3 py-2 text-left text-gray-600 transition-all hover:bg-gray-200/50"
                                    >
                                        <span className="flex items-center gap-2 text-sm font-medium">
                                            {c && <c.icon size={15} className="text-gray-400" />}
                                            {e.label}
                                        </span>
                                        {e.sectionSlug && <span className="pl-[23px] text-[11px] text-gray-400">{catLabel}</span>}
                                    </button>
                                );
                            })}
                        </div>
                    ) : (
                        CATEGORIES.map(cat => {
                            if (cat.adminOnly && currentUser?.role !== 'admin') return null;
                            return (
                            <button
                                key={cat.id}
                                data-settings-tab={cat.id}
                                onClick={() => setActiveTab(cat.id)}
                                className={cn(
                                    "flex items-center gap-3 px-3 py-2 text-sm font-medium rounded-lg transition-all max-md:shrink-0 max-md:whitespace-nowrap",
                                    activeTab === cat.id
                                        ? "bg-gray-900 dark:bg-[#3a3a3a] text-white shadow-md"
                                        : "text-gray-600 hover:bg-gray-200/50"
                                )}
                            >
                                <cat.icon size={18} />
                                {tTabs(cat.labelKey)}
                            </button>
                        )})
                    )}

                    {/* Connection indicator - above the divider */}
                    <div
                        className={cn(
                            "flex items-center gap-3 px-3 py-2 rounded-lg w-full transition-all mt-auto max-md:hidden",
                            !isConnected && onReconnect && "cursor-pointer hover:bg-gray-100"
                        )}
                        onClick={() => { if (!isConnected && onReconnect) onReconnect(); }}
                        title={!isConnected && onReconnect ? 'Click to reconnect' : undefined}
                    >
                        <div
                            className={cn(
                                "w-2.5 h-2.5 rounded-full shrink-0 transition-colors",
                                showIdleState
                                    ? "bg-yellow-400 shadow-[0_0_6px_rgba(234,179,8,0.5)]"
                                    : isConnected
                                        ? "bg-green-500 shadow-[0_0_6px_rgba(34,197,94,0.5)]"
                                        : "bg-red-500 shadow-[0_0_6px_rgba(239,68,68,0.5)]"
                            )}
                        />
                        <span className="text-sm font-medium text-gray-600 truncate">
                            {connectionLabel}
                        </span>
                    </div>

                    {/* Divider, with Log out below */}
                    <div className="pt-2 border-t border-gray-200 max-md:border-t-0 max-md:pt-0 max-md:shrink-0">
                        {currentUser && (
                            <button
                                type="button"
                                onClick={() => setShowLogoutConfirm(true)}
                                className="flex items-center gap-3 px-3 py-2 text-sm font-medium rounded-lg transition-all text-gray-600 hover:bg-red-50 hover:text-red-600 w-full"
                            >
                                <LogOut size={18} />
                                {tCommon('logOut')}
                            </button>
                        )}
                    </div>
                </div>

                {/* Content Area */}
                <div className="flex-1 flex flex-col bg-white min-h-0">
                    {/* Header */}
                    <div className="h-16 border-b border-gray-100 flex items-center justify-between px-8 shrink-0 max-md:px-4">
                        <h1 className="text-xl font-bold text-gray-800">
                            {(() => { const cat = CATEGORIES.find(c => c.id === activeTab); return cat ? tTabs(cat.labelKey) : ''; })()}
                        </h1>
                        <button onClick={onClose} className="p-2 -mr-2 text-gray-400 hover:text-gray-600 rounded-full hover:bg-gray-100 transition-colors">
                            <X size={20} />
                        </button>
                    </div>

                    {/* Scrollable Form */}
                    <div className="flex-1 overflow-y-auto p-8 space-y-8 max-md:p-4 max-md:space-y-5">

                        {activeTab === 'general' && currentUser?.role === 'admin' && (
                            <div className="space-y-6">
                                <Section title={tGeneral('apiKeys')}>
                                    {revokeError && (
                                        <p className="text-xs text-red-600 ml-1">{revokeError}</p>
                                    )}
                                    {/* space-y here, not in Section: `Section` renders its children with no
                                        vertical gap at all, which passed unnoticed while the rows between
                                        boxes were bare labels. Now each label row carries state and actions,
                                        and with zero gap it reads as a caption of the box ABOVE it (found
                                        live). Scoped to the two key sections rather than fixed globally in
                                        Section - that would reflow every panel in Settings for one report. */}
                                    <div className="space-y-5">
                                        {apiKeyField('veyllo', 'Veyllo Key', 'vaf_live_…', veylloDashboardUrl(uiLocale))}
                                        {apiKeyField('openai', tGeneral('openaiKey'), 'sk-...', 'https://platform.openai.com/api-keys')}
                                        {apiKeyField('anthropic', tGeneral('anthropicKey'), 'sk-ant-...', 'https://console.anthropic.com/settings/keys')}
                                        {apiKeyField('deepseek', tGeneral('deepseekKey'), '', 'https://platform.deepseek.com/api_keys')}
                                        {apiKeyField('google', tGeneral('googleKey'), '', 'https://aistudio.google.com/app/apikey')}
                                        {apiKeyField('openrouter', tGeneral('openrouterKey'), '', 'https://openrouter.ai/settings/keys')}
                                        {apiKeyField('elevenlabs', tGeneral('elevenlabsKey'), 'sk_...', 'https://elevenlabs.io/app/settings/api-keys')}
                                    </div>
                                </Section>
                                <Section title={tGeneral('webSearch')}>
                                    <p className="text-xs text-gray-500 mb-3">{tGeneral('webSearchDesc')}</p>
                                    <div className="space-y-5">
                                    {apiKeyField('brave_search', tGeneral('braveSearchKey'), 'From api-dashboard.search.brave.com', 'https://api-dashboard.search.brave.com/')}
                                    {apiKeyField('google_search', tGeneral('googleSearchKey'), 'Cloud Console – Custom Search API', 'https://console.cloud.google.com/apis/credentials')}
                                    <Input
                                        label={tGeneral('googleSearchEngineId')}
                                        value={localConfig.google_search_engine_id || ''}
                                        onChange={(v: string) => handleChange('google_search_engine_id', v)}
                                        type="text"
                                        placeholder="From Programmable Search Engine control panel"
                                        link="https://programmablesearchengine.google.com/controlpanel/all"
                                    />
                                    </div>
                                </Section>

                                {currentUser?.role === 'admin' && (
                                    <Section title={tGeneral('centralCredentials')}>
                                        <p className="text-xs text-gray-500 mb-4">
                                            {tGeneral('centralCredentialsDesc')}
                                        </p>
                                        <div className="space-y-6">
                                            <div>
                                                <h4 className="text-xs font-semibold text-gray-700 uppercase tracking-wide mb-3">{tGeneral('googleProvider')}</h4>
                                                <div className="grid grid-cols-1 gap-3">
                                                    <Input
                                                        label={tGeneral('googleClientId')}
                                                        value={displayOAuthValue(localConfig.email_oauth_google_client_id || localConfig.cloud_oauth_google_client_id, BUILTIN_GOOGLE_CLIENT_ID)}
                                                        onChange={(v: string) => {
                                                            setLocalConfig((prev: any) => ({
                                                                ...prev,
                                                                email_oauth_google_client_id: v,
                                                                cloud_oauth_google_client_id: v,
                                                            }));
                                                            setChanged(true);
                                                        }}
                                                        type="text"
                                                        placeholder="xxx.apps.googleusercontent.com"
                                                    />
                                                    {oauthSecretField(
                                                        ['email_oauth_google_client_secret', 'cloud_oauth_google_client_secret'],
                                                        tGeneral('googleClientSecret'), 'Optional for desktop apps')}
                                                </div>
                                            </div>
                                            <div>
                                                <h4 className="text-xs font-semibold text-gray-700 uppercase tracking-wide mb-3">{tGeneral('microsoftProvider')}</h4>
                                                <div className="grid grid-cols-1 gap-3">
                                                    <Input
                                                        label={tGeneral('microsoftClientId')}
                                                        value={localConfig.email_oauth_microsoft_client_id || localConfig.cloud_oauth_microsoft_client_id || ''}
                                                        onChange={(v: string) => {
                                                            setLocalConfig((prev: any) => ({
                                                                ...prev,
                                                                email_oauth_microsoft_client_id: v,
                                                                cloud_oauth_microsoft_client_id: v,
                                                            }));
                                                            setChanged(true);
                                                        }}
                                                        type="text"
                                                        placeholder="Azure App Registration"
                                                    />
                                                    {oauthSecretField(
                                                        ['email_oauth_microsoft_client_secret', 'cloud_oauth_microsoft_client_secret'],
                                                        tGeneral('microsoftClientSecret'))}
                                                </div>
                                            </div>
                                            {/* Apple has no OAuth mail API; iCloud Mail connects via IMAP with an app-specific password. */}
                                            <div>
                                                <h4 className="text-xs font-semibold text-gray-700 uppercase tracking-wide mb-3">{tGeneral('dropboxProvider')}</h4>
                                                <div className="grid grid-cols-1 gap-3">
                                                    <Input label={tGeneral('dropboxAppKey')} value={localConfig.cloud_oauth_dropbox_client_id || ''} onChange={(v: string) => handleChange('cloud_oauth_dropbox_client_id', v)} type="text" placeholder="Dropbox App Console" />
                                                    {oauthSecretField(['cloud_oauth_dropbox_client_secret'], tGeneral('dropboxAppSecret'))}
                                                </div>
                                            </div>
                                            <div>
                                                <h4 className="text-xs font-semibold text-gray-700 uppercase tracking-wide mb-3">{tGeneral('githubProvider')}</h4>
                                                <div className="grid grid-cols-1 gap-3">
                                                    <Input label={tGeneral('githubClientId')} value={localConfig.github_oauth_client_id || ''} onChange={(v: string) => handleChange('github_oauth_client_id', v)} type="text" placeholder="GitHub OAuth App Client ID" />
                                                    {oauthSecretField(['github_oauth_client_secret'], tGeneral('githubClientSecret'), 'GitHub OAuth App Client Secret')}
                                                </div>
                                            </div>
                                        </div>
                                    </Section>
                                )}
                            </div>
                        )}

                        {activeTab === 'persona' && (
                            <div className="space-y-6">
                                <Section title={tPersona('identity')}>
                                    {personaFirstLoad ? (
                                        <Skeleton>
                                            <div className="grid grid-cols-2 gap-4 max-md:grid-cols-1">
                                                {[24, 32].map(w => (
                                                    <div key={w} className="flex flex-col gap-1.5">
                                                        <div className="h-5 ml-1 flex items-center"><SkeletonBar className="h-3" style={{ width: `${w}%` }} /></div>
                                                        <SkeletonBar className="h-10 rounded-lg" />
                                                    </div>
                                                ))}
                                            </div>
                                        </Skeleton>
                                    ) : (
                                    <div className="grid grid-cols-2 gap-4 max-md:grid-cols-1">
                                        <Input
                                            label={tPersona('agentName')}
                                            value={personaData?.identity?.name || ''}
                                            onChange={(v) => {
                                                const newIdentity = { ...personaData?.identity, name: v };
                                                editPersona({ ...personaData!, identity: newIdentity });
                                                fetch('/api/user/identity', {
                                                    method: 'PUT',
                                                    headers: { 'Content-Type': 'application/json' },
                                                    body: JSON.stringify(newIdentity)
                                                });
                                            }}
                                        />
                                        <Input
                                            label={tPersona('emojiSymbol')}
                                            value={personaData?.identity?.emoji || ''}
                                            onChange={(v) => {
                                                const newIdentity = { ...personaData?.identity, emoji: v };
                                                editPersona({ ...personaData!, identity: newIdentity });
                                                fetch('/api/user/identity', {
                                                    method: 'PUT',
                                                    headers: { 'Content-Type': 'application/json' },
                                                    body: JSON.stringify(newIdentity)
                                                });
                                            }}
                                        />
                                    </div>
                                    )}
                                </Section>

                                <Section title={tPersona('soul')}>
                                    <div className="flex justify-between items-center mb-2">
                                        <p className="text-xs text-gray-500">{tPersona('soulDesc')}</p>
                                        <button
                                            onClick={() => setShowSoulWizard(true)}
                                            className="text-xs px-2 py-1 bg-purple-50 text-purple-600 rounded-lg hover:bg-purple-100 transition-colors flex items-center gap-1 font-medium"
                                        >
                                            <Wand2 size={12} /> {tPersona('createWithWizard')}
                                        </button>
                                    </div>
                                    {personaFirstLoad ? (
                                        <Skeleton><SkeletonBar className="h-64 rounded-xl" /></Skeleton>
                                    ) : (
                                    <textarea
                                        className="w-full h-64 p-4 bg-gray-50 border border-gray-200 rounded-xl font-mono text-sm focus:outline-none focus:ring-2 focus:ring-gray-400 resize-none"
                                        value={personaData?.soul || ''}
                                        onChange={(e) => editPersona({ ...personaData!, soul: e.target.value })}
                                        onBlur={() => fetch('/api/user/soul', {
                                            method: 'PUT',
                                            headers: { 'Content-Type': 'application/json' },
                                            body: JSON.stringify({ content: personaData?.soul })
                                        })}
                                    />
                                    )}
                                </Section>

                                <Section title={tPersona('longTermMemory')}>
                                    {/* One setting for every account, so only an admin is offered it. */}
                                    {currentUser?.role === 'admin' && (
                                        <>
                                            <div className="flex flex-wrap items-center gap-4">
                                                <div className="flex items-center gap-2">
                                                    <span className="text-sm font-medium text-gray-700">{tPersona('maxRagSnippets')}</span>
                                                    <input
                                                        type="number"
                                                        min={1}
                                                        max={20}
                                                        value={localConfig.memory_rag_k ?? 5}
                                                        onChange={(e) => handleChange('memory_rag_k', Math.max(1, Math.min(20, parseInt(e.target.value) || 5)))}
                                                        className="w-14 px-2 h-9 bg-white border border-gray-200 rounded-lg text-sm text-center focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-gray-500"
                                                    />
                                                </div>
                                                <div className="flex items-center gap-2">
                                                    <span className="text-sm font-medium text-gray-700">{tPersona('minRelevance')}</span>
                                                    <input
                                                        type="number"
                                                        min={0}
                                                        max={100}
                                                        value={Math.round((localConfig.memory_rag_threshold ?? 0.3) * 100)}
                                                        onChange={(e) => {
                                                            const pct = Math.max(0, Math.min(100, parseInt(e.target.value) || 0));
                                                            handleChange('memory_rag_threshold', pct / 100);
                                                        }}
                                                        className="w-14 px-2 h-9 bg-white border border-gray-200 rounded-lg text-sm text-center focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-gray-500"
                                                    />
                                                </div>
                                            </div>
                                            <p className="text-xs text-gray-400 mt-1">{tPersona('ragDesc')}</p>
                                            <div className="flex flex-wrap items-center gap-4 mt-3">
                                                <div className="flex items-center gap-2">
                                                    <span className="text-sm font-medium text-gray-700">{tPersona('crossChatHints')}</span>
                                                    <input
                                                        type="number"
                                                        min={1}
                                                        max={5}
                                                        value={localConfig.cross_chat_hint_k ?? 2}
                                                        onChange={(e) => handleChange('cross_chat_hint_k', Math.max(1, Math.min(5, parseInt(e.target.value) || 2)))}
                                                        className="w-14 px-2 h-9 bg-white border border-gray-200 rounded-lg text-sm text-center focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-gray-500"
                                                    />
                                                </div>
                                            </div>
                                            <p className="text-xs text-gray-400 mt-1">{tPersona('crossChatHintsDesc')}</p>
                                        </>
                                    )}
                                    <div className={cn('flex flex-wrap gap-2', currentUser?.role === 'admin' && 'mt-3')}>
                                        <button
                                            onClick={() => setShowMemoryModal(true)}
                                            disabled={!localConfig.memory_enabled}
                                            className={cn(
                                                "text-sm px-3 py-2 rounded-lg transition-colors flex items-center gap-2",
                                                localConfig.memory_enabled
                                                    ? "bg-purple-50 text-purple-600 hover:bg-purple-100"
                                                    : "bg-gray-100 text-gray-400 cursor-not-allowed"
                                            )}
                                        >
                                            <Brain size={16} /> {tPersona('viewGraph')}
                                        </button>
                                        <button
                                            type="button"
                                            onClick={() => setShowUserIdentityModal(true)}
                                            className="text-sm px-3 py-2 rounded-lg transition-colors flex items-center gap-2 bg-amber-100 text-amber-700 hover:bg-amber-200"
                                        >
                                            <User size={16} /> {tPersona('userIdentity')}
                                        </button>
                                        <button
                                            type="button"
                                            onClick={() => setShowArchive(true)}
                                            className="text-sm px-3 py-2 rounded-lg transition-colors flex items-center gap-2 bg-gray-100 text-gray-700 hover:bg-gray-200 dark:bg-[#242424] dark:text-[#c8c8c8] dark:hover:bg-[#2a2a2a]"
                                        >
                                            <Folder size={16} /> {tPersona('archive')}
                                        </button>
                                    </div>
                                </Section>
                            </div>
                        )}

                        {activeTab === 'ai' && currentUser?.role === 'admin' && (
                            <div className="space-y-6">
                                <ModelRolesOverview
                                    rows={modelRoleRows}
                                    loading={(!modelRoles || modelRolesStale) && !modelRolesFailed}
                                    error={modelRolesFailed}
                                    onRetry={() => { setModelRolesFailed(false); setModelRolesRetry(n => n + 1); }}
                                    providerLabel={(provider, row) => {
                                        // An engine on this machine and the local model are both "Local";
                                        // the engine's name follows as the model.
                                        if (!provider) return row.source === 'local_engine' ? tAi('roleLocal') : '';
                                        if (provider === 'local') return tAi('roleLocal');
                                        if (provider === 'elevenlabs') return 'ElevenLabs';
                                        return PROVIDER_META.find(m => m.id === provider)?.label || provider;
                                    }}
                                    modelLabel={(row) => {
                                        // An engine row carries the config value (`docker` is how the speech
                                        // containers are reached, not what runs in them): name the engine.
                                        if (row.source !== 'local_engine') return row.model;
                                        const engine = (row.model || '').toLowerCase();
                                        if (row.role === 'ocr') return 'Tesseract';
                                        if (row.role === 'speech_to_text') return engine === 'local' ? 'faster-whisper' : 'Whisper';
                                        if (engine === 'docker' || engine === 'piper') return 'Piper';
                                        if (engine === 'chatterbox') return 'Chatterbox';
                                        return row.model;
                                    }}
                                    renderChoice={roleChoice}
                                    onPick={(row) => jumpToSetting(row.tab, `[data-setting-role="${row.role}"]`, true)}
                                />
                                <InferenceProfileSection currentProfile={localConfig.inference_profile || 'local'} onChanged={(profile) => {
                                    // A config refresh resets the draft (setLocalConfig(config) below):
                                    // with unsaved edits only this key is taken over, never the rest.
                                    setLocalConfig((prev: any) => ({ ...prev, inference_profile: profile }));
                                    if (!changed) onRefreshConfig?.();
                                }} />
                                <Section title={tAi('provider')} anchor="chat">
                                    {chatProviderSelect}
                                    {leanProfile && (!localConfig.provider || localConfig.provider === 'local') && (
                                        <p className="text-xs text-amber-700 mt-2">{tAi('needsProvider')}</p>
                                    )}
                                </Section>

                                {(!localConfig.provider || localConfig.provider === 'local') && (
                                    <Section title={tAi('localModelSettings')}>
                                        {/* The engine first, then the model picker of that engine: the GGUF picker and its
                                            download box are llama.cpp's and render only under it. Under Lean both engines
                                            show disabled with the profile's sentence, and no picker. */}
                                        <LocalEngineSection
                                            currentEngine={localConfig.local_engine || 'llama'}
                                            downloadModelStatus={downloadModelStatus}
                                            onChanged={({ engine, vllm_model }) => {
                                                // A config refresh resets the draft: with unsaved edits only these keys
                                                // are taken over, never the rest.
                                                setLocalConfig((prev: any) => ({ ...prev, local_engine: engine, vllm_model }));
                                                if (!changed) onRefreshConfig?.();
                                            }}
                                        >
                                        {localModelField}
                                        <p className="text-xs text-gray-400 mt-1 mb-4">{tAi('modelsDir')}</p>

                                        {onRequestModelPreview && (
                                            <div className="mb-4">
                                                {/* Stacked on a phone: side by side the button's label overflowed it. */}
                                                <div className="flex gap-2 items-end max-md:flex-col max-md:items-stretch">
                                                    <div className="flex-1">
                                                        <Input
                                                            label={tAi('downloadModelFromHf')}
                                                            value={hfDownloadRepo}
                                                            onChange={(v: string) => setHfDownloadRepo(v)}
                                                            type="text"
                                                            placeholder={tAi('downloadModelPlaceholder')}
                                                            disabled={downloadModelStatus?.status === 'downloading'}
                                                        />
                                                    </div>
                                                    <button
                                                        type="button"
                                                        onClick={() => { onRequestModelPreview(hfDownloadRepo); }}
                                                        disabled={!hfDownloadRepo.trim() || downloadModelStatus?.status === 'downloading'}
                                                        className="px-3 bg-gray-900 dark:bg-[#e6e6e6] text-white dark:text-[#181818] hover:bg-black dark:hover:bg-[#f5f5f5] dark:shadow-none disabled:bg-gray-300 disabled:text-gray-500 rounded-lg transition-colors h-10 flex items-center justify-center gap-2 min-w-[100px]"
                                                        title={tAi('downloadModelButton')}
                                                    >
                                                        {downloadModelStatus?.status === 'downloading' ? (
                                                            <Loader2 size={18} className="animate-spin" />
                                                        ) : (
                                                            <Download size={18} />
                                                        )}
                                                        {downloadModelStatus?.status === 'downloading' ? tAi('downloadModelDownloading') : tAi('downloadModelButton')}
                                                    </button>
                                                </div>
                                                {downloadModelStatus?.status === 'downloading' && (
                                                    <div className="mt-3 space-y-2">
                                                        <div className="flex items-center justify-between text-xs text-gray-600">
                                                            <span>
                                                                {downloadModelStatus.bytes_done != null && downloadModelStatus.bytes_total != null
                                                                    ? `${(downloadModelStatus.bytes_done / (1024 * 1024)).toFixed(2)} MB / ${(downloadModelStatus.bytes_total / (1024 * 1024)).toFixed(2)} MB`
                                                                    : downloadModelStatus.progress_pct != null ? `${Math.round(downloadModelStatus.progress_pct)}%` : ''}
                                                            </span>
                                                            {downloadModelStatus.speed_str && <span>{downloadModelStatus.speed_str}</span>}
                                                        </div>
                                                        <div className="h-2 bg-gray-100 rounded-full overflow-hidden">
                                                            <div
                                                                className="h-full bg-gray-900 rounded-full transition-[width] duration-300"
                                                                style={{ width: `${downloadModelStatus.progress_pct ?? 0}%` }}
                                                            />
                                                        </div>
                                                        {onCancelModelDownload && (
                                                            <button
                                                                type="button"
                                                                onClick={onCancelModelDownload}
                                                                className="text-xs font-medium text-red-600 hover:text-red-700"
                                                            >
                                                                {tAi('downloadModelCancel')}
                                                            </button>
                                                        )}
                                                    </div>
                                                )}
                                                {downloadModelStatus?.status === 'error' && downloadModelStatus?.message && (
                                                    <p className="text-xs text-red-600 mt-1">{downloadModelStatus.message}</p>
                                                )}
                                                {downloadModelStatus?.status === 'done' && (
                                                    <p className="text-xs text-green-600 mt-1">{tAi('downloadModelSuccess')}</p>
                                                )}
                                            </div>
                                        )}

                                        </LocalEngineSection>

                                        {!leanProfile && (<>
                                        <div className="grid grid-cols-2 gap-4 mt-4 max-md:grid-cols-1">
                                            <Input
                                                label={tAi('contextWindow')}
                                                value={localConfig.n_ctx || 8192}
                                                onChange={(v: string) => handleChange('n_ctx', parseInt(v))}
                                                type="number"
                                            />
                                            {/* GPU layers and the prompt cache are llama.cpp's; vLLM sizes itself (fit check). */}
                                            {!vllmEngine && <Input
                                                label={tAi('gpuLayers')}
                                                value={localConfig.gpu_layers ?? -1}
                                                onChange={(v: string) => handleChange('gpu_layers', parseInt(v))}
                                                type="number"
                                            />}
                                        </div>

                                        {!vllmEngine && <div className="mt-4">
                                            <Switch
                                                label={tAi('promptCacheAuto')}
                                                description={tAi('promptCacheAutoDesc')}
                                                checked={localConfig.llama_cache_ram === -1}
                                                onChange={(v: boolean) => handleChange('llama_cache_ram', v ? -1 : 4096)}
                                            />
                                            {localConfig.llama_cache_ram !== -1 && (
                                                <div className="mt-3">
                                                    <Input
                                                        label={tAi('promptCacheRam')}
                                                        value={localConfig.llama_cache_ram ?? 4096}
                                                        onChange={(v: string) => {
                                                            const n = parseInt(v, 10);
                                                            if (!Number.isNaN(n)) handleChange('llama_cache_ram', Math.max(0, Math.min(16384, n)));
                                                        }}
                                                        type="number"
                                                    />
                                                    <p className="text-xs text-gray-400 mt-1">{tAi('promptCacheRamDesc')}</p>
                                                </div>
                                            )}
                                            {localConfig.llama_cache_ram === -1 && (
                                                <p className="text-xs text-gray-400 mt-2">{tAi('promptCacheAutoInfo')}</p>
                                            )}
                                        </div>}
                                        </>)}
                                    </Section>
                                )}

                                {PROVIDERS.map(p => {
                                    if (localConfig.provider !== p.id) return null;
                                    const hasKey = providerHasKey(p.id);

                                    return (
                                        <Section key={p.id} title={`${p.label} – ${tAi('provider')}`}>
                                            {keyStateKnown && !hasKey && (
                                                <div className="p-3 bg-yellow-50 text-yellow-700 text-sm rounded-lg mb-4 flex items-center gap-2">
                                                    <Shield size={16} />
                                                    <span>{tAi('apiKeyMissing')}</span>
                                                </div>
                                            )}
                                            {storedKeys === 'error' && (
                                                <div className="p-3 bg-yellow-50 text-yellow-700 text-sm rounded-lg mb-4 flex items-center gap-2">
                                                    <Shield size={16} />
                                                    <span>{tGeneral('keyStateUnknown')}</span>
                                                </div>
                                            )}
                                            {chatApiModelField}
                                        </Section>
                                    );
                                })}

                                {/* DeepSeek thinking effort. Shown whenever any job can reach DeepSeek
                                    (a key, or any lane naming it), not only as the main provider: the
                                    backend sends it on every DeepSeek call (web/lib/deepseekEffort.ts). */}
                                {deepseekInUse(localConfig, providerHasKey('deepseek')) && (() => {
                                    const effort = effortSelectValue(localConfig.deepseek_reasoning_effort);
                                    return (
                                        <Section title={tAi('deepseekEffort')}>
                                            <p className="text-xs text-gray-500 mb-3">{tAi('deepseekEffortDesc')}</p>
                                            <Select
                                                label={tAi('deepseekEffortLevel')}
                                                value={effort.value}
                                                onChange={(v: string) => handleChange('deepseek_reasoning_effort', v)}
                                                options={[
                                                    { value: '', label: tAi('deepseekEffortDefault') },
                                                    { value: 'low', label: tAi('deepseekEffortLow') },
                                                    { value: 'high', label: tAi('deepseekEffortHigh') },
                                                    { value: 'max', label: tAi('deepseekEffortMax') },
                                                ]}
                                            />
                                            {effort.invalid && (
                                                <p className="text-xs text-amber-700 ml-1 mt-2">
                                                    {tAi('deepseekEffortInvalid', { value: effort.value })}
                                                </p>
                                            )}
                                        </Section>
                                    );
                                })()}

                                {/* Context effort: the per-reply token budget. Deliberately OUTSIDE the
                                    local-model section - it is the setting that matters most for a paid
                                    API, where every reply resends and bills the whole history. */}
                                {contextEffort && contextEffort.steps.length > 1 && (
                                    <Section title={tAi('contextEffort')}>
                                        <p className="text-xs text-gray-500">{tAi('contextEffortDesc')}</p>
                                        {(() => {
                                            const steps = contextEffort.steps;
                                            const saved = Number(localConfig.context_compress_tokens ?? contextEffort.current);
                                            // Land an out-of-ladder value (0 = window-based, or a hand-edited
                                            // number) on the nearest rung rather than leaving the handle at an
                                            // index the ladder has no name for.
                                            const target = saved > 0 ? saved : contextEffort.max;
                                            let idx = 0;
                                            steps.forEach((s, i) => {
                                                if (Math.abs(s - target) < Math.abs(steps[idx] - target)) idx = i;
                                            });
                                            return (
                                                <>
                                                    <input
                                                        type="range"
                                                        min={0}
                                                        max={steps.length - 1}
                                                        step={1}
                                                        value={idx}
                                                        onChange={(e) => handleChange('context_compress_tokens', steps[parseInt(e.target.value)])}
                                                        className="w-full accent-gray-900 dark:accent-[#d9d9d9] mt-3"
                                                        disabled={!contextEffort.applies}
                                                    />
                                                    <div className="flex justify-between text-xs text-gray-400 mt-1">
                                                        <span>{tAi('contextEffortCheapest')}</span>
                                                        <span className="font-medium text-gray-600 dark:text-gray-300">
                                                            {tAi('contextEffortValue', { tokens: steps[idx].toLocaleString() })}
                                                        </span>
                                                        <span>{tAi('contextEffortFull')}</span>
                                                    </div>
                                                    {!contextEffort.applies && (
                                                        <p className="text-xs text-amber-600 mt-2">{tAi('contextEffortLocal')}</p>
                                                    )}
                                                </>
                                            );
                                        })()}
                                    </Section>
                                )}

                                {/* Vision model. Whether the main provider can read images is the
                                    backend's answer (the overview's vision row, model_roles), which
                                    checks the model too and already reflects the unsaved draft. */}
                                {(() => {
                                    const selectedVisionProvider = localConfig.vision_provider || '';
                                    return (
                                        <Section title={tAi('visionModel')} anchor="vision">
                                            {!selectedVisionProvider && visionRole?.source === 'follows_main' && (
                                                <p className="text-xs text-green-600 mb-3 flex items-center gap-1">
                                                    <span>✓</span> {tAi('visionSameProvider')}
                                                </p>
                                            )}
                                            {!selectedVisionProvider && visionRole?.source === 'unavailable' && visionRole.reason === 'main_cannot_see' && (
                                                <p className="text-xs text-amber-700 mb-3">{tAi('visionMainCannot')}</p>
                                            )}
                                            {/* The description says the same as the amber line; one of them is enough. */}
                                            {!(!selectedVisionProvider && visionRole?.reason === 'main_cannot_see') && (
                                                <p className="text-xs text-gray-400 mb-3">{tAi('visionProviderDesc')}</p>
                                            )}
                                            {visionProviderSelect}
                                            {selectedVisionProvider === 'local' && (
                                                <p className="text-xs text-gray-400 mt-2">{tAi('visionLocalHint')}</p>
                                            )}
                                            {visionModelField && <div className="mt-3">{visionModelField}</div>}
                                        </Section>
                                    );
                                })()}

                                {/* Browser-agent LLM lane: a dedicated (ideally vision-capable)
                                    model only for browser_agent runs - the browser loop needs
                                    strict structured output on every step and gains more from
                                    NATIVE vision than chat does (scrolling and layout are
                                    spatial decisions). Empty = ride the main model, as before. */}
                                {(() => {
                                    const selectedBrowserProvider = localConfig.browser_agent_provider || '';
                                    return (
                                        <Section title={tAi('browserAgentModel')} anchor="browser_agent">
                                            <p className="text-xs text-gray-400 mb-3">{tAi('browserAgentProviderDesc')}</p>
                                            {browserProviderSelect}
                                            {browserModelField && <div className="mt-3">{browserModelField}</div>}
                                        </Section>
                                    );
                                })()}

                                {/* OCR for scanned PDFs: Tesseract (free, local) or the vision
                                    model above (one model call PER PAGE - real spend). */}
                                <Section title={tAi('ocrEngine')} anchor="ocr">
                                    <p className="text-xs text-gray-400 mb-3">{tAi('ocrEngineDesc')}</p>
                                    {ocrEngineSelect}
                                </Section>

                                <Section title={tAdvanced('subAgents')}>
                                    <Switch
                                        label={tInterface('separateTerminals')}
                                        description={tInterface('separateTerminalsDesc')}
                                        checked={localConfig.sub_agents_in_separate_terminals ?? true}
                                        onChange={(v: boolean) => handleChange('sub_agents_in_separate_terminals', v)}
                                    />
                                    <div className="mt-4" data-setting-role="subagents">
                                        {subagentProviderSelect}
                                    </div>
                                    {(() => {
                                        // Effective provider for tool/workflow calls: the sub-agent provider when set,
                                        // otherwise the main provider. Mirrors the Thinker model picker below.
                                        const sp = toolModelProvider;
                                        const isLocal = sp === 'local';
                                        const p = PROVIDERS.find(pr => pr.id === sp);
                                        const def = !isLocal && p ? (localConfig[`api_model_${p.id}`] || p.defaultModel) : '';
                                        const list = !isLocal && p ? (apiModels?.[p.id] ?? []) : [];
                                        const modelOpts = isLocal
                                            ? (availableModels ?? []).map(m => ({ value: m, label: m }))
                                            : [
                                                ...(def ? [{ value: def, label: list.includes(def) ? def : `${def} (${tAdvanced('failoverProviderDefault')})` }] : []),
                                                ...list.filter(m => m !== def).map(m => ({ value: m, label: m })),
                                              ];
                                        // A stored model of another provider: the runtime ignores it, so the
                                        // picker says so instead of the generic current-value entry.
                                        const ignored = !!toolModel && toolModelFits === false;
                                        const spLabel = p ? p.label : (isLocal ? 'Local' : sp);
                                        if (isLocal && vllmEngine) {
                                            return <div className="mt-3">{vllmModelLine(tAdvanced('toolWorkflowModel'))}</div>;
                                        }
                                        return (
                                            <div className="mt-3">
                                                <Select
                                                    label={tAdvanced('toolWorkflowModel')}
                                                    value={toolModel}
                                                    onChange={(v: string) => handleChange('subagent_model', v || '')}
                                                    options={[
                                                        { value: '', label: tAdvanced('sameAsMainChat') },
                                                        ...(ignored ? [{ value: toolModel, label: tAdvanced('toolModelIgnoredOption', { model: toolModel }) }] : []),
                                                        ...modelOpts.filter(o => !ignored || o.value !== toolModel),
                                                    ]}
                                                />
                                                {ignored && (
                                                    <p className="text-xs text-amber-700 mt-2">{tAdvanced('toolModelIgnored', { model: toolModel, provider: spLabel, same: tAdvanced('sameAsMainChat') })}</p>
                                                )}
                                            </div>
                                        );
                                    })()}
                                    <div className="h-4" />
                                    <Switch
                                        label={tAdvanced('subAgentTimeout')}
                                        description={tAdvanced('subAgentTimeoutDesc')}
                                        checked={localConfig.subagent_timeout_enabled ?? true}
                                        onChange={(v: boolean) => handleChange('subagent_timeout_enabled', v)}
                                    />
                                    {localConfig.subagent_timeout_enabled && (
                                        <div className="mt-2 pl-4 border-l-2 border-gray-100">
                                            <Input
                                                label={tAdvanced('timeoutMinutes')}
                                                value={localConfig.subagent_timeout_minutes || 120}
                                                onChange={(v: string) => handleChange('subagent_timeout_minutes', parseInt(v))}
                                                type="number"
                                            />
                                        </div>
                                    )}
                                </Section>

                                <Section title={tAdvanced('thinker')} anchor="thinking">
                                    <p className="text-sm text-gray-600 mb-3">{tAdvanced('thinkerProviderDesc')}</p>
                                    {thinkingProviderSelect}
                                    {thinkingModelSelect && (
                                        <div className="mt-3">
                                            {thinkingModelSelect}
                                            <p className="text-xs text-gray-500 mt-1">{tAdvanced('thinkerModelDesc')}</p>
                                        </div>
                                    )}
                                </Section>

                                <div className="mt-4 p-4 bg-gray-50 rounded-lg border border-gray-100">
                                    <div className="flex items-center justify-between mb-3">
                                        <label className="text-sm font-medium text-gray-700">{tAi('temperature')}</label>
                                        <div className="flex items-center gap-2">
                                            <span className="text-xs text-gray-500">{tAi('auto')}</span>
                                            <button
                                                onClick={() => handleChange('temperature_auto', !localConfig.temperature_auto)}
                                                className={`relative inline-flex h-5 w-9 items-center rounded-full transition-colors ${
                                                    localConfig.temperature_auto ? 'bg-gray-800 dark:bg-[#d9d9d9]' : 'bg-gray-300 dark:bg-[#333333]'
                                                }`}
                                            >
                                                <span
                                                    className={`inline-block h-4 w-4 transform rounded-full bg-white transition-transform ${
                                                        localConfig.temperature_auto ? 'translate-x-4 dark:bg-[#1a1a1a]' : 'translate-x-1 dark:bg-[#e8e8e8]'
                                                    }`}
                                                />
                                            </button>
                                        </div>
                                    </div>
                                    {localConfig.temperature_auto ? (
                                        <div className="bg-blue-50 border border-blue-200 rounded-lg p-3">
                                            <div className="flex items-center gap-2 text-blue-700">
                                                <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M13 10V3L4 14h7v7l9-11h-7z" />
                                                </svg>
                                                <span className="text-sm font-medium">{tAi('adaptiveTemperature')}</span>
                                            </div>
                                            <p className="text-xs text-blue-600 mt-1">
                                                {tAi('adaptiveDesc')}
                                            </p>
                                            <ul className="text-xs text-blue-600 mt-1 space-y-0.5 ml-4 list-disc">
                                                <li><strong>0.1-0.3:</strong> {tAi('tempMath')}</li>
                                                <li><strong>0.4-0.6:</strong> {tAi('tempGeneral')}</li>
                                                <li><strong>0.7-0.9:</strong> {tAi('tempCreative')}</li>
                                            </ul>
                                        </div>
                                    ) : (
                                        <>
                                            <div className="flex items-center justify-between mb-1">
                                                <span className="text-xs text-gray-500">Manual: {localConfig.temperature ?? 0.7}</span>
                                            </div>
                                            <input
                                                type="range" min="0" max="2" step="0.1"
                                                value={localConfig.temperature ?? 0.7}
                                                onChange={(e) => handleChange('temperature', parseFloat(e.target.value))}
                                                className="w-full accent-blue-500"
                                            />
                                            <div className="flex justify-between text-xs text-gray-400 mt-1">
                                                <span>{tAi('strict')}</span>
                                                <span>{tAi('balanced')}</span>
                                                <span>{tAi('creative')}</span>
                                            </div>
                                        </>
                                    )}
                                </div>
                            </div>
                        )}

                        {activeTab === 'usage' && (
                            <div className="space-y-6">
                                <Section title={tUsage('title')}>
                                    {fx && usage?.costs_visible !== false && (
                                        // Pulled up level with the section heading: it belongs to
                                        // the panel as a whole, not to the paragraph under it.
                                        <div className="flex justify-end -mt-9 mb-3 relative z-10">
                                            <div className="inline-flex rounded-lg border border-gray-200 dark:border-[#2a2a2a] overflow-hidden">
                                                {(['EUR', 'USD'] as const).map(cur => (
                                                    <button key={cur} type="button"
                                                            onClick={() => setConvertTo(convertTo === cur ? null : cur)}
                                                            className={cn("px-3 transition-colors",
                                                                convertTo === cur
                                                                    ? "py-1.5 text-sm font-semibold bg-gray-200 text-black dark:bg-[#d9d9d9] dark:text-black"
                                                                    : "py-1.5 text-xs text-gray-400 hover:text-gray-600 dark:hover:text-gray-200")}>
                                                        {cur}
                                                    </button>
                                                ))}
                                            </div>
                                        </div>
                                    )}
                                    <p className="text-xs text-gray-500">{tUsage('desc')}</p>
                                    {/* The last load failed and no figures are on screen (none yet, or
                                        an account with no calls): say so, with the way to try again. */}
                                    {usageFailed && (!usage || usage.totals.calls === 0) ? (
                                        <div className="flex items-center justify-between gap-4 mt-4">
                                            <p className="text-xs text-red-600">{tUsage('loadFailed')}</p>
                                            <button type="button" onClick={loadUsage} disabled={usageLoading}
                                                    className="shrink-0 inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs rounded-lg border border-gray-300 dark:border-gray-600 text-gray-700 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800 disabled:opacity-50">
                                                <RefreshCw className={`w-3.5 h-3.5 ${usageLoading ? 'animate-spin' : ''}`} />
                                                {tUsage('refresh')}
                                            </button>
                                        </div>
                                    ) : !usage ? (
                                        // The card in its common state: the three figures, one provider
                                        // line, the per-account table and the refresh row.
                                        <Skeleton label={tUsage('loading')} className="mt-4">
                                            <div className="grid grid-cols-3 gap-4 max-md:grid-cols-1">
                                                {[56, 40, 48].map(w => (
                                                    <div key={w} className="flex flex-col gap-2 pt-1">
                                                        <SkeletonBar className="h-6" style={{ width: `${w}%` }} />
                                                        <SkeletonBar className="h-2.5 w-20" />
                                                    </div>
                                                ))}
                                            </div>
                                            <div className="mt-6 flex flex-col gap-2">
                                                <SkeletonBar className="h-2.5 w-28" />
                                                <SkeletonBar className="h-2.5 w-2/3" />
                                                <SkeletonBar className="mt-3 h-1.5 w-full" />
                                            </div>
                                            <div className="mt-6">
                                                <SkeletonRows count={3} widths={[[24, 16, 16, 16]]} rowClassName="h-9 justify-between" />
                                            </div>
                                            <div className="mt-4 flex items-center justify-between gap-4">
                                                <SkeletonBar className="h-2.5 w-1/2" />
                                                <SkeletonBar className="h-8 w-24 rounded-lg" />
                                            </div>
                                        </Skeleton>
                                    ) : usage.totals.calls === 0 ? (
                                        <p className="text-xs text-gray-400 mt-4">{tUsage('empty')}</p>
                                    ) : (
                                        <>
                                            <div className="grid grid-cols-3 gap-4 mt-4 max-md:grid-cols-1">
                                                <div>
                                                    <div className="text-2xl font-semibold text-gray-800 dark:text-gray-100">
                                                        {usage.totals.tokens.toLocaleString()}
                                                    </div>
                                                    <div className="text-xs text-gray-500">{tUsage('totalTokens')}</div>
                                                </div>
                                                <div>
                                                    <div className="text-2xl font-semibold text-gray-800 dark:text-gray-100">
                                                        {usage.totals.calls.toLocaleString()}
                                                    </div>
                                                    <div className="text-xs text-gray-500">{tUsage('requests')}</div>
                                                </div>
                                                {usage.costs_visible !== false && (
                                                    <div>
                                                        {(() => {
                                                            const { head, unknown, mixed } = moneyParts(usage.totals.currencies, usage.totals.usd);
                                                            return (<>
                                                                <div className="text-2xl font-semibold text-gray-800 dark:text-gray-100">{head}</div>
                                                                <div className="text-xs text-gray-500">{tUsage('estimatedCost')}</div>
                                                                {head === NO_FIGURE && (
                                                                    <div className="text-xs text-gray-400 mt-1">
                                                                        {mixed ? tUsage('mixedCurrencies') : tUsage('noFigure')}
                                                                    </div>
                                                                )}
                                                            </>);
                                                        })()}
                                                    </div>
                                                )}
                                            </div>
                                            {Object.keys(usage.totals.providers || {}).length > 0 && (
                                                <div className="mt-6">
                                                    <div className="text-xs font-medium text-gray-500 mb-1">{tUsage('byProvider')}</div>
                                                    <p className="text-xs text-gray-400 mb-3">{tUsage('byProviderDesc')}</p>
                                                    {breakdownRows(usage.totals.providers, usage.totals.tokens,
                                                        usage.costs_visible !== false,
                                                        (key) => {
                                                            const [prov, ...rest] = key.split('/');
                                                            return (<><span className="capitalize">{prov}</span>
                                                                <span className="text-gray-400"> · {rest.join('/')}</span></>);
                                                        })}
                                                </div>
                                            )}
                                            <table className="w-full mt-6 text-sm">
                                                <thead>
                                                    <tr className="text-xs text-gray-500 text-left border-b border-gray-200 dark:border-gray-700">
                                                        <th className="py-2 font-medium">{tUsage('user')}</th>
                                                        <th className="py-2 font-medium text-right">{tUsage('inTokens')}</th>
                                                        <th className="py-2 font-medium text-right">{tUsage('outTokens')}</th>
                                                        {usage.costs_visible !== false && (
                                                            <th className="py-2 font-medium text-right">{tUsage('estimatedCost')}</th>
                                                        )}
                                                    </tr>
                                                </thead>
                                                <tbody>
                                                    {usage.users.map((u) => (
                                                        <tr key={u.scope} className="border-b border-gray-100 dark:border-gray-800">
                                                            <td className="py-2 text-gray-800 dark:text-gray-200">{u.username}</td>
                                                            <td className="py-2 text-right tabular-nums">{u.input_tokens.toLocaleString()}</td>
                                                            <td className="py-2 text-right tabular-nums">{u.output_tokens.toLocaleString()}</td>
                                                            {usage.costs_visible !== false && (
                                                                <td className="py-2 text-right tabular-nums">{money(u.currencies, u.usd)}</td>
                                                            )}
                                                        </tr>
                                                    ))}
                                                </tbody>
                                            </table>
                                            <div className="flex items-center justify-between gap-4 mt-4">
                                                <p className="text-xs text-gray-400">{tUsage('note', { days: usage.days })}</p>
                                                <button type="button" onClick={loadUsage} disabled={usageLoading}
                                                        className="shrink-0 inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs rounded-lg border border-gray-300 dark:border-gray-600 text-gray-700 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800 disabled:opacity-50">
                                                    <RefreshCw className={`w-3.5 h-3.5 ${usageLoading ? 'animate-spin' : ''}`} />
                                                    {tUsage('refresh')}
                                                </button>
                                            </div>
                                            {usage.totals.estimated_usd_incomplete && (
                                                <p className="text-xs text-amber-600 mt-1">{tUsage('unknownModels')}</p>
                                            )}
                                            {usage.totals.calls > 0 && usage.totals.tokens === 0 && (
                                                <p className="text-xs text-amber-600 mt-1">{tUsage('legacyLedger')}</p>
                                            )}
                                        </>
                                    )}
                                </Section>

                                {usage && usage.daily.length > 0 && (
                                    <Section title={tUsage('lastDays')}>
                                        {(() => {
                                            const week = usage.daily.slice(-7);
                                            const peak = Math.max(...week.map(d => d.tokens), 1);
                                            const W = 100, H = 34, gap = 2.4;
                                            const bw = (W - gap * (week.length - 1)) / week.length;
                                            const peakY = H - (H * (peak / peak)) + 0.4;
                                            return (
                                                <>
                                                    <svg viewBox={`0 0 ${W} ${H + 1}`} className="w-full h-28 mt-3" preserveAspectRatio="none" role="img">
                                                        {/* Dashed line marking the peak day, so a bar is read against
                                                            the busiest day rather than against nothing. */}
                                                        <line x1="0" y1={peakY} x2={W} y2={peakY}
                                                              className="stroke-gray-400 dark:stroke-gray-500"
                                                              strokeWidth="0.3" strokeDasharray="1.6 1.4" vectorEffect="non-scaling-stroke" />
                                                        {week.map((d, i) => {
                                                            const h = Math.max(d.tokens ? 0.6 : 0, (d.tokens / peak) * H);
                                                            return (
                                                                <rect key={d.day} x={i * (bw + gap)} y={H - h} width={bw} height={h}
                                                                      rx="0.6"
                                                                      onClick={() => d.tokens && setUsageDay(d)}
                                                                      className={cn("fill-gray-400 dark:fill-[#d9d9d9]",
                                                                          d.tokens && "cursor-pointer hover:fill-gray-600 dark:hover:fill-white")}>
                                                                    <title>{`${d.day}: ${d.tokens.toLocaleString()} · ${d.calls}`}</title>
                                                                </rect>
                                                            );
                                                        })}
                                                    </svg>
                                                    <div className="flex justify-between text-[10px] text-gray-400 mt-1">
                                                        {week.map(d => (
                                                            <span key={d.day} className="flex-1 text-center">{d.day.slice(5)}</span>
                                                        ))}
                                                    </div>
                                                    <p className="text-xs text-gray-400 mt-2">
                                                        {tUsage('peakDay', { tokens: peak.toLocaleString() })}
                                                    </p>
                                                </>
                                            );
                                        })()}

                                        <div className="mt-5 space-y-3">
                                            {(usage.costs_visible === false ? [] : usage.users).map((u) => (
                                                <div key={`share-${u.scope}`}>
                                                    <div className="flex justify-between text-xs">
                                                        <span className="text-gray-700 dark:text-gray-300">{u.username}</span>
                                                        <span className="text-gray-500 tabular-nums">
                                                            {tUsage('shareLine', {
                                                                percent: ((u.tokens ? u.token_share : u.call_share) ?? 0).toFixed(1),
                                                                calls: u.calls.toLocaleString(),
                                                                tokens: u.tokens.toLocaleString(),
                                                            })}
                                                        </span>
                                                    </div>
                                                    <div className="h-1.5 mt-1 rounded bg-gray-200 dark:bg-gray-700 overflow-hidden">
                                                        <div className="h-full bg-gray-500 dark:bg-[#d9d9d9]"
                                                             style={{ width: `${Math.max(1, (u.tokens ? u.token_share : u.call_share) ?? 0)}%` }} />
                                                    </div>
                                                </div>
                                            ))}
                                        </div>
                                    </Section>
                                )}

                                {usageDay && (
                                    <div className="fixed inset-0 z-[110] flex items-center justify-center bg-black/50 backdrop-blur-sm p-4"
                                         onClick={() => setUsageDay(null)}>
                                        <div className="bg-white dark:bg-[#181818] rounded-2xl border border-gray-200 dark:border-gray-700 shadow-xl w-full max-w-md overflow-hidden"
                                             onClick={(e) => e.stopPropagation()}>
                                            <div className="flex items-center justify-between px-5 py-4 border-b border-gray-100 dark:border-gray-800">
                                                <div>
                                                    <h3 className="text-base font-semibold text-gray-900 dark:text-gray-100">{usageDay.day}</h3>
                                                    <p className="text-xs text-gray-500">
                                                        {tUsage('dayTotals', {
                                                            tokens: usageDay.tokens.toLocaleString(),
                                                            calls: usageDay.calls.toLocaleString(),
                                                        })}
                                                    </p>
                                                </div>
                                                <button type="button" onClick={() => setUsageDay(null)} className="text-gray-400 hover:text-gray-600">
                                                    <X className="w-5 h-5" />
                                                </button>
                                            </div>
                                            <div className="px-5 py-4">
                                                {(() => {
                                                    const lanes = Object.entries(usageDay.lanes || {})
                                                        .sort((a, b) => b[1].tokens - a[1].tokens);
                                                    if (!lanes.length) return (<p className="text-xs text-gray-400">{tUsage('dayNoLanes')}</p>);
                                                    return (<div className="space-y-3">
                                                        {lanes.map(([lane, v]) => (
                                                            <div key={lane}>
                                                                <div className="flex justify-between text-xs">
                                                                    {/* next-intl renders the KEY PATH for a missing
                                                                        message, so an unlabelled lane showed up as
                                                                        "settings.usage.lane_coder". A lane name is
                                                                        data, not a fixed list - the backend can add
                                                                        one - so the fallback has to be the lane
                                                                        itself. */}
                                                                    <span className="text-gray-700 dark:text-gray-300 capitalize">
                                                                        {tUsage.has?.(`lane_${lane}`) ? tUsage(`lane_${lane}`) : lane}
                                                                    </span>
                                                                    <span className="text-gray-500 tabular-nums">
                                                                        {v.tokens.toLocaleString()} · {v.calls}
                                                                        {usage?.costs_visible !== false ? ` · ${money(v.currencies, v.usd)}` : ''}
                                                                    </span>
                                                                </div>
                                                                <div className="h-1.5 mt-1 rounded bg-gray-200 dark:bg-gray-700 overflow-hidden">
                                                                    <div className="h-full bg-gray-500 dark:bg-[#d9d9d9]"
                                                                         style={{ width: `${Math.max(2, (v.tokens / Math.max(1, usageDay.tokens)) * 100)}%` }} />
                                                                </div>
                                                            </div>
                                                        ))}
                                                    </div>);
                                                })()}
                                                {Object.keys(usageDay.providers || {}).length > 0 && (
                                                    <div className="mt-5 pt-4 border-t border-gray-100 dark:border-gray-800">
                                                        <div className="text-xs font-medium text-gray-500 mb-3">{tUsage('byProvider')}</div>
                                                        {breakdownRows(usageDay.providers, usageDay.tokens,
                                                            usage?.costs_visible !== false,
                                                            (key) => key.replace('/', ' · '))}
                                                    </div>
                                                )}
                                            </div>
                                        </div>
                                    </div>
                                )}

                                {usage && usage.costs_visible !== false && (
                                    <Section title={tUsage('elsewhere')}>
                                        <p className="text-xs text-gray-500">
                                            {tUsage('elsewhereDesc', {
                                                days: usage.days,
                                                total: usage.totals.tokens.toLocaleString(),
                                            })}
                                        </p>
                                        <div className="mt-3 divide-y divide-gray-100 dark:divide-gray-800">
                                            {prices.map((p) => {
                                                // Each provider is quoted at ITS cheapest model for these
                                                // exact tokens - which model that is depends on the
                                                // input/output ratio, so it is decided here, not by a
                                                // fixed "representative model" that could flatter one side.
                                                // With a target currency chosen, the whole comparison is
                                                // quoted in it - otherwise the cheapest row would be picked
                                                // by comparing euros against dollars.
                                                const f = convertTo && fx
                                                    ? (p.currency === convertTo ? 1
                                                        : p.currency === 'EUR' ? fx.rate : 1 / fx.rate)
                                                    : 1;
                                                const priced = p.models.map(m => ({
                                                    ...m,
                                                    cost: ((usage.totals.input_tokens * m.input_per_1m
                                                        + usage.totals.output_tokens * m.output_per_1m) / 1_000_000) * f,
                                                })).sort((a, b) => a.cost - b.cost);
                                                const best = priced[0];
                                                return (
                                                    <button key={p.provider} type="button"
                                                            onClick={() => setOpenPrice(p.provider)}
                                                            className="w-full flex justify-between items-center py-2 text-sm text-left">
                                                        <span className="text-gray-800 dark:text-gray-200">{p.label}</span>
                                                        <span className="tabular-nums text-gray-600 dark:text-gray-300">
                                                            ~{(convertTo || p.currency) === 'EUR' ? '€' : '$'}{best ? best.cost.toFixed(2) : '0.00'}
                                                        </span>
                                                    </button>
                                                );
                                            })}
                                            <div>
                                                <button type="button"
                                                        onClick={() => setOpenPrice(openPrice === '__custom__' ? null : '__custom__')}
                                                        className="w-full flex justify-between items-center py-2 text-sm text-left">
                                                    <span className="text-gray-800 dark:text-gray-200">
                                                        {customPrice.label.trim() || tUsage('custom')}
                                                    </span>
                                                    <span className="tabular-nums text-gray-600 dark:text-gray-300">
                                                        ~${((usage.totals.input_tokens * (parseFloat(customPrice.input) || 0)
                                                            + usage.totals.output_tokens * (parseFloat(customPrice.output) || 0)) / 1_000_000).toFixed(2)}
                                                    </span>
                                                </button>
                                                {openPrice === '__custom__' && (
                                                    <div className="grid grid-cols-3 gap-3 pb-3 max-md:grid-cols-1">
                                                        <Input label={tUsage('customName')} value={customPrice.label}
                                                               onChange={(v: string) => setCustomPrice(c => ({ ...c, label: v }))} />
                                                        <Input label={tUsage('customInput')} value={customPrice.input} type="number"
                                                               onChange={(v: string) => setCustomPrice(c => ({ ...c, input: v }))} />
                                                        <Input label={tUsage('customOutput')} value={customPrice.output} type="number"
                                                               onChange={(v: string) => setCustomPrice(c => ({ ...c, output: v }))} />
                                                    </div>
                                                )}
                                            </div>
                                        </div>
                                        <p className="text-xs text-gray-400 mt-3">
                                            {asOfLabel ? `${tUsage('asOf', { date: asOfLabel })} ` : ''}{tUsage('priceFootnote')}
                                        </p>
                                    </Section>
                                )}

                                {/* Provider detail: the whole model list with what each one would
                                    have cost for THESE tokens, so the headline figure on the row
                                    can be checked rather than trusted. */}
                                {usage && openPrice && openPrice !== '__custom__' && (() => {
                                    const p = prices.find(x => x.provider === openPrice);
                                    if (!p) return null;
                                    const f = convertTo && fx
                                        ? (p.currency === convertTo ? 1
                                            : p.currency === 'EUR' ? fx.rate : 1 / fx.rate)
                                        : 1;
                                    const sym = (convertTo || p.currency) === 'EUR' ? '€' : '$';
                                    const priced = p.models.map(m => ({
                                        ...m,
                                        input_per_1m: m.input_per_1m * f,
                                        output_per_1m: m.output_per_1m * f,
                                        cost: ((usage.totals.input_tokens * m.input_per_1m
                                            + usage.totals.output_tokens * m.output_per_1m) / 1_000_000) * f,
                                    })).sort((a, b) => a.cost - b.cost);
                                    return (
                                        <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/50 backdrop-blur-sm p-4"
                                             onClick={() => setOpenPrice(null)}>
                                            <div className="bg-white dark:bg-[#181818] rounded-2xl border border-gray-200 dark:border-gray-700 shadow-xl w-full max-w-lg overflow-hidden"
                                                 onClick={(e) => e.stopPropagation()}>
                                                <div className="flex items-center justify-between px-5 py-4 border-b border-gray-100 dark:border-gray-800">
                                                    <div>
                                                        <h3 className="text-base font-semibold text-gray-900 dark:text-gray-100">{p.label}</h3>
                                                        <p className="text-xs text-gray-500">
                                                            {tUsage('popupSub', { currency: convertTo || p.currency })}
                                                            {asOfLabel ? ` ${tUsage('asOf', { date: asOfLabel })}` : ''}
                                                        </p>
                                                    </div>
                                                    <button type="button" onClick={() => setOpenPrice(null)}
                                                            className="text-gray-400 hover:text-gray-600">
                                                        <X className="w-5 h-5" />
                                                    </button>
                                                </div>
                                                <div className="px-5 py-4">
                                                    <table className="w-full text-sm">
                                                        <thead>
                                                            <tr className="text-xs text-gray-500 text-left">
                                                                <th className="pb-2 font-medium">{tUsage('popupModel')}</th>
                                                                <th className="pb-2 font-medium text-right">{tUsage('popupIn')}</th>
                                                                <th className="pb-2 font-medium text-right">{tUsage('popupOut')}</th>
                                                                <th className="pb-2 font-medium text-right">{tUsage('popupYourCost')}</th>
                                                            </tr>
                                                        </thead>
                                                        <tbody>
                                                            {priced.map((m, i) => (
                                                                <tr key={m.model} className="border-t border-gray-100 dark:border-gray-800">
                                                                    <td className="py-2 text-gray-800 dark:text-gray-200">
                                                                        {m.model}
                                                                        {i === 0 && (
                                                                            <span className="ml-2 text-[10px] uppercase tracking-wide text-gray-500">
                                                                                {tUsage('popupCheapest')}
                                                                            </span>
                                                                        )}
                                                                    </td>
                                                                    <td className="py-2 text-right tabular-nums text-gray-600 dark:text-gray-400">{sym}{m.input_per_1m.toFixed(2)}</td>
                                                                    <td className="py-2 text-right tabular-nums text-gray-600 dark:text-gray-400">{sym}{m.output_per_1m.toFixed(2)}</td>
                                                                    <td className="py-2 text-right tabular-nums text-gray-800 dark:text-gray-200">~{sym}{m.cost.toFixed(2)}</td>
                                                                </tr>
                                                            ))}
                                                        </tbody>
                                                    </table>
                                                    <p className="text-xs text-gray-400 mt-4">
                                                        {tUsage('popupBasis', {
                                                            input: usage.totals.input_tokens.toLocaleString(),
                                                            output: usage.totals.output_tokens.toLocaleString(),
                                                            total: usage.totals.tokens.toLocaleString(),
                                                            days: usage.days,
                                                        })}
                                                    </p>
                                                </div>
                                            </div>
                                        </div>
                                    );
                                })()}

                                {usage && currentUser?.role === 'admin' && (
                                    <Section title={tUsage('export')}>
                                        <p className="text-xs text-gray-500">{tUsage('exportDesc')}</p>
                                        <a href={`${apiBase || ''}/api/usage/export?days=30`}
                                           className="inline-flex items-center gap-2 mt-3 px-3 py-2 text-sm rounded-lg border border-gray-300 dark:border-gray-600 text-gray-800 dark:text-gray-200 hover:bg-gray-50 dark:hover:bg-gray-800">
                                            <Download className="w-4 h-4" /> {tUsage('exportButton')}
                                        </a>
                                    </Section>
                                )}

                                {/* One footer for the whole tab: every figure above is an
                                    estimate, and where it came from belongs said once, at
                                    the end, rather than repeated beside each number. */}
                                <p className="text-xs text-gray-400 text-center px-6 pb-2 leading-relaxed">
                                    {tUsage('footer')}
                                </p>
                            </div>
                        )}

                        {activeTab === 'voice' && (
                            <div className="space-y-6">
                                {currentUser?.role === 'admin' && (
                                    <Section title={tVoice('provider')}>
                                        <div className="space-y-4">
                                            {leanProfile && (
                                                <p className="text-xs text-gray-600">{tVoice('profileApiNote')}</p>
                                            )}
                                            <div data-setting-role="text_to_speech">
                                                {ttsProviderSelect}
                                            </div>
                                            {(localConfig.speech_tts_provider || 'local') === 'elevenlabs' && (
                                                <div className="grid grid-cols-2 gap-4 max-md:grid-cols-1">
                                                    {elevenVoices.length > 0 ? (
                                                        <Select
                                                            label={tVoice('elevenVoiceId')}
                                                            value={localConfig.speech_tts_api_voice || '21m00Tcm4TlvDq8ikWAM'}
                                                            onChange={(v: string) => handleChange('speech_tts_api_voice', v)}
                                                            options={elevenVoices.map(v => ({
                                                                value: v.voice_id,
                                                                label: v.category ? `${v.name} (${v.category})` : v.name,
                                                            }))}
                                                        />
                                                    ) : (
                                                        <Input
                                                            label={tVoice('elevenVoiceId')}
                                                            value={localConfig.speech_tts_api_voice || ''}
                                                            onChange={(v: string) => handleChange('speech_tts_api_voice', v)}
                                                            placeholder="21m00Tcm4TlvDq8ikWAM"
                                                            link="https://elevenlabs.io/app/voice-library"
                                                        />
                                                    )}
                                                    {ttsModelSelect}
                                                </div>
                                            )}
                                            {(localConfig.speech_tts_provider || 'local') === 'openai' && (() => {
                                                const openaiVoices = ttsOpenaiModel === 'gpt-4o-mini-tts'
                                                    ? [...TTS_CLASSIC_VOICES, 'ballad', 'verse', 'marin', 'cedar']
                                                    : TTS_CLASSIC_VOICES;
                                                return (
                                                    <div className="grid grid-cols-2 gap-4 max-md:grid-cols-1">
                                                        <Select
                                                            label={tVoice('openaiVoice')}
                                                            value={localConfig.speech_tts_api_voice || 'alloy'}
                                                            onChange={(v: string) => handleChange('speech_tts_api_voice', v)}
                                                            options={openaiVoices.map(v => ({ value: v, label: v }))}
                                                        />
                                                        {ttsModelSelect}
                                                    </div>
                                                );
                                            })()}

                                            <div data-setting-role="speech_to_text">
                                                {sttProviderSelect}
                                            </div>
                                            {sttModelSelect}

                                            {keyStateKnown && localConfig.speech_stt_provider === 'veyllo' && !providerHasKey('veyllo') && (
                                                <p className="text-xs text-amber-600">{tVoice('veylloKeyHint')}</p>
                                            )}
                                            {keyStateKnown && (localConfig.speech_tts_provider === 'elevenlabs' || localConfig.speech_stt_provider === 'elevenlabs')
                                                && !providerHasKey('elevenlabs') && (
                                                <p className="text-xs text-amber-600">{tVoice('elevenKeyHint')}</p>
                                            )}
                                            {keyStateKnown && (localConfig.speech_tts_provider === 'openai' || localConfig.speech_stt_provider === 'openai')
                                                && !providerHasKey('openai') && (
                                                <p className="text-xs text-amber-600">{tVoice('openaiKeyHint')}</p>
                                            )}

                                            {/* Voice-agent LLM lane (live call first layer): same as
                                                main / dedicated local GGUF (one-server model swap) /
                                                own API provider. Backend: voice_agent.py + voice_model.py. */}
                                            <div className="pt-3 border-t border-black/5 dark:border-white/10 space-y-4" data-setting-role="voice_call">
                                                {voiceProviderSelect}
                                                {(localConfig.voice_agent_provider || '') === 'local' && (
                                                    <>
                                                        {voiceModelField}
                                                        <p className="text-xs text-gray-400">{tVoice('agentLlmLocalHint')}</p>
                                                    </>
                                                )}
                                                {voiceModelField && (localConfig.voice_agent_provider || '') !== 'local' && (
                                                    <>
                                                        {voiceModelField}
                                                        {keyStateKnown && !providerHasKey(localConfig.voice_agent_provider) && (
                                                            <p className="text-xs text-amber-600">{tVoice('agentLlmKeyHint')}</p>
                                                        )}
                                                    </>
                                                )}
                                                <p className="text-xs text-gray-500">{tVoice('agentLlmDesc')}</p>
                                            </div>
                                            <p className="text-xs text-gray-500">{tVoice('providerDesc')}</p>
                                        </div>
                                    </Section>
                                )}

                                <Section title={tVoice('stt')}>
                                    {currentUser?.role === 'admin' && leanProfile && !localConfig.speech_stt_provider ? (
                                        // No local speech recognition on this installation: the container's
                                        // URL stays hidden until a provider is chosen above, as for
                                        // text-to-speech. The switch is shown only while voice input is on
                                        // (saved or here), so it can be turned off; turning it on would do
                                        // nothing, and switching the profile does not clear it.
                                        <>
                                            <p className="text-xs text-gray-600">{tVoice('sttNeedsProvider')}</p>
                                            {(config?.stt_enabled || localConfig.stt_enabled) && (
                                                <div className="mt-4">
                                                    <Switch
                                                        label={tVoice('enableVoiceInput')}
                                                        checked={localConfig.stt_enabled || false}
                                                        onChange={(v: boolean) => handleChange('stt_enabled', v)}
                                                    />
                                                </div>
                                            )}
                                        </>
                                    ) : currentUser?.role === 'admin' ? (
                                        <>
                                            <Switch
                                                label={tVoice('enableVoiceInput')}
                                                checked={localConfig.stt_enabled || false}
                                                onChange={(v: boolean) => handleChange('stt_enabled', v)}
                                            />
                                            {localConfig.stt_enabled && (
                                                <div className="mt-4 space-y-4">
                                                    {!localConfig.speech_stt_provider
                                                        && (localConfig.speech_stt_engine ?? 'docker') === 'docker' && (
                                                        <Input
                                                            label={tVoice('dockerSttUrl')}
                                                            placeholder="http://localhost:5003"
                                                            value={localConfig.speech_stt_docker_url || 'http://localhost:5003'}
                                                            onChange={(v: string) => handleChange('speech_stt_docker_url', v)}
                                                        />
                                                    )}
                                                    <p className="text-xs text-gray-500">
                                                        {tVoice('sttDesc')}
                                                    </p>
                                                </div>
                                            )}
                                        </>
                                    ) : (
                                        <p className="text-xs text-gray-500">{tVoice('managedByAdmin')}</p>
                                    )}
                                </Section>

                                <Section title={tVoice('voiceProfile')}>
                                    {speakerProfile ? (
                                        <div>
                                            <div className="flex items-center justify-between gap-3 flex-wrap border border-gray-200 dark:border-[#2c2c2c] rounded-xl px-4 py-3">
                                                <div className="flex items-center gap-3">
                                                    <div className="w-9 h-9 rounded-full flex items-center justify-center font-bold text-amber-800 dark:text-amber-400 bg-amber-500/10 border border-amber-600">
                                                        {(speakerProfile.display_name || '?')[0].toUpperCase()}
                                                    </div>
                                                    <div>
                                                        <div className="text-sm font-semibold">
                                                            {speakerProfile.display_name}
                                                            <span className="ml-2 text-[11px] font-semibold px-2 py-0.5 rounded-full bg-green-100 text-green-700 border border-green-300 dark:bg-emerald-500/10 dark:text-emerald-400 dark:border-emerald-500/40">
                                                                {tVoice('profileActive')}
                                                            </span>
                                                        </div>
                                                        <div className="text-xs text-gray-400">
                                                            {speakerProfile.created_at} &middot; {speakerProfile.net_speech_seconds}s &middot; {tVoice('profileRounds', { n: String(speakerProfile.rounds ?? 0) })}
                                                        </div>
                                                    </div>
                                                </div>
                                                <div className="flex gap-2">
                                                    <button className="px-3 py-1.5 text-xs rounded-lg bg-gray-100 hover:bg-gray-200 text-gray-700 dark:bg-[#2c2c2c] dark:hover:bg-[#363636] dark:text-gray-200"
                                                        onClick={() => setProfileConfirm('redo')}>{tVoice('profileRedo')}</button>
                                                    <button className="px-3 py-1.5 text-xs rounded-lg bg-gray-100 hover:bg-gray-200 text-gray-700 hover:text-red-600 dark:bg-[#2c2c2c] dark:hover:bg-[#363636] dark:text-gray-200"
                                                        onClick={() => setProfileConfirm('delete')}>{tVoice('profileDelete')}</button>
                                                </div>
                                            </div>
                                            {profileConfirm && (
                                                <div className={`mt-2 rounded-xl border px-4 py-3 flex items-center justify-between gap-3 flex-wrap ${profileConfirm === 'delete'
                                                    ? 'border-red-300 bg-red-50 dark:border-red-500/40 dark:bg-red-500/10'
                                                    : 'border-yellow-300 bg-yellow-50 dark:border-amber-500/40 dark:bg-amber-500/10'}`}>
                                                    <span className={`text-xs ${profileConfirm === 'delete'
                                                        ? 'text-red-700 dark:text-red-400'
                                                        : 'text-yellow-700 dark:text-amber-400'}`}>
                                                        {profileConfirm === 'delete' ? tVoice('profileDeleteConfirmText') : tVoice('profileRedoConfirmText')}
                                                    </span>
                                                    <div className="flex gap-2">
                                                        <button className={`px-3 py-1.5 text-xs font-medium rounded-lg text-white ${profileConfirm === 'delete'
                                                            ? 'bg-red-600 hover:bg-red-700'
                                                            : 'bg-gray-900 hover:bg-black dark:bg-[#e6e6e6] dark:hover:bg-[#f5f5f5] dark:text-[#181818]'}`}
                                                            onClick={() => {
                                                                if (profileConfirm === 'delete') onDeleteSpeakerProfile?.();
                                                                else onStartVoiceEnrollment?.();
                                                                setProfileConfirm(null);
                                                            }}>
                                                            {profileConfirm === 'delete' ? tVoice('profileDeleteConfirmYes') : tVoice('profileRedoConfirmYes')}
                                                        </button>
                                                        <button className="px-3 py-1.5 text-xs rounded-lg bg-gray-100 hover:bg-gray-200 text-gray-700 dark:bg-[#2c2c2c] dark:hover:bg-[#363636] dark:text-gray-200"
                                                            onClick={() => setProfileConfirm(null)}>{tCommon('cancel')}</button>
                                                    </div>
                                                </div>
                                            )}
                                        </div>
                                    ) : (
                                        <div>
                                            <p className="text-xs text-gray-500 max-w-xl mb-3">{tVoice('profileIntro')}</p>
                                            <button className="px-4 py-2 text-sm font-medium rounded-lg bg-gray-900 hover:bg-black text-white dark:bg-[#e6e6e6] dark:hover:bg-[#f5f5f5] dark:text-[#181818] transition-colors"
                                                onClick={onStartVoiceEnrollment}>{tVoice('profileSetup')}</button>
                                            <p className="text-xs text-gray-400 mt-2">{tVoice('profileSetupHint')}</p>
                                        </div>
                                    )}
                                    {currentUser?.role === 'admin' && (
                                        <div className="mt-4">
                                            <Switch
                                                label={tVoice('speakerIdEnable')}
                                                description={tVoice('speakerIdEnableDesc')}
                                                checked={localConfig.speaker_id_enabled || false}
                                                onChange={(v: boolean) => handleChange('speaker_id_enabled', v)}
                                            />
                                        </div>
                                    )}
                                    {speakerProfile && (localConfig.speaker_id_enabled || false) && (
                                        <SpeakerTest
                                            apiBase={apiBase || ''}
                                            threshold={Number(localConfig.speaker_id_threshold) || 0.6}
                                            band={Number(localConfig.speaker_id_band) || 0.05}
                                            isAdmin={currentUser?.role === 'admin'}
                                            onThresholdChange={(v: number) => handleChange('speaker_id_threshold', v)}
                                        />
                                    )}
                                    <p className="text-xs text-gray-400 mt-3">{tVoice('profileSecurity')}</p>
                                </Section>

                                <Section title={tVoice('tts')}>
                                    {currentUser?.role !== 'admin' ? (
                                        // Whether replies are read aloud is each person's own choice, everything
                                        // else here is one setting for all accounts. The switch is offered where
                                        // it does something, and while it is on, so it can always be turned off.
                                        // Where it does nothing, the first sentence says why.
                                        <div className="space-y-4">
                                            {(voiceOutputWorks || config?.tts_auto_speak || localConfig.tts_auto_speak) && (
                                                <Switch
                                                    label={tVoice('autoSpeak')}
                                                    description={tVoice('autoSpeakDesc')}
                                                    checked={localConfig.tts_auto_speak || false}
                                                    onChange={(v: boolean) => handleChange('tts_auto_speak', v)}
                                                />
                                            )}
                                            {!voiceOutputWorks && (
                                                <p className="text-xs text-gray-500">{tVoice('voiceOutputOff')}</p>
                                            )}
                                            <p className="text-xs text-gray-500">{tVoice('managedByAdmin')}</p>
                                        </div>
                                    ) : leanProfile && (localConfig.speech_tts_provider || 'local') === 'local' ? (
                                        // No local voice on this installation: the container settings stay
                                        // hidden until a provider is chosen above. The two switches are
                                        // shown only while they are on (saved or here), so they can be turned
                                        // off; turning them on would do nothing, and switching the profile
                                        // does not clear them.
                                        <>
                                            <p className="text-xs text-gray-600">{tVoice('ttsNeedsProvider')}</p>
                                            {(config?.speech_tts_enabled || localConfig.speech_tts_enabled
                                                || config?.tts_auto_speak || localConfig.tts_auto_speak) && (
                                                <div className="mt-4 space-y-4">
                                                    {(config?.speech_tts_enabled || localConfig.speech_tts_enabled) && (
                                                        <Switch
                                                            label={tVoice('enableTts')}
                                                            checked={localConfig.speech_tts_enabled || false}
                                                            onChange={(v: boolean) => handleChange('speech_tts_enabled', v)}
                                                        />
                                                    )}
                                                    {(config?.tts_auto_speak || localConfig.tts_auto_speak) && (
                                                        <Switch
                                                            label={tVoice('autoSpeak')}
                                                            description={tVoice('autoSpeakDesc')}
                                                            checked={localConfig.tts_auto_speak || false}
                                                            onChange={(v: boolean) => handleChange('tts_auto_speak', v)}
                                                        />
                                                    )}
                                                </div>
                                            )}
                                        </>
                                    ) : (localConfig.speech_tts_provider || 'local') === 'local' ? (
                                        <TTSSettings
                                            ttsEnabled={localConfig.speech_tts_enabled || false}
                                            ttsUrl={localConfig.speech_tts_docker_url || 'http://localhost:5002'}
                                            autoSpeak={localConfig.tts_auto_speak || false}
                                            onTtsEnabledChange={(v: boolean) => handleChange('speech_tts_enabled', v)}
                                            onTtsUrlChange={(v: string) => handleChange('speech_tts_docker_url', v)}
                                            onAutoSpeakChange={(v: boolean) => handleChange('tts_auto_speak', v)}
                                        />
                                    ) : (
                                        <div className="space-y-4">
                                            <Switch
                                                label={tVoice('enableTts')}
                                                checked={localConfig.speech_tts_enabled || false}
                                                onChange={(v: boolean) => handleChange('speech_tts_enabled', v)}
                                            />
                                            <Switch
                                                label={tVoice('autoSpeak')}
                                                description={tVoice('autoSpeakDesc')}
                                                checked={localConfig.tts_auto_speak || false}
                                                onChange={(v: boolean) => handleChange('tts_auto_speak', v)}
                                            />
                                        </div>
                                    )}
                                </Section>
                            </div>
                        )}

                        {activeTab === 'interface' && (
                            <div className="space-y-6">
                                <Section title={tInterface('language')}>
                                    <p className="text-xs text-gray-500 mb-3">{tInterface('preferredLanguage')} (UI)</p>
                                    <LanguagePicker value={uiLocale} onChange={setUiLocale} />
                                </Section>
                                <Section title={tInterface('appearance')}>
                                    {/* Dark mode sits ABOVE Custom Cursor by design (user requirement). */}
                                    <Switch
                                        label={tInterface('darkMode')}
                                        description={tInterface('darkModeDesc')}
                                        checked={uiTheme === 'dark'}
                                        onChange={(v: boolean) => setUiTheme(v ? 'dark' : 'light')}
                                    />
                                    <Switch
                                        label={tInterface('customCursor')}
                                        description={tInterface('customCursorDesc')}
                                        checked={customCursorOn}
                                        onChange={(v: boolean) => setCustomCursorOn(v)}
                                    />
                                </Section>
                                <Section title={tInterface('dateTime')}>
                                    <p className="text-xs text-gray-500 mb-4">{tInterface('dateTimeDesc')}</p>
                                    {personaFirstLoad ? (
                                        <Skeleton>
                                            <div className="grid grid-cols-1 gap-4">
                                                {[18, 22, 20].map(w => (
                                                    <div key={w} className="flex flex-col gap-1.5">
                                                        <div className="h-5 ml-1 flex items-center"><SkeletonBar className="h-3" style={{ width: `${w}%` }} /></div>
                                                        <SkeletonBar className="h-10 rounded-lg" />
                                                    </div>
                                                ))}
                                            </div>
                                            <SkeletonBar className="mt-3 h-9 w-20 rounded-lg" />
                                        </Skeleton>
                                    ) : (
                                        <>
                                            <div className="grid grid-cols-1 gap-4">
                                                <PickerSelect
                                                    label={tInterface('timezone')}
                                                    value={dateTimeTimezone}
                                                    onChange={(v: string) => { personaEditsRef.current += 1; setDateTimeTimezone(v); }}
                                                    options={DATE_TIME_TIMEZONES}
                                                    emptyText={tInterface('timezoneNoResults')}
                                                />
                                                <Select
                                                    label={tInterface('dateFormat')}
                                                    value={dateTimeDateFormat}
                                                    onChange={(v: string) => { personaEditsRef.current += 1; setDateTimeDateFormat(v); }}
                                                    options={DATE_TIME_DATE_FORMATS}
                                                />
                                                <Select
                                                    label={tInterface('timeFormat')}
                                                    value={dateTimeTimeFormat}
                                                    onChange={(v: string) => { personaEditsRef.current += 1; setDateTimeTimeFormat(v); }}
                                                    options={DATE_TIME_TIME_FORMATS}
                                                />
                                            </div>
                                            <button
                                                type="button"
                                                onClick={saveDateTimeSettings}
                                                disabled={dateTimeSaving}
                                                className="mt-3 px-4 py-2 bg-gray-800 dark:bg-[#e6e6e6] text-white dark:text-[#181818] rounded-lg hover:bg-gray-700 dark:hover:bg-[#f5f5f5] dark:shadow-none disabled:opacity-50 text-sm font-medium"
                                            >
                                                {dateTimeSaving ? tCommon('saving') : tCommon('save')}
                                            </button>
                                        </>
                                    )}
                                </Section>
                                {/* Every switch here is one setting for all accounts, so only an admin sees the section. */}
                                {currentUser?.role === 'admin' && (
                                    <Section title={tInterface('automation')}>
                                        <Switch
                                            label={tInterface('autoOpenLinks')}
                                            description={tInterface('autoOpenLinksDesc')}
                                            checked={localConfig.ux_auto_open_links ?? false}
                                            onChange={(v: boolean) => handleChange('ux_auto_open_links', v)}
                                        />
                                        {localConfig.ux_auto_open_links && (
                                            <div className="mt-2 pl-4 border-l-2 border-gray-100 animate-in slide-in-from-top-1 fade-in">
                                                <NumberInput
                                                    label={tInterface('maxLimit')}
                                                    value={localConfig.ux_auto_open_max_tabs ?? 8}
                                                    min={1}
                                                    max={20}
                                                    onChange={(n: number) => handleChange('ux_auto_open_max_tabs', n)}
                                                />
                                            </div>
                                        )}
                                        <div className="h-4" />
                                        <Switch
                                            label={tInterface('autoOpenOutputs')}
                                            description={tInterface('autoOpenOutputsDesc')}
                                            checked={localConfig.ux_auto_open_outputs ?? true}
                                            onChange={(v: boolean) => handleChange('ux_auto_open_outputs', v)}
                                        />
                                        <div className="h-4" />
                                        <Switch
                                            label={tInterface('separateTerminals')}
                                            description={tInterface('separateTerminalsDesc')}
                                            checked={localConfig.sub_agents_in_separate_terminals ?? true}
                                            onChange={(v: boolean) => handleChange('sub_agents_in_separate_terminals', v)}
                                        />
                                    </Section>
                                )}
                            </div>
                        )}

                        {activeTab === 'connections' && (
                            <ConnectionsPanel
                                config={localConfig}
                                onConfigChange={handleChange}
                                currentUser={currentUser}
                                refreshTrigger={cloudDashboardRefresh + gitHubDashboardRefresh + veylloAppRefresh}
                                onOpenDiscordWizard={() => setShowDiscordWizard(true)}
                                onOpenDiscordDashboard={() => setShowDiscordDashboard(true)}
                                onOpenTelegramWizard={() => setShowTelegramWizard(true)}
                                onOpenWhatsAppWizard={() => setShowWhatsAppWizard(true)}
                                onOpenWhatsAppDashboard={() => setShowWhatsAppDashboard(true)}
                                onOpenVeylloAppWizard={() => setShowVeylloAppWizard(true)}
                                onOpenTelegramDashboard={() => setShowTelegramDashboard(true)}
                                onOpenEmailDashboard={() => setShowMailClient(true)}
                                onOpenCloudDashboard={() => setShowCloudDashboard(true)}
                                onOpenCloudWizard={(provider?: string) => {
                                    setCloudWizardProvider(provider);
                                    setShowCloudWizard(true);
                                }}
                                onOpenContactsDashboard={() => setShowContactsDashboard(true)}
                                onOpenFrontOfficeDashboard={() => setShowFrontOfficeDashboard(true)}
                                onOpenCalendarWizard={(provider?: 'google_calendar' | 'outlook_calendar') => {
                                    setCalendarWizardProvider(provider);
                                    setShowCalendarWizard(true);
                                }}
                                onOpenCalendarDashboard={() => setShowCalendarDashboard(true)}
                                onOpenGitHubWizard={() => setShowGitHubWizard(true)}
                                onOpenGitHubDashboard={() => setShowGitHubDashboard(true)}
                            />
                        )}
                        {/* The person's own credentials for their agent's commands: per person,
                            like the connections above it, so not admin-only. */}
                        {activeTab === 'connections' && <SecretsSection />}
                        {activeTab === 'connections' && <SshSection />}
                        {activeTab === 'connections' && <FtpSection />}
                        {activeTab === 'connections' && <SandboxSection />}

                        {activeTab === 'local_network' && currentUser?.role === 'admin' && (
                            <div className="space-y-6">
                                <Section title={tLocalNet('networkSettings')}>
                                    {localConfig.server_mode ? (
                                        <div className="flex items-center gap-3 px-3 py-2.5 rounded-lg bg-blue-50 border border-blue-200 text-sm text-blue-800">
                                            <svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" className="shrink-0"><rect width="18" height="11" x="3" y="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>
                                            <span>{tLocalNet('serverModeLocked')}</span>
                                        </div>
                                    ) : (
                                    <Switch
                                        label={tLocalNet('enableHosting')}
                                        description={tLocalNet('enableHostingDesc')}
                                        checked={localConfig.local_network_enabled || false}
                                        onChange={(v: boolean) => {
                                            if (v) {
                                                setShowNetworkWarning(true);
                                            } else {
                                                handleChange('local_network_enabled', false);
                                                handleChange('local_network_tls_enabled', false);
                                            }
                                        }}
                                    />
                                    )}
                                    {/* With network on, access via integrated HTTPS proxy (same port). */}
                                    {/* Access URL for this device and LAN */}
                                    {(() => {
                                        const protocol = typeof window !== 'undefined' ? window.location.protocol : 'http:';
                                        const host = displayHost || '';
                                        const port = displayPort && displayPort !== '80' && displayPort !== '443' ? displayPort : '';
                                        const fallbackUrl = host ? `${protocol}//${host}${port ? `:${port}` : ''}` : '';
                                        const lanUrl = accessUrlData?.url ?? null;
                                        const thisDeviceUrl = fallbackUrl || lanUrl || '';
                                        const isLanUrl = !!lanUrl;
                                        const apiHost = accessUrlData?.host ?? host;
                                        const portsText = accessUrlData ? `${accessUrlData.port} (${tLocalNet('portAccess')}), ${accessUrlData.backend_port} (${tLocalNet('portBackend')})` : '';
                                        if (!thisDeviceUrl && !lanUrl && !apiHost) return null;
                                        const copyUrl = (url: string) => {
                                            if (!url) return;
                                            copyText(url);
                                            setNetworkLinkCopied(true);
                                            setTimeout(() => setNetworkLinkCopied(false), 2000);
                                        };
                                        return (
                                            <div className={cn(
                                                "mt-4 p-4 rounded-xl border flex flex-col gap-3",
                                                localConfig.local_network_enabled
                                                    ? "bg-green-50/50 border-green-200"
                                                    : "bg-gray-50 border-gray-200"
                                            )}>
                                                {!localConfig.local_network_enabled && (
                                                    <div className="text-xs text-gray-500">{tLocalNet('enableHostingHint')}</div>
                                                )}
                                                {localConfig.local_network_enabled && (
                                                    <>
                                                        <div className="flex items-center justify-between gap-3">
                                                            <div className="flex-1 min-w-0">
                                                                <div className="text-xs font-medium text-gray-500 uppercase tracking-wide mb-0.5">{tLocalNet('thisDeviceUrl')}</div>
                                                                {!accessUrlResolved ? (
                                                                    // The address and its ports line arrive with the LAN
                                                                    // address below, whose placeholder carries the one
                                                                    // status line for both.
                                                                    <Skeleton label="">
                                                                        <div className="h-5 flex items-center"><SkeletonBar className="h-3.5 w-32" /></div>
                                                                        <div className="mt-0.5 h-4 flex items-center max-md:h-8 max-md:flex-col max-md:items-start max-md:justify-center max-md:gap-1.5">
                                                                            <SkeletonBar className="h-2.5 w-64 max-w-full" />
                                                                            <SkeletonBar className="h-2.5 w-16 hidden max-md:block" />
                                                                        </div>
                                                                    </Skeleton>
                                                                ) : apiHost ? (
                                                                    <>
                                                                        <div className="font-mono text-sm text-gray-900 break-all">{apiHost}</div>
                                                                        {portsText && <div className="text-xs text-gray-600 mt-0.5">{tLocalNet('portsUsed')}{tCommon('labelSeparator')}{portsText}</div>}
                                                                    </>
                                                                ) : (
                                                                    <div className="font-mono text-sm text-gray-900 break-all">{thisDeviceUrl}</div>
                                                                )}
                                                            </div>
                                                            <button type="button" onClick={() => copyUrl(thisDeviceUrl)} disabled={!thisDeviceUrl} className="shrink-0 p-2 rounded-lg border border-gray-200 text-gray-700 hover:bg-gray-50" title={tCommon('copy')}>
                                                                <Copy size={16} />
                                                            </button>
                                                        </div>
                                                        <div className="flex items-center justify-between gap-3 border-t border-green-200/50 pt-3">
                                                            <div className="flex-1 min-w-0">
                                                                <div className="text-xs font-medium text-gray-500 uppercase tracking-wide mb-0.5">{tLocalNet('otherDevicesLanUrl')}</div>
                                                                {lanUrl ? (
                                                                    <>
                                                                        {/* The full URL incl. https:// + the effective proxy port — this is exactly what to
                                                                            type/open on the other device. The backend (8001) is NOT shown here: it binds
                                                                            127.0.0.1 and is unreachable from the LAN; only this proxy URL is. */}
                                                                        <div className="font-mono text-sm text-green-800 break-all">{lanUrl}</div>
                                                                        <div className="text-xs text-green-700 mt-0.5">{tLocalNet('lanUrlHint')}</div>
                                                                    </>
                                                                ) : !accessUrlResolved ? (
                                                                    <Skeleton label={tLocalNet('lanUrlLoading')}>
                                                                        <div className="h-5 flex items-center"><SkeletonBar className="h-3.5 w-56 max-w-full" /></div>
                                                                        <div className="mt-0.5 h-4 flex items-center max-md:h-8 max-md:flex-col max-md:items-start max-md:justify-center max-md:gap-1.5">
                                                                            <SkeletonBar className="h-2.5 w-72 max-w-full" />
                                                                            <SkeletonBar className="h-2.5 w-24 hidden max-md:block" />
                                                                        </div>
                                                                    </Skeleton>
                                                                ) : (
                                                                    <div className="text-sm text-amber-700">{tLocalNet('lanUrlLoading')}</div>
                                                                )}
                                                            </div>
                                                            {lanUrl && (
                                                                <button type="button" onClick={() => copyUrl(lanUrl)} className="shrink-0 p-2 rounded-lg border border-gray-200 text-gray-700 hover:bg-gray-50" title={tCommon('copy')}>
                                                                    <Copy size={16} />
                                                                </button>
                                                            )}
                                                        </div>
                                                    </>
                                                )}
                                                {!localConfig.local_network_enabled && thisDeviceUrl && (
                                                    <div className="flex items-center justify-between gap-3">
                                                        <div className="flex-1 min-w-0">
                                                            <div className="text-xs font-medium text-gray-500 uppercase tracking-wide mb-0.5">{tLocalNet('networkAccessLink')}</div>
                                                            <div className="font-mono text-sm text-gray-900 break-all">{thisDeviceUrl}</div>
                                                        </div>
                                                        <button type="button" onClick={() => copyUrl(thisDeviceUrl)} className="shrink-0 p-2 rounded-lg border border-gray-200 text-gray-700 hover:bg-gray-50" title={tCommon('copy')}>
                                                            <Copy size={16} />
                                                        </button>
                                                    </div>
                                                )}
                                            </div>
                                        );
                                    })()}
                                </Section>
                                
                                {!localConfig.local_network_enabled && (
                                    <p className="text-sm text-gray-600">{tAccountEnd('needsNetwork')}</p>
                                )}
                                <div className={cn("space-y-6 transition-all duration-300", !localConfig.local_network_enabled && "opacity-50 pointer-events-none grayscale-[0.5]")}>
                                    {/* Who may connect besides the home network: VPN connections and admitted
                                        networks. Self-loading like the SSH section; saves through its own route. */}
                                    <RemoteAccessSection sectionId={slugifySection(tLocalNet('remoteAccess.title'))} />
                                    {/* The certificate every device is served and VAF's authority; self-loading,
                                        changes through its own route (vaf/api/network_routes.py). */}
                                    <CertificateSection sectionId={slugifySection(tLocalNet('certificate.title'))} />
                                    <Section title={tLocalNet('userManagement')}>
                                        <div className="flex flex-col gap-4">
                                            {/* Toolbar */}
                                            <div className="flex items-center justify-between">
                                                <div className="relative max-w-xs w-full">
                                                    <Search size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-gray-400" />
                                                    <input 
                                                        type="text" 
                                                        placeholder={tLocalNet('searchUsers')}
                                                        value={userSearch}
                                                        onChange={(e) => setUserSearch(e.target.value)}
                                                        className="w-full pl-9 pr-4 py-2 bg-white border border-gray-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-gray-500 transition-all"
                                                    />
                                                </div>
                                                <button 
                                                    onClick={() => { setShowAddUserModal(true); setShowNewUserPassword(false); }}
                                                    className="px-4 py-2 bg-gray-900 dark:bg-[#e6e6e6] hover:bg-gray-800 dark:hover:bg-[#f5f5f5] text-white dark:text-[#181818] font-medium rounded-lg text-sm shadow-sm hover:shadow dark:shadow-none transition-all flex items-center gap-2"
                                                >
                                                    <Plus size={16} /> {tLocalNet('add')}
                                                </button>
                                            </div>

                                            {/* Table; on a phone it scrolls sideways, or the actions are cut off */}
                                            <div className="bg-white border border-gray-200 rounded-lg overflow-hidden max-md:overflow-x-auto shadow-sm">
                                                <table className="w-full text-sm text-left">
                                                    <thead className="bg-gray-50 text-gray-500 font-medium border-b border-gray-200">
                                                        <tr>
                                                            <th className="px-4 py-3 font-semibold text-center">{tLocalNet('username')}</th>
                                                            <th className="px-4 py-3 font-semibold text-center">{tLocalNet('role')}</th>
                                                            <th className="px-4 py-3 font-semibold text-center">{tLocalNet('lastActive')}</th>
                                                            <th className="px-4 py-3 font-semibold text-center">{tLocalNet('status')}</th>
                                                            <th className="px-4 py-3 font-semibold text-center">{tLocalNet('actions')}</th>
                                                        </tr>
                                                    </thead>
                                                    <tbody className="divide-y divide-gray-100">
                                                        {/* Only the first load: a refetch keeps the rows on screen. */}
                                                        {usersLoading && users.length === 0 ? (
                                                            <tr>
                                                                <td colSpan={5} className="p-0">
                                                                    <Skeleton label={tLocalNet('loadingUsers')}>
                                                                        <SkeletonRows count={2} widths={[[18, 10, 18, 12, 8]]} lead="w-8 h-8 rounded-full"
                                                                            rowClassName="h-14 px-4 justify-around" />
                                                                    </Skeleton>
                                                                </td>
                                                            </tr>
                                                        ) : users.filter(u => 
                                                            u.username.toLowerCase().includes(userSearch.toLowerCase()) || 
                                                            (u.role && u.role.toLowerCase().includes(userSearch.toLowerCase()))
                                                        ).map((user, i) => (
                                                            <tr key={i} className="hover:bg-gray-50 transition-colors group">
                                                                <td onClick={() => setSelectedUser(user)} className="px-4 py-3 font-medium text-gray-900 cursor-pointer">
                                                                    <div className="flex items-center justify-center gap-2">
                                                                        <div className="w-8 h-8 rounded-full bg-gray-100 flex items-center justify-center text-xs text-gray-600 font-bold border border-gray-200">
                                                                            {user.username[0].toUpperCase()}
                                                                        </div>
                                                                        {user.username}
                                                                    </div>
                                                                </td>
                                                                <td className="px-4 py-3 text-gray-600 text-center">{user.role}</td>
                                                                <td className="px-4 py-3 text-gray-500 text-center">{user.lastActive}</td>
                                                                <td className="px-4 py-3 text-center">
                                                                    <span className={cn(
                                                                        "px-2 py-1 rounded-full text-xs font-medium border inline-flex items-center gap-1.5",
                                                                        user.status === 'active' 
                                                                            ? "bg-green-50 text-green-700 border-green-200" 
                                                                            : "bg-gray-50 text-gray-600 border-gray-200"
                                                                    )}>
                                                                        <div className={cn("w-1.5 h-1.5 rounded-full", user.status === 'active' ? "bg-green-500" : "bg-gray-400")} />
                                                                        {/* "Online/Offline", not "Active/Inactive": this column is PRESENCE, and
                                                                            the old wording read like the account-enabled flag one dialog away. */}
                                                                        {user.status === 'active' ? tCommon('online') : tCommon('offline')}
                                                                    </span>
                                                                    {user.accountActive === false && (
                                                                        <span className="ml-1.5 px-2 py-1 rounded-full text-xs font-medium border bg-red-50 text-red-700 border-red-200">
                                                                            {tModals('editUser.accountDeactivated')}
                                                                        </span>
                                                                    )}
                                                                </td>
                                                                <td className="px-4 py-3 text-center">
                                                                    <div className="flex items-center justify-center gap-1 opacity-0 group-hover:opacity-100 focus-within:opacity-100 max-md:opacity-100 transition-opacity">
                                                                        <button 
                                                                            onClick={() => openUserEditor(user)}
                                                                            className="p-1.5 text-gray-500 hover:text-gray-800 hover:bg-gray-100 rounded-lg transition-colors"
                                                                            title={tModals('editUser.title')}
                                                                            aria-label={`${tModals('editUser.title')}${tCommon('labelSeparator')}${user.username}`}
                                                                        >
                                                                            <Edit size={16} />
                                                                        </button>
                                                                        <button 
                                                                            onClick={() => setDeletingUser(user)}
                                                                            disabled={String(user.id) === currentUser?.id}
                                                                            className="p-1.5 text-gray-500 hover:text-red-600 hover:bg-red-50 rounded-lg transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
                                                                            title={String(user.id) === currentUser?.id ? tAccountEnd('errOwn') : tModals('editUser.deleteUser')}
                                                                            aria-label={`${tModals('editUser.deleteUser')}${tCommon('labelSeparator')}${user.username}`}
                                                                        >
                                                                            <Trash2 size={16} />
                                                                        </button>
                                                                    </div>
                                                                </td>
                                                            </tr>
                                                        ))}
                                                    </tbody>
                                                </table>
                                                {!usersLoading && users.filter(u => 
                                                    u.username.toLowerCase().includes(userSearch.toLowerCase()) || 
                                                    (u.role && u.role.toLowerCase().includes(userSearch.toLowerCase()))
                                                ).length === 0 && (
                                                    <div className="p-8 text-center text-gray-500">
                                                        {users.length === 0
                                                            ? tLocalNet('noUsersYet')
                                                            : tLocalNet('noUsersFound', { query: userSearch })}
                                                    </div>
                                                )}
                                            </div>
                                        </div>
                                    </Section>
                                </div>

                                {/* Not greyed with the rest: what deleted accounts left is on this
                                    computer whether the network is on or not. */}
                                <KeptAccountsSection version={endedVersion} />

                                <div className={cn("space-y-6 transition-all duration-300", !localConfig.local_network_enabled && "opacity-50 pointer-events-none grayscale-[0.5]")}>
                                    <Section title={tLocalNet('connectionDetails')}>
                                        <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                                            <div className="flex flex-col gap-1.5 w-full">
                                                <label className="text-sm font-medium text-gray-700 ml-1">{tLocalNet('hostIp')}</label>
                                                <div className="px-4 h-10 flex items-center bg-gray-50 border border-gray-200 rounded-lg text-sm text-gray-700 font-mono select-all">
                                                    {/* The address arrives with the LAN address above, whose
                                                        placeholder carries the status line for both. */}
                                                    {!accessUrlResolved
                                                        ? <Skeleton label="" className="w-full"><SkeletonBar className="h-3.5 w-32" /></Skeleton>
                                                        : (accessUrlData?.host ?? (displayHost || 'localhost'))}
                                                </div>
                                            </div>
                                            <div className="flex flex-col gap-1.5 w-full">
                                                <label className="text-sm font-medium text-gray-700 ml-1">{tLocalNet('portsUsed')}</label>
                                                <div className="px-4 py-2.5 flex items-center bg-gray-50 border border-gray-200 rounded-lg text-sm text-gray-700 font-mono">
                                                    {!accessUrlResolved ? (
                                                        <Skeleton label="" className="w-full">
                                                            <div className="h-10 flex flex-col justify-center gap-2.5">
                                                                <SkeletonBar className="h-3.5 w-11/12" />
                                                                <SkeletonBar className="h-3.5 w-1/3" />
                                                            </div>
                                                        </Skeleton>
                                                    ) : accessUrlData
                                                        ? `${accessUrlData.port} (${tLocalNet('portAccess')}), ${accessUrlData.backend_port} (${tLocalNet('portBackend')})`
                                                        : '—'}
                                                </div>
                                            </div>
                                        </div>
                                        
                                        {/* Security status — a calm status-LED list (neutral box, the dots are the only
                                            accent). The first line reflects the REAL /api/network/status. */}
                                        <div className="mt-4 p-3.5 bg-gray-50 border border-gray-200 rounded-xl flex flex-col gap-3">
                                            <div className="flex items-center gap-2 text-gray-700 font-medium text-sm">
                                                <Shield size={15} className="text-gray-400" />
                                                {tLocalNet('securityStatus')}
                                            </div>
                                            <div className="flex flex-col gap-2">
                                                {/* LAN hosting — amber when active, red when it failed to bind, amber pulse while starting. */}
                                                <div className="flex items-center gap-2.5 text-xs text-gray-600">
                                                    <span className={cn(
                                                        "inline-block w-1.5 h-1.5 rounded-full shrink-0",
                                                        networkStatus?.error ? "bg-red-500"
                                                            : networkStatus?.proxy_bound ? "bg-green-500"
                                                                : "bg-amber-400 animate-pulse"
                                                    )} />
                                                    <span>
                                                        {networkStatus?.error
                                                            ? `${tLocalNet('statusError')}${tCommon('labelSeparator')}${networkStatus.error}`
                                                            : networkStatus?.proxy_bound
                                                                ? tLocalNet('statusRunning')
                                                                : tLocalNet('statusStarting')}
                                                    </span>
                                                </div>
                                                <div className="flex items-center gap-2.5 text-xs text-gray-600">
                                                    <span className="inline-block w-1.5 h-1.5 rounded-full bg-green-500 shrink-0" />
                                                    <span>{tLocalNet('authRequired')}</span>
                                                </div>
                                                <div className="flex items-center gap-2.5 text-xs text-gray-600">
                                                    <span className="inline-block w-1.5 h-1.5 rounded-full bg-green-500 shrink-0" />
                                                    <span>{tLocalNet('noPublicAccess')}</span>
                                                </div>
                                            </div>
                                        </div>
                                    </Section>

                                    <Section title={tLocalNet('networkTopology')}>
                                        <div className="space-y-3">
                                            <p className="text-xs text-gray-500 mb-2">{tLocalNet('networkTopologyDesc')}</p>
                                            
                                            <button 
                                                onClick={() => setShowNetworkModal(true)}
                                                className="w-full h-48 bg-gray-50 hover:bg-gray-100 border border-gray-200 hover:border-gray-300 rounded-xl transition-all flex flex-col items-center justify-center gap-4 group relative overflow-hidden"
                                            >
                                                {/* Visual hint of a map/grid */}
                                                <div className="absolute inset-0 opacity-[0.03] pointer-events-none" style={{ backgroundImage: 'radial-gradient(#000 1px, transparent 1px)', backgroundSize: '20px 20px' }} />
                                                
                                                <div className="w-16 h-16 rounded-full bg-white border border-gray-200 flex items-center justify-center shadow-sm group-hover:scale-110 transition-transform z-10">
                                                    <Network size={32} className="text-gray-600" />
                                                </div>
                                                <div className="text-center z-10">
                                                    <div className="font-bold text-gray-900 text-lg">{tLocalNet('viewNetworkMap')}</div>
                                                    <div className="text-sm text-gray-500 mt-1">{tLocalNet('activeDevices', { count: Math.max(0, networkNodes.length - 1) })}</div>
                                                </div>
                                                
                                                <div className="absolute bottom-4 right-4 flex items-center gap-1.5 text-[10px] font-bold uppercase tracking-wider text-blue-600 bg-blue-50 px-2 py-1 rounded-md border border-blue-100">
                                                    <div className="w-1.5 h-1.5 rounded-full bg-blue-500 animate-pulse" />
                                                    {tLocalNet('liveView')}
                                                </div>
                                            </button>
                                        </div>
                                    </Section>
                                </div>
                            </div>
                        )}

                        {activeTab === 'advanced' && currentUser?.role === 'admin' && (
                            <div className="space-y-6">
                                <Section title={tAdvanced('failover')} anchor="failover">
                                    <p className="text-sm text-gray-600 mb-4">{tAdvanced('failoverDesc')}</p>
                                    {(() => {
                                        const isOff = failoverLevel === 'off';
                                        // No local link where the installation runs no local model (inference_profile
                                        // = api): the backend chain leaves it out too (APIBackendManager).
                                        const showLocal = failoverLevel !== 'off' && !leanProfile;
                                        const LEVEL_DESCS = [tAdvanced('failoverLevelOffDesc'), tAdvanced('failoverLevelBasicDesc'), tAdvanced('failoverLevelBalancedDesc'), tAdvanced('failoverLevelMaximumDesc')];

                                        const primaryLabel = failoverPrimary === 'local'
                                            ? tAdvanced('failoverLocal')
                                            : (PROVIDERS.find(p => p.id === failoverPrimary)?.label || failoverPrimary);

                                        const localModelOpts = (availableModels ?? []).map((m: string) => ({ value: m, label: m }));

                                        const rawTriggers = Array.isArray(localConfig.failover_triggers) ? (localConfig.failover_triggers as string[]) : [];
                                        const effTriggers = rawTriggers.length ? rawTriggers : ['timeout', 'rate_limit', 'server_error'];
                                        const toggleTrigger = (key: string) => {
                                            const next = effTriggers.includes(key) ? effTriggers.filter(t => t !== key) : [...effTriggers, key];
                                            handleChange('failover_triggers', next);
                                        };
                                        const TRIGGERS = [
                                            { key: 'timeout', label: tAdvanced('failoverTriggerTimeout') },
                                            { key: 'rate_limit', label: tAdvanced('failoverTriggerRateLimit') },
                                            { key: 'server_error', label: tAdvanced('failoverTriggerServerError') },
                                        ];
                                        const timeoutVal = (localConfig.failover_timeout_s ?? 30) as number;
                                        // Stored in seconds, shown in minutes: this is a "how long until
                                        // we look again" number and people think about it in minutes.
                                        const recheckVal = (localConfig.failover_recheck_after_s ?? 300) as number;
                                        const recheckMin = Math.round(recheckVal / 60);

                                        return (
                                            <div>
                                                <div className="flex items-center gap-2 mb-1">
                                                    <span className="text-base font-semibold text-gray-900">{FAILOVER_LEVEL_LABELS[failoverIdx]}</span>
                                                    {failoverLevel === 'balanced' && (
                                                        <span className="text-[10px] font-medium text-gray-500 border border-gray-200 px-1.5 py-0.5 rounded">{tAdvanced('failoverRecommended')}</span>
                                                    )}
                                                </div>
                                                <p className="text-xs text-gray-500 mb-3 min-h-[2rem]">{LEVEL_DESCS[failoverIdx]}</p>

                                                {failoverLevelPicker}

                                                <div className="text-xs font-semibold text-gray-500 uppercase tracking-wide mt-5 mb-2">{tAdvanced('failoverChain')}</div>
                                                <div className="flex items-center flex-wrap gap-1.5">
                                                    <span className="bg-gray-100 text-gray-700 rounded-full px-2.5 py-1 text-xs font-medium">{tAdvanced('failoverPrimary')}{tCommon('labelSeparator')}{primaryLabel}</span>
                                                    {failoverShowBackup && failoverBp && (<>
                                                        <ChevronRight size={14} className="text-gray-300" />
                                                        <span className="bg-gray-100 text-gray-700 rounded-full px-2.5 py-1 text-xs font-medium">{failoverBpMeta?.label || failoverBp}</span>
                                                    </>)}
                                                    {showLocal && (<>
                                                        <ChevronRight size={14} className="text-gray-300" />
                                                        <span className="bg-gray-100 text-gray-700 rounded-full px-2.5 py-1 text-xs font-medium">{tAdvanced('failoverLocal')}</span>
                                                    </>)}
                                                </div>
                                                {leanProfile && !isOff && (
                                                    <p className="text-xs text-gray-500 mt-2">{tAdvanced('failoverLeanNote')}</p>
                                                )}

                                                {failoverShowBackup && (
                                                    <div className="mt-3 grid grid-cols-2 gap-3 max-md:grid-cols-1">
                                                        {failoverBackupSelect}
                                                        {failoverBackupModelSelect}
                                                    </div>
                                                )}
                                                {showLocal && vllmEngine && (
                                                    <div className="mt-3">{vllmModelLine(tAdvanced('failoverLocalModel'))}</div>
                                                )}
                                                {showLocal && !vllmEngine && (
                                                    <div className="mt-3">
                                                        <Select
                                                            label={tAdvanced('failoverLocalModel')}
                                                            value={(localConfig.failover_local_model as string) || ''}
                                                            onChange={(v: string) => handleChange('failover_local_model', v)}
                                                            options={[{ value: '', label: tAdvanced('failoverAuto') }, ...localModelOpts]}
                                                        />
                                                    </div>
                                                )}

                                                {!isOff && (<>
                                                    <div className="h-px bg-gray-100 my-4" />
                                                    <div className="flex items-start justify-between gap-4">
                                                        <div>
                                                            <span className="text-sm font-medium text-gray-700">{tAdvanced('failoverTimeout')}</span>
                                                            <p className="text-xs text-gray-400 mt-0.5 max-w-xs">{tAdvanced('failoverTimeoutDesc')}</p>
                                                        </div>
                                                        <div className="flex items-center gap-3 shrink-0 w-48">
                                                            <input
                                                                type="range" min={0} max={120} step={5}
                                                                value={timeoutVal}
                                                                onChange={(e) => handleChange('failover_timeout_s', parseInt(e.target.value, 10))}
                                                                className="w-full accent-gray-900 dark:accent-[#d9d9d9]"
                                                            />
                                                            <span className="text-xs font-semibold text-gray-800 w-10 text-right">{timeoutVal}s</span>
                                                        </div>
                                                    </div>

                                                    <div className="h-px bg-gray-100 my-4" />
                                                    <div className="flex items-start justify-between gap-4">
                                                        <div>
                                                            <span className="text-sm font-medium text-gray-700">{tAdvanced('failoverRecheck')}</span>
                                                            <p className="text-xs text-gray-400 mt-0.5 max-w-xs">{tAdvanced('failoverRecheckDesc')}</p>
                                                        </div>
                                                        <div className="flex items-center gap-3 shrink-0 w-48">
                                                            <input
                                                                type="range" min={0} max={30} step={1}
                                                                value={recheckMin}
                                                                onChange={(e) => handleChange('failover_recheck_after_s', parseInt(e.target.value, 10) * 60)}
                                                                className="w-full accent-gray-900 dark:accent-[#d9d9d9]"
                                                            />
                                                            <span className="text-xs font-semibold text-gray-800 w-14 text-right">
                                                                {recheckMin === 0 ? tAdvanced('failoverRecheckOff') : `${recheckMin} min`}
                                                            </span>
                                                        </div>
                                                    </div>

                                                    <div className="h-px bg-gray-100 my-4" />
                                                    <div className="text-xs font-semibold text-gray-500 uppercase tracking-wide mb-2">{tAdvanced('failoverTriggers')}</div>
                                                    <div className="flex flex-wrap gap-2">
                                                        {TRIGGERS.map(tg => (
                                                            <button
                                                                key={tg.key} type="button" onClick={() => toggleTrigger(tg.key)}
                                                                className={cn('text-xs rounded-lg px-3 py-1.5 border transition-colors',
                                                                    effTriggers.includes(tg.key) ? 'bg-gray-800 dark:bg-[#3a3a3a] text-white dark:text-white border-gray-800' : 'bg-white text-gray-600 border-gray-200 hover:bg-gray-50')}
                                                            >{tg.label}</button>
                                                        ))}
                                                    </div>

                                                    <div className="h-4" />
                                                    <Switch
                                                        label={tAdvanced('failoverReturnToPrimary')}
                                                        description={tAdvanced('failoverReturnToPrimaryDesc')}
                                                        checked={localConfig.failover_return_to_primary ?? true}
                                                        onChange={(v: boolean) => handleChange('failover_return_to_primary', v)}
                                                    />
                                                </>)}
                                            </div>
                                        );
                                    })()}
                                </Section>

                                <Section title={tAdvanced('attachments')}>
                                    <Switch
                                        label={tAdvanced('hierarchicalIndexing')}
                                        description={tAdvanced('hierarchicalIndexingDesc')}
                                        checked={localConfig.attachment_rag_hierarchical_enabled ?? true}
                                        onChange={(v: boolean) => handleChange('attachment_rag_hierarchical_enabled', v)}
                                    />
                                </Section>

                                <Section title={tAdvanced('system')}>
                                    <Switch
                                        label={tAdvanced('webUiDashboard')}
                                        description={tAdvanced('webUiDashboardDesc')}
                                        checked={localConfig.web_ui_enabled ?? true}
                                        onChange={(v: boolean) => handleChange('web_ui_enabled', v)}
                                    />
                                    {!localConfig.server_mode && (<>
                                    <div className="h-4" />
                                    <Switch
                                        label={tAdvanced('startTrayOnLogin')}
                                        description={tAdvanced('startTrayOnLoginDesc')}
                                        checked={localConfig.tray_autostart ?? false}
                                        onChange={(v: boolean) => handleChange('tray_autostart', v)}
                                    />
                                    </>)}
                                    <div className="h-4" />
                                    <Switch
                                        label={tAdvanced('serverPersistence')}
                                        description={tAdvanced('serverPersistenceDesc')}
                                        checked={localConfig.server_persistence_enabled ?? false}
                                        onChange={(v: boolean) => handleChange('server_persistence_enabled', v)}
                                    />
                                    <div className="h-4" />
                                    <Switch
                                        label={tAdvanced('channelTools')}
                                        description={tAdvanced('channelToolsDesc')}
                                        checked={localConfig.channel_tools_unrestricted ?? true}
                                        onChange={(v: boolean) => handleChange('channel_tools_unrestricted', v)}
                                    />
                                    {/* Memory system toggle stays intentionally hidden from the UI:
                                        memory_enabled defaults to ON (config.py) and only changes when a
                                        user opts out manually in ~/.vaf/config.json.
                                    <div className="h-4" />
                                    <Switch
                                        label={tAdvanced('memorySystem')}
                                        description={tAdvanced('memorySystemDesc')}
                                        checked={localConfig.memory_enabled ?? true}
                                        onChange={(v: boolean) => handleChange('memory_enabled', v)}
                                    />
                                    */}
                                    {/* Debug logs have no UI switch: debug_logs_enabled defaults to ON
                                        (config.py) and only changes when a user opts out manually in
                                        ~/.vaf/config.json. The Logs page's empty states name that config
                                        key, so a config with a legacy false is not a dead end (the
                                        earlier incident that once forced the switch back into the UI). */}
                                    <div className="h-4" />
                                    <NumberInput
                                        label={tAdvanced('toolTurnCap')}
                                        value={localConfig.max_tool_turns_per_step ?? 75}
                                        min={5}
                                        onChange={(n: number) => handleChange('max_tool_turns_per_step', n)}
                                        disabled={localConfig.tool_loop_unlimited ?? false}
                                    />
                                    <p className="text-xs text-gray-500 mt-1">{tAdvanced('toolTurnCapDesc')}</p>
                                    <div className="h-4" />
                                    <Switch
                                        label={tAdvanced('toolLoopUnlimited')}
                                        description={tAdvanced('toolLoopUnlimitedDesc')}
                                        checked={localConfig.tool_loop_unlimited ?? false}
                                        onChange={(v: boolean) => handleChange('tool_loop_unlimited', v)}
                                    />
                                    {currentUser?.role === 'admin' && (() => {
                                        const self = users.find((u: any) => u.id === currentUser?.id);
                                        if (!self) return null;
                                        return (<>
                                            <div className="h-4" />
                                            <Switch
                                                label={tAdvanced('confirmationBypassSelf')}
                                                description={tAdvanced('confirmationBypassSelfDesc')}
                                                checked={self.confirmation_bypass ?? false}
                                                onChange={async (v: boolean) => {
                                                    try {
                                                        const res = await fetch(`/api/users/${self.id}`, {
                                                            method: 'PUT',
                                                            headers: { 'Content-Type': 'application/json' },
                                                            body: JSON.stringify({ confirmation_bypass: v }),
                                                        });
                                                        if (!res.ok) {
                                                            const err = await res.json().catch(() => ({}));
                                                            const detail = typeof err?.detail === 'string' ? err.detail : '';
                                                            alert(`${tAdvanced('confirmationBypassSaveFailed')} ${detail}`.trim());
                                                        }
                                                    } catch (error) {
                                                        console.error('Error saving hands-off mode:', error);
                                                        alert(tAdvanced('confirmationBypassSaveFailed'));
                                                    }
                                                    loadUsers();
                                                }}
                                            />
                                        </>);
                                    })()}
                                    <div className="h-4" />
                                    <button
                                        onClick={() => setShowToolsModal(true)}
                                        className="w-full flex items-center justify-between p-3 bg-gray-50 hover:bg-gray-100 rounded-lg border border-gray-100 transition-colors"
                                    >
                                        <div className="flex flex-col items-start">
                                            <span className="text-sm font-medium text-gray-700">{tAdvanced('tools')}</span>
                                            <span className="text-xs text-gray-500">{tAdvanced('toolsLoaded', { count: tools.length })}</span>
                                        </div>
                                        <ChevronRight size={16} className="text-gray-400" />
                                    </button>
                                    <div className="h-4" />
                                    <button
                                        onClick={() => { onRefreshMcpServers?.(); setShowMcpModal(true); }}
                                        className="w-full flex items-center justify-between p-3 bg-gray-50 hover:bg-gray-100 rounded-lg border border-gray-100 transition-colors"
                                    >
                                        <div className="flex flex-col items-start">
                                            <span className="text-sm font-medium text-gray-700">{tAdvanced('mcp')}</span>
                                            <span className="text-xs text-gray-500">{tAdvanced('mcpConnected', { count: mcpConnectedCount, total: mcpServers.length })}</span>
                                        </div>
                                        <ChevronRight size={16} className="text-gray-400" />
                                    </button>
                                    <div className="h-4" />
                                    <button
                                        onClick={() => setShowWorkflowsModal(true)}
                                        className="w-full flex items-center justify-between p-3 bg-gray-50 hover:bg-gray-100 rounded-lg border border-gray-100 transition-colors"
                                    >
                                        <div className="flex flex-col items-start">
                                            <span className="text-sm font-medium text-gray-700">{tAdvanced('workflows')}</span>
                                            <span className="text-xs text-gray-500">{tAdvanced('workflowsAvailable', { count: workflows.length })}</span>
                                        </div>
                                        <ChevronRight size={16} className="text-gray-400" />
                                    </button>
                                    <div className="h-4" />
                                    <button
                                        onClick={() => setShowSkillsModal(true)}
                                        className="w-full flex items-center justify-between p-3 bg-gray-50 hover:bg-gray-100 rounded-lg border border-gray-100 transition-colors"
                                    >
                                        <div className="flex flex-col items-start">
                                            <span className="text-sm font-medium text-gray-700">{tAdvanced('skills')}</span>
                                            <span className="text-xs text-gray-500">{tAdvanced('skillsAvailable', { count: skills.length })}</span>
                                        </div>
                                        <ChevronRight size={16} className="text-gray-400" />
                                    </button>
                                    <div className="h-4" />
                                    <button
                                        onClick={() => {
                                            onRequestTrustedSources?.();
                                            setShowTrustedSourcesModal(true);
                                        }}
                                        className="w-full flex items-center justify-between p-3 bg-gray-50 hover:bg-gray-100 rounded-lg border border-gray-100 transition-colors"
                                    >
                                        <div className="flex flex-col items-start">
                                            <span className="text-sm font-medium text-gray-700">{tAdvanced('trustedSources')}</span>
                                            <span className="text-xs text-gray-500">{tAdvanced('trustedSourcesCategories', { count: trustedSources.categories?.length ?? 0 })}</span>
                                        </div>
                                        <ChevronRight size={16} className="text-gray-400" />
                                    </button>
                                    <div className="h-4" />
                                    <button
                                        id={slugifySection(tAdvanced('updateRepair'))}
                                        onClick={() => setShowUpdateRepairModal(true)}
                                        className="w-full flex items-center justify-between p-3 bg-gray-50 hover:bg-gray-100 rounded-lg border border-gray-100 transition-colors"
                                    >
                                        <div className="flex flex-col items-start">
                                            <span className="text-sm font-medium text-gray-700">{tAdvanced('updateRepair')}</span>
                                            <span className="text-xs text-gray-500">{tAdvanced('updateRepairDesc')}</span>
                                        </div>
                                        <ChevronRight size={16} className="text-gray-400" />
                                    </button>
                                </Section>
                                <Section title={tAdvanced('backups')}>
                                    <BackupSection config={localConfig} onChange={handleChange} />
                                </Section>
                                <Section title={tAdvanced('browserPool')}>
                                    <p className="text-xs text-gray-500 mb-4">{tAdvanced('browserPoolIntro')}</p>
                                    <Switch
                                        label={tAdvanced('browserPoolAuto')}
                                        description={tAdvanced('browserPoolAutoDesc')}
                                        checked={browserPoolIsAuto(localConfig.browser_pool_max ?? 'auto')}
                                        onChange={(v: boolean) => handleChange('browser_pool_max', v ? 'auto' : 2)}
                                    />
                                    <div className="h-4" />
                                    {!browserPoolIsAuto(localConfig.browser_pool_max ?? 'auto') && (
                                        <>
                                            <NumberInput
                                                label={tAdvanced('browserPoolMax')}
                                                value={localConfig.browser_pool_max}
                                                min={0}
                                                max={16}
                                                onChange={(n: number) => handleChange('browser_pool_max', n)}
                                            />
                                            <p className="text-xs text-gray-500 mt-1">{tAdvanced('browserPoolMaxDesc')}</p>
                                            <div className="h-4" />
                                        </>
                                    )}
                                    <NumberInput
                                        label={tAdvanced('browserPoolMinFree')}
                                        value={localConfig.browser_pool_min_free_mb ?? 2500}
                                        min={0}
                                        onChange={(n: number) => handleChange('browser_pool_min_free_mb', n)}
                                    />
                                    <p className="text-xs text-gray-500 mt-1">{tAdvanced('browserPoolMinFreeDesc')}</p>
                                    <div className="h-4" />
                                    <NumberInput
                                        label={tAdvanced('browserPoolIdle')}
                                        value={localConfig.browser_pool_idle_seconds ?? 900}
                                        min={60}
                                        onChange={(n: number) => handleChange('browser_pool_idle_seconds', n)}
                                    />
                                    <p className="text-xs text-gray-500 mt-1">{tAdvanced('browserPoolIdleDesc')}</p>
                                    <div className="h-4" />
                                    <Switch
                                        label={tAdvanced('browserPoolStrict')}
                                        description={tAdvanced('browserPoolStrictDesc')}
                                        checked={localConfig.browser_pool_strict ?? false}
                                        onChange={(v: boolean) => handleChange('browser_pool_strict', v)}
                                    />
                                    <div className="h-4" />
                                    <NumberInput
                                        label={tAdvanced('browserImageMaxAge')}
                                        value={localConfig.browser_image_max_age_days ?? 14}
                                        min={0}
                                        onChange={(n: number) => handleChange('browser_image_max_age_days', n)}
                                    />
                                    <p className="text-xs text-gray-500 mt-1">{tAdvanced('browserImageMaxAgeDesc')}</p>
                                </Section>
                            </div>
                        )}

                        {activeTab === 'automations' && (
                            <div className="space-y-6">
                                {automations.length === 0 ? (
                                    <div className="flex flex-col items-center justify-center py-12 text-center space-y-4">
                                        <div className="p-4 bg-gray-50 rounded-full">
                                            <Zap size={32} className="text-gray-400" />
                                        </div>
                                        <div>
                                            <h3 className="text-lg font-medium text-gray-900">{tAutomations('noAutomationsTitle')}</h3>
                                            <p className="text-sm text-gray-500 max-w-xs mx-auto mt-1">
                                                {tAutomations('noAutomationsDesc')}
                                            </p>
                                        </div>
                                        <button
                                            onClick={() => setShowCreateAutomationModal(true)}
                                            className="px-4 py-2 bg-gray-900 dark:bg-[#e6e6e6] hover:bg-gray-800 dark:hover:bg-[#f5f5f5] text-white dark:text-[#181818] font-medium rounded-lg text-sm transition-colors"
                                        >
                                            {tAutomations('createNew')}
                                        </button>
                                    </div>
                                ) : (
                                    <Section title={tAutomations('scheduled')}>
                                        <div className="space-y-3">
                                            {automations.map((auto) => (
                                                <motion.div
                                                    key={auto.id}
                                                    layout
                                                    initial={{ opacity: 1, height: 'auto' }}
                                                    animate={
                                                        deletingAutomationId === auto.id
                                                            ? { opacity: 0, height: 0, marginTop: 0, marginBottom: 0, overflow: 'hidden' }
                                                            : { opacity: 1, height: 'auto' }
                                                    }
                                                    transition={{ duration: 0.3, ease: 'easeInOut' }}
                                                    onAnimationComplete={
                                                        deletingAutomationId === auto.id
                                                            ? () => onDeleteAutomationAnimationEnd?.(auto.id)
                                                            : undefined
                                                    }
                                                    className="p-4 bg-white border border-gray-200 rounded-lg hover:border-gray-300 transition-colors"
                                                >
                                                    <div className="flex items-start justify-between gap-3">
                                                        <div className="flex-1 min-w-0">
                                                            <div className="flex items-center gap-2 flex-wrap">
                                                                <div className="font-medium text-gray-900">{auto.name}</div>
                                                                <div className={cn(
                                                                    "px-2 py-0.5 rounded text-xs font-medium",
                                                                    auto.enabled ? "bg-green-100 text-green-700" : "bg-gray-100 text-gray-500"
                                                                )}>
                                                                    {auto.enabled ? tCommon('active') : tCommon('disabled')}
                                                                </div>
                                                            </div>
                                                            <div className="text-sm text-gray-600 mt-1 line-clamp-2">{auto.description}</div>
                                                            {auto.foreign_record && (
                                                                <p className="text-xs text-amber-700 dark:text-amber-400 mt-1 break-words">
                                                                    {tAutomations('foreignRecord', { command: `vaf automation enable ${auto.id}` })}
                                                                </p>
                                                            )}
                                                            <div className="flex items-center gap-4 mt-2 text-xs text-gray-500">
                                                                <div className="flex items-center gap-1">
                                                                    <span className="font-medium">{tAutomations('frequency')}:</span>
                                                                    <span>{auto.frequency}</span>
                                                                </div>
                                                                <div className="flex items-center gap-1">
                                                                    <span className="font-medium">{tAutomations('time')}:</span>
                                                                    {/* An event-driven task has no clock; its rule stands where the time would. */}
                                                                    <span>{auto.time || auto.schedule || ''}</span>
                                                                </div>
                                                            </div>
                                                        </div>
                                                        <div className="flex items-center gap-1 shrink-0">
                                                            <button
                                                                type="button"
                                                                disabled={deletingAutomationId === auto.id}
                                                                onClick={() => setEditingAutomation({ id: auto.id, name: auto.name, prompt: auto.prompt ?? auto.description, frequency: auto.frequency, time: auto.time, weekday: auto.weekday ?? undefined, day: auto.day ?? undefined })}
                                                                className="p-2 rounded-lg text-gray-500 hover:bg-gray-100 hover:text-gray-700 transition-colors disabled:opacity-50"
                                                                title={tAutomations('edit')}
                                                            >
                                                                <Edit className="w-4 h-4" />
                                                            </button>
                                                            <button
                                                                type="button"
                                                                disabled={deletingAutomationId === auto.id}
                                                                onClick={() => { if (window.confirm(tAutomations('confirmDelete'))) onDeleteAutomation?.(auto.id); }}
                                                                className="p-2 rounded-lg text-gray-500 hover:bg-red-50 hover:text-red-600 transition-colors disabled:opacity-50"
                                                                title={tAutomations('delete')}
                                                            >
                                                                <Trash2 className="w-4 h-4" />
                                                            </button>
                                                        </div>
                                                    </div>
                                                </motion.div>
                                            ))}
                                        </div>
                                        <div className="mt-4">
                                            <button
                                                onClick={() => setShowCreateAutomationModal(true)}
                                                className="w-full px-4 py-2 bg-gray-900 dark:bg-[#e6e6e6] hover:bg-gray-800 dark:hover:bg-[#f5f5f5] text-white dark:text-[#181818] font-medium rounded-lg text-sm transition-colors"
                                            >
                                                {tAutomations('createNew')}
                                            </button>
                                        </div>
                                    </Section>
                                )}
                            </div>
                        )}

                        {activeTab === 'account' && <><AccountSection /><SecondFactorSection username={currentUser?.username} /><SessionsSection /><StandingGrantsSection endpoint="/api/security/grants" own sectionId={slugifySection(tGrants('title'))} /></>}
                        {activeTab === 'about' && (
                            <div className="space-y-6 pb-8">
                                <div className="text-center py-6">
                                    <img src="/logo.png" alt="VAF" className="w-24 h-24 mx-auto mb-4 object-contain shrink-0" />
                                    <h2 className="text-2xl font-bold text-gray-900">VAF</h2>
                                    <p className="text-gray-500">Veyllo Agentic Framework</p>
                                    <p className="text-xs text-gray-400 mt-1">{appVersion ? `v${appVersion}` : '…'}</p>
                                </div>

                                <div className="bg-gray-50 rounded-2xl p-6 border border-gray-100">
                                    <h3 className="text-lg font-semibold text-gray-900 mb-2">{tAbout('title')}</h3>
                                    <p className="text-sm text-gray-600 leading-relaxed">
                                        {tAbout('description')}
                                    </p>
                                </div>

                                <Section title={tAbout('principles')}>
                                    <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mt-2">
                                        <div className="p-4 bg-white border border-gray-100 rounded-xl shadow-sm">
                                            <div className="flex items-center gap-2 mb-2 text-gray-900 font-semibold">
                                                <Shield size={18} className="text-blue-500" />
                                                <span>{tAbout('privacy')}</span>
                                            </div>
                                            <p className="text-xs text-gray-500 leading-relaxed">{tAbout('privacyDesc')}</p>
                                        </div>
                                        <div className="p-4 bg-white border border-gray-100 rounded-xl shadow-sm">
                                            <div className="flex items-center gap-2 mb-2 text-gray-900 font-semibold">
                                                <Globe size={18} className="text-green-500" />
                                                <span>{tAbout('local')}</span>
                                            </div>
                                            <p className="text-xs text-gray-500 leading-relaxed">{tAbout('localDesc')}</p>
                                        </div>
                                        <div className="p-4 bg-white border border-gray-100 rounded-xl shadow-sm">
                                            <div className="flex items-center gap-2 mb-2 text-gray-900 font-semibold">
                                                <Users size={18} className="text-purple-500" />
                                                <span>{tAbout('multiUser')}</span>
                                            </div>
                                            <p className="text-xs text-gray-500 leading-relaxed">{tAbout('multiUserDesc')}</p>
                                        </div>
                                        <div className="p-4 bg-white border border-gray-100 rounded-xl shadow-sm">
                                            <div className="flex items-center gap-2 mb-2 text-gray-900 font-semibold">
                                                <Brain size={18} className="text-pink-500" />
                                                <span>{tAbout('memory')}</span>
                                            </div>
                                            <p className="text-xs text-gray-500 leading-relaxed">{tAbout('memoryDesc')}</p>
                                        </div>
                                        <div className="p-4 bg-white border border-gray-100 rounded-xl shadow-sm">
                                            <div className="flex items-center gap-2 mb-2 text-gray-900 font-semibold">
                                                <Zap size={18} className="text-yellow-500" />
                                                <span>{tAbout('productivity')}</span>
                                            </div>
                                            <p className="text-xs text-gray-500 leading-relaxed">{tAbout('productivityDesc')}</p>
                                        </div>
                                        <div className="p-4 bg-white border border-gray-100 rounded-xl shadow-sm">
                                            <div className="flex items-center gap-2 mb-2 text-gray-900 font-semibold">
                                                <Link2 size={18} className="text-indigo-500" />
                                                <span>{tAbout('api')}</span>
                                            </div>
                                            <p className="text-xs text-gray-500 leading-relaxed">{tAbout('apiDesc')}</p>
                                        </div>
                                    </div>
                                </Section>



                                <Section title={tAbout('credits')}>
                                    <div className="space-y-4">
                                        {/* Main Credits */}
                                        <div className="space-y-3 text-sm text-gray-600 pb-2 border-b border-gray-100">
                                            <div className="flex justify-between">
                                                <span>{tAbout('coreEngine')}</span>
                                                <span className="font-medium">Python 3.11 + Llama.cpp</span>
                                            </div>
                                            <div className="flex justify-between">
                                                <span>{tAbout('frontend')}</span>
                                                <span className="font-medium">Next.js + Tailwind</span>
                                            </div>
                                            <div className="flex justify-between">
                                                <span>{tAbout('developedBy')}</span>
                                                <span className="font-medium">Veyllo GmbH</span>
                                            </div>
                                        </div>

                                        {/* VAF License */}
                                        <div className="space-y-2">
                                            <div className="flex justify-between items-center">
                                                <h4 className="text-sm font-semibold text-gray-900 flex items-center gap-1.5">
                                                    <Lock size={14} className="text-blue-500" />
                                                    {tAbout('vafLicense')}
                                                </h4>
                                                <button 
                                                    onClick={() => {
                                                        setLicenseModalTitle(tAbout('vafLicense'));
                                                        setLicenseModalContent(vafLicenseText);
                                                        setShowLicenseModal(true);
                                                    }}
                                                    className="text-[10px] text-blue-600 hover:underline font-medium"
                                                >
                                                    {tAbout('showFullLicense')}
                                                </button>
                                            </div>
                                            <div className="p-3 bg-blue-50/50 border border-blue-100 rounded-xl">
                                                <div className="text-xs font-bold text-blue-800 mb-1">{tAbout('vafLicenseType')}</div>
                                                <p className="text-[11px] text-blue-700 leading-relaxed">
                                                    {tAbout('vafLicenseDesc')}
                                                </p>
                                                <a
                                                    href="https://github.com/Veyllo-Labs/VAF"
                                                    target="_blank"
                                                    rel="noopener noreferrer"
                                                    className="inline-flex items-center gap-1 mt-2 text-[11px] font-medium text-blue-600 hover:underline"
                                                >
                                                    {tAbout('vafSourceCode')} ↗
                                                </a>
                                            </div>
                                        </div>

                                        {/* Third Party */}
                                        <div className="space-y-2">
                                            <h4 className="text-sm font-semibold text-gray-900 flex items-center gap-1.5">
                                                <Cpu size={14} className="text-gray-500" />
                                                {tAbout('thirdPartyLicenses')}
                                            </h4>
                                            <p className="text-xs text-gray-500 leading-relaxed italic">
                                                {tAbout('thirdPartyDesc')}
                                            </p>
                                            <div className="flex flex-wrap gap-1.5 mt-2">
                                                {thirdPartyLicenses.map(lib => (
                                                    <button 
                                                        key={lib.name}
                                                        onClick={() => {
                                                            window.open(lib.url, '_blank');
                                                        }}
                                                        className="px-2 py-0.5 bg-gray-100 text-gray-600 rounded text-[10px] font-medium border border-gray-200/50 hover:bg-gray-200 transition-colors"
                                                        title={`${lib.name} (${lib.license}) - Click to visit repository`}
                                                    >
                                                        {lib.name} <span className="opacity-50 ml-1">({lib.license})</span>
                                                    </button>
                                                ))}
                                            </div>
                                        </div>
                                    </div>
                                </Section>
                            </div>
                        )}

                    </div>

                    {/* Footer */}
                    <div className="h-20 border-t border-gray-100 flex items-center justify-end px-8 gap-4 bg-gray-50/50 shrink-0">
                        <button
                            onClick={onClose}
                            className="px-6 py-2.5 rounded-xl font-medium text-gray-600 hover:bg-gray-200 transition-colors"
                        >
                            {tCommon('cancel')}
                        </button>
                        <button
                            onClick={handleSave}
                            disabled={!changed}
                            className="px-8 py-2.5 rounded-xl font-medium bg-gray-900 dark:bg-[#e6e6e6] text-white dark:text-[#181818] hover:bg-black dark:hover:bg-[#f5f5f5] shadow-lg shadow-gray-200 dark:shadow-none dark:ring-1 dark:ring-gray-700 disabled:opacity-50 disabled:cursor-not-allowed transition-all flex items-center gap-2"
                        >
                            <Save size={18} />
                            {tCommon('saveChanges')}
                        </button>
                    </div>
                </div>

                {/* Model preview dialog: "Download this model?" with card + GGUF list — fixed overlay so entire window is dimmed */}
                {modelPreviewData && (
                    <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/50 backdrop-blur-sm p-4 max-md:p-0">
                        <div
                            className="bg-white rounded-2xl border border-gray-200 shadow-xl w-full max-w-2xl max-h-[85vh] flex flex-col overflow-hidden max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0"
                            onClick={(e) => e.stopPropagation()}
                        >
                            <div className="px-6 py-4 border-b border-gray-100 flex items-center justify-between shrink-0">
                                <h3 className="text-lg font-semibold text-gray-900">{tAi('downloadModelConfirmTitle')}</h3>
                                <button type="button" onClick={onCloseModelPreview} className="p-2 text-gray-400 hover:text-gray-600 rounded-lg hover:bg-gray-100 transition-colors">
                                    <X size={20} />
                                </button>
                            </div>
                            <div className="flex-1 overflow-y-auto p-6 space-y-4">
                                {modelPreviewData.error && !modelPreviewData.gguf_files?.length ? (
                                    <p className="text-sm text-red-600">{modelPreviewData.error}</p>
                                ) : (
                                    <>
                                        {modelPreviewData.card_content && (
                                            <div>
                                                <h4 className="text-sm font-medium text-gray-700 mb-2">{tAi('downloadModelCardLabel')}</h4>
                                                <div className="prose prose-sm max-w-none max-h-48 overflow-y-auto rounded-lg border border-gray-100 bg-gray-50/50 p-4 text-gray-800">
                                                    <Markdown>{modelPreviewData.card_content}</Markdown>
                                                </div>
                                            </div>
                                        )}
                                        <div>
                                            <h4 className="text-sm font-medium text-gray-700 mb-2">{tAi('downloadModelGGUFListLabel')}</h4>
                                            <div className="space-y-1.5 max-h-40 overflow-y-auto">
                                                {modelPreviewData.gguf_files.map((f) => {
                                                    const sizeStr = f.size_bytes >= 1e9 ? `${(f.size_bytes / 1e9).toFixed(2)} GB` : f.size_bytes >= 1e6 ? `${(f.size_bytes / 1e6).toFixed(1)} MB` : f.size_bytes >= 1e3 ? `${(f.size_bytes / 1e3).toFixed(1)} KB` : `${f.size_bytes} B`;
                                                    const isSelected = selectedPreviewFilename === f.filename;
                                                    return (
                                                        <label key={f.filename} className={cn("flex items-center gap-3 p-2 rounded-lg border cursor-pointer transition-colors", isSelected ? "border-gray-900 bg-gray-50" : "border-gray-200 hover:bg-gray-50/50")}>
                                                            <input type="radio" name="gguf_file" checked={isSelected} onChange={() => setSelectedPreviewFilename(f.filename)} className="rounded-full border-gray-300 text-gray-900 focus:ring-gray-500" />
                                                            <span className="text-sm font-mono truncate flex-1">{f.filename}</span>
                                                            <span className="text-xs text-gray-500 shrink-0">{sizeStr}</span>
                                                        </label>
                                                    );
                                                })}
                                            </div>
                                        </div>
                                    </>
                                )}
                            </div>
                            <div className="px-6 py-4 border-t border-gray-100 flex justify-end gap-3 shrink-0">
                                <button type="button" onClick={onCloseModelPreview} className="px-4 py-2 rounded-xl font-medium text-gray-600 hover:bg-gray-100 transition-colors">
                                    {tCommon('cancel')}
                                </button>
                                {modelPreviewData.gguf_files?.length > 0 && onConfirmModelDownload && (
                                    <button
                                        type="button"
                                        onClick={() => {
                                            const filename = selectedPreviewFilename ?? modelPreviewData.gguf_files?.[0]?.filename;
                                            onConfirmModelDownload(modelPreviewData.repo_id, filename);
                                            onCloseModelPreview?.();
                                        }}
                                        className="px-4 py-2 rounded-xl font-medium bg-gray-900 dark:bg-[#e6e6e6] text-white dark:text-[#181818] hover:bg-black dark:hover:bg-[#f5f5f5] dark:shadow-none transition-colors flex items-center gap-2"
                                    >
                                        <Download size={18} />
                                        {tAi('downloadModelButton')}
                                    </button>
                                )}
                            </div>
                        </div>
                    </div>
                )}

                {/* Logout confirm / Have a nice day overlay */}
                {(showLogoutConfirm || isLoggingOut) && (
                    <div className="absolute inset-0 z-10 flex items-center justify-center bg-white/95 backdrop-blur-sm rounded-2xl">
                        {showLogoutConfirm && (
                            <div className="bg-white rounded-2xl border border-gray-200 shadow-xl p-6 w-full max-w-sm">
                                <p className="text-sm font-medium text-gray-800 text-center mb-6">
                                    {tCommon('logoutConfirm')}
                                </p>
                                <div className="flex gap-3">
                                    <button
                                        type="button"
                                        onClick={() => setShowLogoutConfirm(false)}
                                        className="flex-1 py-2.5 rounded-xl font-medium bg-gray-100 hover:bg-gray-200 text-gray-700 transition-colors"
                                    >
                                        {tCommon('no')}
                                    </button>
                                    <button
                                        type="button"
                                        onClick={handleLogoutYes}
                                        className="flex-1 py-2.5 rounded-xl font-medium bg-gray-900 dark:bg-[#e6e6e6] hover:bg-gray-800 dark:hover:bg-[#f5f5f5] text-white dark:text-[#181818] transition-colors"
                                    >
                                        {tCommon('yes')}
                                    </button>
                                </div>
                            </div>
                        )}
                        {isLoggingOut && (
                            <div className="bg-white rounded-2xl border border-gray-200 shadow-xl p-8 w-full max-w-sm flex flex-col items-center gap-4">
                                <p className="text-lg font-medium text-gray-800">{tCommon('haveANiceDay')}</p>
                                <div className="w-full h-1.5 bg-gray-100 rounded-full overflow-hidden">
                                    <div
                                        className="h-full bg-gray-900 rounded-full transition-[width] duration-[1500ms] ease-out"
                                        style={{ width: `${logoutBarProgress}%` }}
                                    />
                                </div>
                            </div>
                        )}
                    </div>
                )}
            </div>

            {/* Tools Modal */}
            {showToolsModal && (
                <div className="fixed inset-0 z-[60] flex items-center justify-center p-4 max-md:p-0" onClick={() => setShowToolsModal(false)}>
                    <div className="absolute inset-0 bg-black/40 backdrop-blur-sm" />
                    <div
                        className="relative bg-white w-full max-w-[90vw] h-[85vh] rounded-2xl shadow-2xl border border-gray-200 flex flex-col animate-in fade-in zoom-in-95 duration-200 overflow-hidden max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0"
                        onClick={(e) => e.stopPropagation()}
                    >
                        {/* Header */}
                        <div className="relative h-20 border-b border-gray-100 flex items-center justify-between px-8 shrink-0 bg-white z-10">
                            <div>
                                <h2 className="text-2xl font-bold text-gray-800">{tModals('tools.title')}</h2>
                                <p className="text-sm text-gray-500">{tModals('tools.modulesInstalled', { count: tools.length })}</p>
                            </div>
                            {/* Absolutely positioned, not a third flex child: the bar is
                                justify-between with exactly two children, so a third one
                                in flow would re-space the title and the buttons whenever
                                no run is in flight. Hidden on mobile, where the close X
                                needs the width more (docs/web-ui/MOBILE_UI.md); the
                                counter row below carries the same information. */}
                            {activeRuns.length > 0 && (
                                <button
                                    type="button"
                                    onClick={() => setTrainingDashboard(activeRuns[0].tool)}
                                    title={tModals('tools.activeRunHint')}
                                    className="absolute left-1/2 -translate-x-1/2 flex items-center gap-2 px-3.5 py-1.5 rounded-full bg-amber-50 border border-amber-200 text-amber-800 text-sm font-medium hover:bg-amber-100 transition-colors max-md:hidden"
                                >
                                    <span className="w-2 h-2 rounded-full bg-amber-500 animate-pulse" />
                                    {tModals('tools.activeRun', { tool: activeRuns[0].tool })}
                                    {activeRuns.length > 1 && (
                                        <span className="opacity-70">+{activeRuns.length - 1}</span>
                                    )}
                                </button>
                            )}
                            <div className="flex items-center gap-2">
                                {onRefreshTools && (
                                    <button onClick={onRefreshTools} className="p-2 text-gray-500 hover:text-gray-700 rounded-full hover:bg-gray-100 transition-colors" title={tModals('tools.refresh')}>
                                        <RefreshCw size={20} />
                                    </button>
                                )}
                                <button onClick={() => setShowToolsModal(false)} className="p-2 text-gray-400 hover:text-gray-600 rounded-full hover:bg-gray-100 transition-colors">
                                    <X size={24} />
                                </button>
                            </div>
                        </div>
                        
                        {/* Search Bar + learned-state counters */}
                        <div className="p-6 border-b border-gray-100 bg-gray-50/50 flex items-center justify-between gap-6 max-md:flex-col max-md:items-stretch max-md:gap-4">
                            <div className="relative w-full max-w-md shrink">
                                <Search size={20} className="absolute left-4 top-1/2 -translate-y-1/2 text-gray-400" />
                                <input
                                    type="text"
                                    placeholder={tModals('tools.searchPlaceholder')}
                                    value={toolsSearch}
                                    onChange={(e) => setToolsSearch(e.target.value)}
                                    className="w-full pl-12 pr-4 h-12 bg-white border border-gray-200 rounded-xl text-base shadow-sm focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-gray-500 transition-all"
                                />
                            </div>
                            {/* Counted over the FULL tools array, not the filtered grid,
                                so the numbers agree with "{count} modules installed"
                                above instead of tracking the search box. */}
                            <div className="flex items-center gap-3 shrink-0 max-md:justify-between">
                                {([
                                    [tools.length, tModals('tools.counterTotal'), 'text-gray-800', 'border-gray-200'],
                                    [toolsLearnedCount, tModals('tools.counterLearned'), 'text-emerald-700', 'border-emerald-200'],
                                    [toolsUnlearnedCount, tModals('tools.counterUnlearned'), 'text-gray-500', 'border-gray-200'],
                                ] as const).map(([value, label, tone, edge]) => (
                                    <div key={label} className={`px-4 py-2 rounded-xl bg-white border ${edge} shadow-sm text-center min-w-[92px] max-md:flex-1`}>
                                        <div className={`text-lg font-semibold leading-none ${tone}`}>{value}</div>
                                        <div className="text-[11px] text-gray-500 mt-1 whitespace-nowrap">{label}</div>
                                    </div>
                                ))}
                            </div>
                        </div>

                        {/* ── Tools grid ────────────────────────────────────────────────
                            A bundle does NOT reflow the grid. It opens a shelf across the
                            full width, in its own row under the card that owns it, and the
                            only thing that moves in the whole window is that what sits
                            below makes room. Reordering a hundred unrelated cards to reveal
                            ten was the actual defect; no easing curve repairs it.
                            While a search is active the grid shows the matching TOOLS flat -
                            someone searching is looking for a tool, not for a bundle. */}
                        <div className="relative flex-1 overflow-y-auto p-6 bg-gray-50/30">
                            <div
                                ref={toolsGridRef}
                                className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 2xl:grid-cols-5 gap-x-6 gap-y-0 -mb-6 [&>*]:mb-6 [grid-auto-flow:row_dense]"
                            >

                                {/* ── "Create custom tool" card (admin only, always first) ── */}
                                {currentUser?.role === 'admin' && onCreateCustomTool && toolsSearch === '' && (
                                    <button
                                        onClick={() => {
                                            // Fetch non-admin users for the share picker when the editor opens
                                            if (onGetCustomToolUsers) onGetCustomToolUsers();
                                            setCustomToolEditor({ toolName: null });
                                        }}
                                        className="group aspect-square bg-white rounded-2xl border-2 border-dashed border-gray-300 hover:border-blue-400 hover:shadow-lg hover:-translate-y-1 transition-all flex flex-col items-center justify-center gap-3 text-gray-400 hover:text-blue-500"
                                        title="Create a new custom tool"
                                    >
                                        <div className="w-12 h-12 rounded-full border-2 border-dashed border-current flex items-center justify-center text-2xl font-light">
                                            +
                                        </div>
                                        <span className="text-sm font-medium">Create Tool</span>
                                    </button>
                                )}

                                {toolsSearch !== ''
                                    ? filteredTools.map(renderToolCard)
                                    : toolBundles.map(bundle => {
                                        const isOpen = openBundle === bundle.key;
                                        const accent = bundleColor(bundle.key);
                                        const rows = shelfRows(bundle.tools.length);
                                        const learned = bundle.tools.filter(t => t.learned_state === 'learned').length;
                                        const BundleIcon = bundleIcon(bundle.key);
                                        return (
                                            <React.Fragment key={bundle.key}>
                                                {/* The wrapper carries the stack leaves and the notch, because
                                                    the card itself clips its own overflow. */}
                                                <div className="relative">
                                                    {bundle.tools.length > 1 && (
                                                        <>
                                                            <div className="absolute inset-x-0 top-0 aspect-square rounded-2xl bg-white border-2 border-gray-200 opacity-85 translate-x-2 translate-y-2 rotate-[2deg]" />
                                                            <div className="absolute inset-x-0 top-0 aspect-square rounded-2xl bg-white border-2 border-gray-200 translate-x-1 translate-y-1 rotate-[0.9deg]" />
                                                        </>
                                                    )}
                                                    <div
                                                        data-bundle={bundle.key}
                                                        onClick={() => setOpenBundle(isOpen ? null : bundle.key)}
                                                        style={{ ['--acc' as string]: accent }}
                                                        className={`group relative z-[3] aspect-square bg-white rounded-2xl border-2 hover:shadow-xl hover:-translate-y-1 transition-all cursor-pointer overflow-hidden flex flex-col ${isOpen ? 'shadow-xl' : 'border-gray-200'}`}
                                                    >
                                                        {isOpen && (
                                                            <span className="pointer-events-none absolute inset-0 rounded-2xl border-2" style={{ borderColor: accent }} />
                                                        )}
                                                        <div className="absolute -right-4 -top-4 opacity-[0.03] group-hover:opacity-[0.08] transition-opacity rotate-12">
                                                            <BundleIcon size={160} />
                                                        </div>
                                                        <div className="p-5 flex-1 flex flex-col relative z-10 min-h-0">
                                                            <div className="flex items-start justify-between mb-2">
                                                                <div
                                                                    className="w-10 h-10 rounded-lg flex items-center justify-center shadow-sm text-white shrink-0"
                                                                    style={{ backgroundColor: accent }}
                                                                >
                                                                    <BundleIcon size={20} />
                                                                </div>
                                                                <span className="px-2 py-1 bg-gray-100 text-gray-600 text-[10px] font-bold uppercase tracking-wider rounded-md whitespace-nowrap">
                                                                    {bundle.tools.length === 1
                                                                        ? tModals('tools.bundleTool')
                                                                        : tModals('tools.bundleTools', { count: bundle.tools.length })}
                                                                </span>
                                                            </div>
                                                            <h3 className="text-lg font-bold text-gray-900 mb-1 line-clamp-1">
                                                                {bundleLabel(bundle.key, tModals)}
                                                            </h3>
                                                            <div className="flex-1 min-h-0 flex flex-col overflow-hidden">
                                                                <p className="text-xs text-gray-500">
                                                                    {tModals('tools.bundleLearned', { done: learned, total: bundle.tools.length })}
                                                                </p>
                                                                <div className="h-1.5 rounded-full bg-gray-100 overflow-hidden mt-2">
                                                                    <i
                                                                        className="block h-full rounded-full bg-emerald-700/75"
                                                                        style={{ width: `${Math.round(learned / bundle.tools.length * 100)}%` }}
                                                                    />
                                                                </div>
                                                                <p className="mt-2.5 font-mono text-xs leading-relaxed text-gray-400 line-clamp-4">
                                                                    {bundle.tools.slice(0, 3).map(t => t.name).join('\n')}
                                                                    {bundle.tools.length > 3 && (
                                                                        <>{'\n'}<span className="italic text-gray-500">
                                                                            {tModals('tools.bundleMore', { count: bundle.tools.length - 3 })}
                                                                        </span></>
                                                                    )}
                                                                </p>
                                                            </div>
                                                            <div className="mt-4 pt-3 border-t border-gray-100 flex items-center justify-end text-xs text-gray-400 group-hover:text-gray-700 font-medium">
                                                                {isOpen ? tModals('tools.bundleClose') : tModals('tools.bundleOpen')}
                                                                <ChevronRight size={12} className={`ml-1 transition-transform ${isOpen ? 'rotate-90' : ''}`} />
                                                            </div>
                                                        </div>
                                                        <div className="h-2 border-t transition-colors" style={isOpen
                                                            ? { backgroundColor: accent, borderColor: accent }
                                                            : { backgroundColor: 'rgb(243 244 246)', borderColor: 'rgb(229 231 235)' }} />
                                                    </div>
                                                    {/* Points at the shelf this card owns. */}
                                                    {isOpen && (
                                                        <span
                                                            className="pointer-events-none absolute left-1/2 -translate-x-1/2 -bottom-[13px] z-[4] w-0 h-0 border-x-[9px] border-x-transparent border-b-[10px]"
                                                            style={{ borderBottomColor: accent }}
                                                        />
                                                    )}
                                                </div>

                                                <AnimatePresence initial={false}>
                                                    {isOpen && (
                                                        <motion.div
                                                            key="shelf"
                                                            className="col-span-full overflow-hidden -mx-1"
                                                            initial={{ height: 0, marginBottom: 0 }}
                                                            animate={{ height: 'auto', marginBottom: 24 }}
                                                            exit={{ height: 0, marginBottom: 0, transition: { duration: closeMs(rows) / 1000, ease: EASE_ACCELERATE } }}
                                                            transition={{ duration: openMs(rows) / 1000, ease: EASE_EMPHASIZED }}
                                                        >
                                                            <div
                                                                className="rounded-2xl py-5"
                                                                style={{
                                                                    border: `4px solid ${accent}`,
                                                                    background: `color-mix(in srgb, ${accent} 7%, rgb(var(--sfc-white)))`,
                                                                }}
                                                            >
                                                                {/* The cards are not animated at all. The shelf clips its
                                                                    overflow, so a growing shelf uncovers them and a shrinking
                                                                    one takes them back, the way a drawer works. Fading them
                                                                    alongside read as two phases even at identical timings,
                                                                    because half opacity looks half gone while half height
                                                                    still looks like a box. One animated thing, so there is
                                                                    nothing left that could fall out of step. */}
                                                                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 2xl:grid-cols-5 gap-6">
                                                                    {bundle.tools.map(renderToolCard)}
                                                                </div>
                                                            </div>
                                                        </motion.div>
                                                    )}
                                                </AnimatePresence>
                                            </React.Fragment>
                                        );
                                    })}
                            </div>

                            {/* Empty State */}
                            {tools.length > 0 && filteredTools.length === 0 && toolsSearch !== '' && (
                                <div className="flex flex-col items-center justify-center py-20 text-center">
                                    <div className="w-16 h-16 bg-gray-100 rounded-full flex items-center justify-center mb-4 text-gray-400">
                                        <Search size={32} />
                                    </div>
                                    <h3 className="text-lg font-medium text-gray-900">{tModals('tools.noToolsFound')}</h3>
                                    <p className="text-sm text-gray-500 mt-1">{tModals('tools.noToolsFoundHint')}</p>
                                </div>
                            )}

                            {/* Empty state: no tools at all */}
                            {tools.length === 0 && toolsSearch === '' && (
                                <PanelEmptyState
                                    icon={<Cpu size={32} />}
                                    title={tModals('tools.empty')}
                                    hint={tModals('tools.emptyHint')}
                                    accentBg="bg-blue-50"
                                    accentText="text-blue-500"
                                />
                            )}
                        </div>
                    </div>
                </div>
            )}

            {/* Code Viewer Modal */}
            {/* ── Custom Tool Editor (z-[80], above code viewer) ─────────────── */}
            {customToolEditor !== null && (
                <CustomToolEditor
                    toolName={customToolEditor.toolName}
                    initialCode={customToolEditor.initialCode}
                    initialSharedWith={customToolEditor.initialSharedWith}
                    users={customToolUsers}
                    isSaving={isCustomToolSaving}
                    backendError={customToolBackendError}
                    onClose={() => setCustomToolEditor(null)}
                    onSave={({ name, code, sharedWith }) => {
                        if (customToolEditor.toolName === null) {
                            // Create mode
                            onCreateCustomTool?.(name, code, sharedWith);
                        } else {
                            // Edit mode
                            onUpdateCustomTool?.(customToolEditor.toolName, code, sharedWith);
                        }
                        // Close the editor only on success — the parent closes it
                        // by clearing customToolBackendError and isCustomToolSaving.
                        // For simplicity we close immediately; parent can reopen on error.
                        setCustomToolEditor(null);
                    }}
                    onDelete={(name) => {
                        onDeleteCustomTool?.(name);
                        setCustomToolEditor(null);
                    }}
                />
            )}

            {codeModal && (
                <div className="fixed inset-0 z-[70] flex items-center justify-center p-4 max-md:p-0" onClick={() => setCodeModal(null)}>
                    <div className="absolute inset-0 bg-black/50 backdrop-blur-md" />
                    <div
                        className="relative bg-[#1e1e1e] w-full max-w-[90vw] h-[90vh] rounded-2xl shadow-2xl flex flex-col animate-in fade-in zoom-in-95 duration-200 overflow-hidden max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0"
                        onClick={(e) => e.stopPropagation()}
                    >
                        {/* Header */}
                        <div className="h-14 border-b border-gray-700 flex items-center justify-between px-6 shrink-0 bg-[#252526]">
                            <div className="flex items-center gap-3">
                                <Cpu size={18} className="text-blue-400" />
                                <span className="font-mono text-sm font-medium text-gray-200">{codeModal.name}.py</span>
                            </div>
                            <div className="flex items-center gap-2">
                                {/* WW action: red "not configured" (no dashboard) / green "Tool trained"
                                    (opens dashboard, view metrics) / amber "Train tool now" (trains + opens). */}
                                {(() => {
                                    const _name = codeModal?.name ?? '';
                                    const _t = tools.find(t => t.name === _name);
                                    const _state = trainStateOverrides[_name] ?? _t?.learned_state ?? 'unlearned';
                                    const _notConfigured = _t?.requires_config === true && _t?.configured === false;
                                    if (_notConfigured) {
                                        return (
                                            <span
                                                title="Connection not configured - set it up first"
                                                className="px-3 py-1.5 text-xs font-semibold rounded-md bg-rose-500/90 text-white select-none cursor-not-allowed"
                                            >
                                                Tool not configured
                                            </span>
                                        );
                                    }
                                    if (_state === 'learned') {
                                        return (
                                            <button
                                                onClick={() => setTrainingDashboard(_name)}
                                                title="View training metrics"
                                                className="px-3 py-1.5 text-xs font-semibold rounded-md bg-emerald-500/90 text-white hover:bg-emerald-500 transition-colors"
                                            >
                                                Tool trained
                                            </button>
                                        );
                                    }
                                    return (
                                        <button
                                            onClick={() => setTrainConfirm(_name)}
                                            disabled={trainStatus === 'requesting'}
                                            className="px-3 py-1.5 text-xs font-semibold rounded-md bg-amber-500/90 dark:bg-[#e6e6e6] text-white dark:text-[#181818] hover:bg-amber-500 dark:hover:bg-[#f5f5f5] dark:shadow-none disabled:opacity-60 transition-colors"
                                        >
                                            {trainStatus === 'requesting' ? 'Requesting…' : (trainStatus || 'Train tool now')}
                                        </button>
                                    );
                                })()}
                                <button onClick={() => setCodeModal(null)} className="p-1.5 text-gray-400 hover:text-white rounded-md hover:bg-gray-700 transition-colors">
                                    <X size={18} />
                                </button>
                            </div>
                        </div>

                        {/* Code Content */}
                        <div className="flex-1 overflow-auto p-4 font-mono text-sm text-[#d4d4d4] leading-relaxed selection:bg-blue-500/30">
                            <pre>{codeModal.code}</pre>
                        </div>
                    </div>
                </div>
            )}

            {/* Whare Wananga training dashboard (z-[85], above the code viewer) */}
            {trainingDashboard && (
                <TrainingDashboard
                    toolName={trainingDashboard}
                    onClose={() => setTrainingDashboard(null)}
                    onStateChange={(tool, st) => setTrainStateOverrides(p => ({ ...p, [tool]: st }))}
                />
            )}

            {/* "Train tool now" asks first (z-[80]: above the code viewer that
                opened it, below the dashboard that opens next). The warning says
                only what the runner verifiably does - it does NOT claim that
                automations or other agent work are blocked, because they are not:
                start_training refuses a second run of the SAME tool and nothing
                else (vaf/whare_wananga/jobs.py). */}
            <ConfirmDialog
                open={trainConfirm !== null}
                title={tModals('tools.trainConfirmTitle', { tool: trainConfirm ?? '' })}
                body={(
                    <>
                        <p>{tModals('tools.trainConfirmCost')}</p>
                        <p>{tModals('tools.trainConfirmNoStop')}</p>
                    </>
                )}
                confirmLabel={tCommon('yes')}
                cancelLabel={tCommon('no')}
                onCancel={() => setTrainConfirm(null)}
                onConfirm={() => {
                    const name = trainConfirm;
                    setTrainConfirm(null);
                    if (!name) return;
                    handleTrainTool(name);
                    setTrainingDashboard(name);
                }}
            />

            {/* ── Workflow Creator (z-[80], above code viewer / tool editor) ── */}
            {workflowCreator !== null && (
                <WorkflowCreator
                    workflowId={workflowCreator.workflowId}
                    initialData={workflowCreator.initialData}
                    availableTools={tools}
                    takenIds={workflows.map(w => w.id)}
                    isSaving={isWorkflowSaving}
                    backendError={workflowBackendError}
                    onClose={() => setWorkflowCreator(null)}
                    onSave={(data) => {
                        if (workflowCreator.workflowId === null) {
                            onCreateWorkflow?.(data);
                        } else {
                            onUpdateWorkflow?.(data);
                            // If the visualizer is open behind the editor, refresh it once the save lands.
                            if (workflowModal) setVizNeedsRefresh(true);
                        }
                        setWorkflowCreator(null);
                    }}
                    onDelete={(id) => {
                        onDeleteWorkflow?.(id);
                        setWorkflowCreator(null);
                        setWorkflowModal(null);
                    }}
                />
            )}

            {/* Skills editor (create / edit a SKILL.md skill) */}
            {skillsEditor !== null && (
                <SkillsEditor
                    skillId={skillsEditor.skillId}
                    builtin={skillsEditor.builtin === true}
                    initialData={skillsEditor.initialData}
                    takenIds={skills.map(s => s.id)}
                    users={customToolUsers}
                    isSaving={isSkillSaving}
                    backendError={skillBackendError}
                    scanBlocked={skillScanBlocked}
                    onClose={() => setSkillsEditor(null)}
                    onSave={(data) => {
                        // Do NOT close here: a high-risk scan block returns skill_error and
                        // the editor must stay open with the findings. The editor closes on
                        // success via the skillSavedTick effect above.
                        if (skillsEditor.skillId === null) {
                            onCreateSkill?.(data);
                        } else {
                            onUpdateSkill?.(data);
                        }
                    }}
                    onDelete={(id) => {
                        onDeleteSkill?.(id);
                        setSkillsEditor(null);
                    }}
                    onUploadZip={(filename, base64, override) => {
                        onUploadSkill?.(filename, base64, override);
                    }}
                />
            )}

            {/* License Content Modal */}
            {showLicenseModal && (
                <div className="fixed inset-0 z-[70] flex items-center justify-center p-4 max-md:p-0" onClick={() => setShowLicenseModal(false)}>
                    <div className="absolute inset-0 bg-black/50 backdrop-blur-sm" />
                    <div
                        className="relative bg-white rounded-2xl border border-gray-200 shadow-2xl flex flex-col w-full max-w-2xl max-h-[80vh] animate-in fade-in zoom-in-95 duration-200 max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0"
                        onClick={(e) => e.stopPropagation()}
                    >
                        <div className="p-4 border-b border-gray-100 flex justify-between items-center shrink-0">
                            <h3 className="font-bold text-gray-900">{licenseModalTitle}</h3>
                            <button
                                onClick={() => setShowLicenseModal(false)}
                                className="p-1 hover:bg-gray-100 rounded-lg transition-colors"
                            >
                                <X size={20} className="text-gray-500" />
                            </button>
                        </div>
                        <div className="flex-1 overflow-auto p-6">
                            <pre className="text-[11px] text-gray-700 leading-relaxed font-mono whitespace-pre-wrap bg-gray-50 p-4 rounded-xl border border-gray-100">
                                {licenseModalContent}
                            </pre>
                        </div>
                        <div className="p-4 border-t border-gray-100 flex justify-end shrink-0">
                            <button
                                onClick={() => setShowLicenseModal(false)}
                                className="px-6 py-2 bg-gray-900 dark:bg-[#e6e6e6] text-white dark:text-[#181818] rounded-xl text-sm font-medium hover:bg-black dark:hover:bg-[#f5f5f5] dark:shadow-none transition-colors"
                            >
                                {tCommon('close')}
                            </button>
                        </div>
                    </div>
                </div>
            )}

            {/* MCP Servers Modal */}
            {showMcpModal && (
                <div className="fixed inset-0 z-[60] flex items-center justify-center p-4 max-md:p-0" onClick={() => setShowMcpModal(false)}>
                    <div className="absolute inset-0 bg-black/40 backdrop-blur-sm" />
                    <div className="relative bg-white w-full max-w-[90vw] h-[85vh] rounded-2xl shadow-2xl border border-gray-200 flex flex-col animate-in fade-in zoom-in-95 duration-200 overflow-hidden max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0" onClick={(e) => e.stopPropagation()}>
                        {/* Header */}
                        <div className="h-20 border-b border-gray-100 flex items-center justify-between px-8 shrink-0 bg-white z-10">
                            <div>
                                <h2 className="text-2xl font-bold text-gray-800">{tModals('mcp.title')}</h2>
                                <p className="text-sm text-gray-500">{tModals('mcp.configured', { connected: mcpConnectedCount, total: mcpServers.length })}</p>
                            </div>
                            <div className="flex items-center gap-2">
                                {onRefreshMcpServers && (
                                    <button onClick={onRefreshMcpServers} className="p-2 text-gray-500 hover:text-gray-700 rounded-full hover:bg-gray-100 transition-colors" title={tModals('mcp.refresh')}>
                                        <RefreshCw size={20} />
                                    </button>
                                )}
                                <button onClick={() => setShowMcpModal(false)} className="p-2 text-gray-400 hover:text-gray-600 rounded-full hover:bg-gray-100 transition-colors">
                                    <X size={24} />
                                </button>
                            </div>
                        </div>

                        {/* Search Bar */}
                        <div className="p-6 border-b border-gray-100 bg-gray-50/50">
                            <div className="relative max-w-md">
                                <Search size={20} className="absolute left-4 top-1/2 -translate-y-1/2 text-gray-400" />
                                <input
                                    type="text"
                                    placeholder={tModals('mcp.searchPlaceholder')}
                                    value={mcpSearch}
                                    onChange={(e) => setMcpSearch(e.target.value)}
                                    className="w-full pl-12 pr-4 h-12 bg-white border border-gray-200 rounded-xl text-base shadow-sm focus:outline-none focus:ring-2 focus:ring-amber-400 focus:border-amber-500 transition-all"
                                />
                            </div>
                        </div>

                        {/* Body */}
                        <div className="relative flex-1 overflow-y-auto p-6 bg-gray-50/30">
                            {currentUser?.role !== 'admin' ? (
                                <div className="text-center text-gray-400 py-12">{tModals('mcp.adminRequired')}</div>
                            ) : (
                                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 2xl:grid-cols-5 gap-6">

                                    {/* "Add MCP server" card (admin only, always first) */}
                                    {onSaveMcpServer && mcpSearch === '' && (
                                        <button
                                            onClick={() => setMcpServerEditor({ server: null })}
                                            className="group aspect-square bg-white rounded-2xl border-2 border-dashed border-gray-300 hover:border-amber-400 hover:shadow-lg hover:-translate-y-1 transition-all flex flex-col items-center justify-center gap-3 text-gray-400 hover:text-amber-500"
                                            title={tModals('mcp.addServer')}
                                        >
                                            <div className="w-12 h-12 rounded-full border-2 border-dashed border-current flex items-center justify-center text-2xl font-light">+</div>
                                            <span className="text-sm font-medium">{tModals('mcp.addServer')}</span>
                                        </button>
                                    )}

                                    {mcpServers
                                        .filter((srv) =>
                                            mcpSearch === '' ||
                                            srv.name.toLowerCase().includes(mcpSearch.toLowerCase()) ||
                                            (srv.command || '').toLowerCase().includes(mcpSearch.toLowerCase())
                                        )
                                        .map((srv) => (
                                        <button
                                            key={srv.name}
                                            onClick={() => setMcpServerEditor({ server: srv })}
                                            className="group relative aspect-square text-left bg-white rounded-2xl border-2 border-amber-200 hover:border-amber-500 hover:shadow-xl hover:-translate-y-1 transition-all overflow-hidden p-5 flex flex-col"
                                        >
                                            {/* Decoration */}
                                            <div className="absolute -right-4 -top-4 opacity-[0.03] group-hover:opacity-[0.08] transition-opacity rotate-12">
                                                <Network size={160} />
                                            </div>
                                            <div className="relative z-10 flex items-start justify-between mb-2">
                                                <div className="w-10 h-10 rounded-lg flex items-center justify-center bg-amber-50 text-amber-600 group-hover:bg-amber-600 group-hover:text-white transition-colors">
                                                    <Network size={20} />
                                                </div>
                                                <div className="flex items-center gap-1.5">
                                                    {/* A server waiting for its first sign-in is not broken: amber, and it says what it waits for. */}
                                                    <span className={`w-2 h-2 rounded-full ${srv.connected ? 'bg-green-500' : (!srv.enabled ? 'bg-gray-300' : (srv.sign_in_required ? 'bg-amber-400' : 'bg-red-400'))}`} />
                                                    <span className="text-[11px] text-gray-500">{srv.connected ? tModals('mcp.tools', { count: srv.tool_count ?? 0 }) : (!srv.enabled ? tModals('mcp.disabled') : (srv.sign_in_required ? tModals('mcp.signInNeeded') : tModals('mcp.offline')))}</span>
                                                </div>
                                            </div>
                                            <h3 className="relative z-10 text-base font-bold text-gray-800 truncate">{srv.name}</h3>
                                            <p className="relative z-10 text-xs text-gray-400 mt-1 line-clamp-2 break-all">{srv.transport === 'stdio' ? srv.command : srv.url}</p>
                                            {mcpFailure(srv) && (
                                                <p className="relative z-10 text-[11px] leading-snug text-red-600 mt-1 line-clamp-4 break-words" title={mcpFailure(srv)}>{mcpFailure(srv)}</p>
                                            )}
                                            {srv.auth === 'oauth' && srv.accounts_signed_in !== undefined && (
                                                <p className="relative z-10 text-[11px] text-gray-500 mt-1">{tModals('mcp.signInPerAccount', { count: srv.accounts_signed_in })}</p>
                                            )}
                                            <div className="relative z-10 mt-auto pt-2 flex items-center gap-1.5">
                                                <span className="px-2 py-0.5 bg-amber-100 text-amber-700 text-[10px] font-bold uppercase tracking-wider rounded-md">MCP</span>
                                                <span className="px-2 py-0.5 bg-gray-100 text-gray-600 text-[10px] font-bold uppercase tracking-wider rounded-md">{srv.permission_level}</span>
                                            </div>
                                        </button>
                                    ))}
                                    {mcpServers.length === 0 && !onSaveMcpServer && (
                                        <div className="col-span-full text-center text-gray-400 py-12">{tModals('mcp.noServers')}</div>
                                    )}
                                    {/* Empty state: admin, no servers yet */}
                                    {mcpServers.length === 0 && mcpSearch === '' && onSaveMcpServer && (
                                        <PanelEmptyState
                                            icon={<Network size={32} />}
                                            title={tModals('mcp.empty')}
                                            hint={tModals('mcp.emptyHint')}
                                            accentBg="bg-amber-50"
                                            accentText="text-amber-500"
                                        />
                                    )}
                                </div>
                            )}
                        </div>
                    </div>
                </div>
            )}

            {/* MCP Server Editor (add / edit) */}
            {mcpServerEditor && (
                <McpServerEditor
                    server={mcpServerEditor.server}
                    isSaving={isMcpSaving}
                    backendError={mcpBackendError}
                    onSave={(data) => { onSaveMcpServer?.(data); setMcpServerEditor(null); }}
                    onDelete={(name) => { onDeleteMcpServer?.(name); setMcpServerEditor(null); }}
                    onClose={() => setMcpServerEditor(null)}
                    onTest={onTestMcpServer}
                    testResult={mcpTestResult}
                    isTesting={isMcpTesting}
                />
            )}

            {/* Workflows Modal */}
            {showWorkflowsModal && (
                <div className="fixed inset-0 z-[60] flex items-center justify-center p-4 max-md:p-0" onClick={() => setShowWorkflowsModal(false)}>
                    <div className="absolute inset-0 bg-black/40 backdrop-blur-sm" />
                    <div
                        className="relative bg-white w-full max-w-[90vw] h-[85vh] rounded-2xl shadow-2xl border border-gray-200 flex flex-col animate-in fade-in zoom-in-95 duration-200 overflow-hidden max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0"
                        onClick={(e) => e.stopPropagation()}
                    >
                        {/* Header */}
                        <div className="h-20 border-b border-gray-100 flex items-center justify-between px-8 shrink-0 bg-white z-10">
                            <div>
                                <h2 className="text-2xl font-bold text-gray-800">{tModals('workflows.title')}</h2>
                                <p className="text-sm text-gray-500">{tModals('workflows.templatesAvailable', { count: workflows.length })}</p>
                            </div>
                            <button onClick={() => setShowWorkflowsModal(false)} className="p-2 text-gray-400 hover:text-gray-600 rounded-full hover:bg-gray-100 transition-colors">
                                <X size={24} />
                            </button>
                        </div>
                        
                        {/* Search Bar */}
                        <div className="p-6 border-b border-gray-100 bg-gray-50/50">
                            <div className="relative max-w-md">
                                <Search size={20} className="absolute left-4 top-1/2 -translate-y-1/2 text-gray-400" />
                                <input
                                    type="text"
                                    placeholder={tModals('workflows.searchPlaceholder')}
                                    value={workflowsSearch}
                                    onChange={(e) => setWorkflowsSearch(e.target.value)}
                                    className="w-full pl-12 pr-4 h-12 bg-white border border-gray-200 rounded-xl text-base shadow-sm focus:outline-none focus:ring-2 focus:ring-purple-500/20 focus:border-purple-500 transition-all"
                                />
                            </div>
                        </div>

                        {/* Workflows Grid */}
                        <div className="relative flex-1 overflow-y-auto p-6 bg-gray-50/30">
                            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 2xl:grid-cols-5 gap-6">

                                {/* ── "Create Workflow" card (admin only, always first) ── */}
                                {currentUser?.role === 'admin' && onCreateWorkflow && workflowsSearch === '' && (
                                    <button
                                        onClick={() => setWorkflowCreator({ workflowId: null })}
                                        className="group aspect-square bg-white rounded-2xl border-2 border-dashed border-gray-300 hover:border-purple-400 hover:shadow-lg hover:-translate-y-1 transition-all flex flex-col items-center justify-center gap-3 text-gray-400 hover:text-purple-500"
                                        title="Create a new workflow"
                                    >
                                        <div className="w-12 h-12 rounded-full border-2 border-dashed border-current flex items-center justify-center text-2xl font-light">
                                            +
                                        </div>
                                        <span className="text-sm font-medium">Create Workflow</span>
                                    </button>
                                )}

                                {workflows
                                    .filter(wf =>
                                        workflowsSearch === '' ||
                                        wf.name.toLowerCase().includes(workflowsSearch.toLowerCase()) ||
                                        wf.description.toLowerCase().includes(workflowsSearch.toLowerCase())
                                    )
                                    .map((wf, idx) => (
                                        <div
                                            key={idx}
                                            onClick={() => handleViewWorkflow(wf)}
                                            className={`group relative aspect-square bg-white rounded-2xl border-2 hover:shadow-xl hover:-translate-y-1 transition-all cursor-pointer overflow-hidden flex flex-col ${
                                                wf.is_custom
                                                    ? 'border-purple-200 hover:border-purple-500'
                                                    : 'border-gray-200 hover:border-purple-500'
                                            }`}
                                        >
                                            {/* Decoration: Workflow Icon Background */}
                                            <div className="absolute -right-4 -top-4 opacity-[0.03] group-hover:opacity-[0.08] transition-opacity rotate-12">
                                                <Workflow size={160} />
                                            </div>

                                            {/* Content */}
                                            <div className="p-5 flex-1 flex flex-col relative z-10">
                                                <div className="flex items-start justify-between mb-2">
                                                    <div className="w-10 h-10 rounded-lg bg-purple-50 text-purple-600 flex items-center justify-center shadow-sm group-hover:bg-purple-600 group-hover:text-white transition-colors">
                                                        <GitBranch size={20} />
                                                    </div>
                                                    <div className="flex flex-col items-end gap-1">
                                                        {wf.is_custom && (
                                                            <span className="px-2 py-0.5 bg-purple-100 text-purple-700 text-[10px] font-bold uppercase tracking-wider rounded-md">
                                                                Custom
                                                            </span>
                                                        )}
                                                        <span className="px-2 py-1 bg-gray-100 text-gray-600 text-[10px] font-bold uppercase tracking-wider rounded-md">
                                                            {tModals('workflows.steps', { count: wf.steps })}
                                                        </span>
                                                    </div>
                                                </div>

                                                <h3 className="text-lg font-bold text-gray-900 mb-1 group-hover:text-purple-600 transition-colors line-clamp-1">{wf.name}</h3>

                                                <div className="flex-1">
                                                    <p className="text-xs text-gray-500 line-clamp-4 leading-relaxed">
                                                        {wf.description}
                                                    </p>
                                                </div>

                                                <div className="mt-4 pt-3 border-t border-gray-100 flex items-center justify-between text-xs text-gray-400 group-hover:text-gray-600">
                                                    <span className="font-mono">{wf.is_custom ? 'User workflow' : tModals('workflows.template')}</span>
                                                    <div className="flex items-center gap-1 opacity-0 group-hover:opacity-100 transition-opacity text-purple-600 font-medium">
                                                        {tModals('workflows.details')} <ChevronRight size={12} />
                                                    </div>
                                                </div>
                                            </div>
                                            
                                            {/* Bottom Bar (Purple style) */}
                                            <div className="h-2 bg-gray-100 border-t border-gray-200 group-hover:bg-purple-50 group-hover:border-purple-100 transition-colors" />
                                        </div>
                                    ))}
                            </div>

                            {/* Empty State */}
                            {workflows.length > 0 && workflows.filter(wf =>
                                workflowsSearch === '' ||
                                wf.name.toLowerCase().includes(workflowsSearch.toLowerCase()) ||
                                wf.description.toLowerCase().includes(workflowsSearch.toLowerCase())
                            ).length === 0 && (
                                <div className="flex flex-col items-center justify-center py-20 text-center">
                                    <div className="w-16 h-16 bg-gray-100 rounded-full flex items-center justify-center mb-4 text-gray-400">
                                        <Search size={32} />
                                    </div>
                                    <h3 className="text-lg font-medium text-gray-900">{tModals('workflows.noWorkflowsFound')}</h3>
                                    <p className="text-sm text-gray-500 mt-1">{tModals('workflows.noWorkflowsFoundHint')}</p>
                                </div>
                            )}

                            {/* Empty state: no workflows at all */}
                            {workflows.length === 0 && workflowsSearch === '' && (
                                <PanelEmptyState
                                    icon={<GitBranch size={32} />}
                                    title={tModals('workflows.empty')}
                                    hint={tModals('workflows.emptyHint')}
                                    accentBg="bg-purple-50"
                                    accentText="text-purple-500"
                                />
                            )}
                        </div>
                    </div>
                </div>
            )}

            {/* Skills Modal - same layout as the Workflows modal */}
            {showSkillsModal && (
                <div className="fixed inset-0 z-[60] flex items-center justify-center p-4 max-md:p-0" onClick={() => setShowSkillsModal(false)}>
                    <div className="absolute inset-0 bg-black/40 backdrop-blur-sm" />
                    <div
                        className="relative bg-white w-full max-w-[90vw] h-[85vh] rounded-2xl shadow-2xl border border-gray-200 flex flex-col animate-in fade-in zoom-in-95 duration-200 overflow-hidden max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0"
                        onClick={(e) => e.stopPropagation()}
                    >
                        {/* Header */}
                        <div className="h-20 border-b border-gray-100 flex items-center justify-between px-8 shrink-0 bg-white z-10">
                            <div>
                                <h2 className="text-2xl font-bold text-gray-800">{tModals('skills.title')}</h2>
                                <p className="text-sm text-gray-500">{tModals('skills.available', { count: skills.length })}</p>
                            </div>
                            <button onClick={() => setShowSkillsModal(false)} className="p-2 text-gray-400 hover:text-gray-600 rounded-full hover:bg-gray-100 transition-colors">
                                <X size={24} />
                            </button>
                        </div>

                        {/* Search Bar */}
                        <div className="p-6 border-b border-gray-100 bg-gray-50/50">
                            <div className="relative max-w-md">
                                <Search size={20} className="absolute left-4 top-1/2 -translate-y-1/2 text-gray-400" />
                                <input
                                    type="text"
                                    placeholder={tModals('skills.searchPlaceholder')}
                                    value={skillsSearch}
                                    onChange={(e) => setSkillsSearch(e.target.value)}
                                    className="w-full pl-12 pr-4 h-12 bg-white border border-gray-200 rounded-xl text-base shadow-sm focus:outline-none focus:ring-2 focus:ring-emerald-500/20 focus:border-emerald-500 transition-all"
                                />
                            </div>
                        </div>

                        {/* Skills Grid */}
                        <div className="relative flex-1 overflow-y-auto p-6 bg-gray-50/30">
                            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 2xl:grid-cols-5 gap-6">

                                {/* "Create Skill" card (admin only, first) */}
                                {currentUser?.role === 'admin' && onCreateSkill && skillsSearch === '' && (
                                    <button
                                        onClick={() => {
                                            // Fetch non-admin users for the visibility picker, same as the
                                            // custom-tool editor does right before opening.
                                            if (onGetCustomToolUsers) onGetCustomToolUsers();
                                            setSkillsEditor({ skillId: null });
                                        }}
                                        className="group aspect-square bg-white rounded-2xl border-2 border-dashed border-gray-300 hover:border-emerald-400 hover:shadow-lg hover:-translate-y-1 transition-all flex flex-col items-center justify-center gap-3 text-gray-400 hover:text-emerald-500"
                                        title="Create a new skill"
                                    >
                                        <div className="w-12 h-12 rounded-full border-2 border-dashed border-current flex items-center justify-center text-2xl font-light">+</div>
                                        <span className="text-sm font-medium">Create Skill</span>
                                    </button>
                                )}

                                {skills
                                    .filter(s =>
                                        skillsSearch === '' ||
                                        s.name.toLowerCase().includes(skillsSearch.toLowerCase()) ||
                                        s.description.toLowerCase().includes(skillsSearch.toLowerCase())
                                    )
                                    .map((s, idx) => {
                                        const canManage = s.can_manage !== false;
                                        const invalid = s.valid === false;
                                        return (
                                            <div
                                                key={s.id || idx}
                                                onClick={() => { if (canManage) { if (onGetCustomToolUsers) onGetCustomToolUsers(); setSkillsEditor({ skillId: s.id, builtin: s.builtin === true, initialData: { name: s.name, description: s.description, source: s.source, shared_with: s.shared_with } }); } }}
                                                className={`group relative aspect-square bg-white rounded-2xl border-2 transition-all overflow-hidden flex flex-col ${canManage ? 'cursor-pointer hover:shadow-xl hover:-translate-y-1' : ''} ${invalid ? 'border-red-200 hover:border-red-400' : 'border-emerald-200 hover:border-emerald-500'}`}
                                            >
                                                <div className="absolute -right-4 -top-4 opacity-[0.03] group-hover:opacity-[0.08] transition-opacity rotate-12">
                                                    <Sparkles size={160} />
                                                </div>
                                                <div className="p-5 flex-1 flex flex-col relative z-10">
                                                    <div className="flex items-start justify-between mb-2">
                                                        <div className={`w-10 h-10 rounded-lg flex items-center justify-center shadow-sm transition-colors ${invalid ? 'bg-red-50 text-red-500' : 'bg-emerald-50 text-emerald-600 group-hover:bg-emerald-600 group-hover:text-white'}`}>
                                                            <Sparkles size={20} />
                                                        </div>
                                                        {invalid ? (
                                                            <span className="px-2 py-0.5 bg-red-100 text-red-700 text-[10px] font-bold uppercase tracking-wider rounded-md">{tModals('skills.invalid')}</span>
                                                        ) : (s.scan && (s.scan.level === 'high' || s.scan.level === 'medium') && (
                                                            <span
                                                                title={tModals('skills.riskTitle', { level: s.scan.level || '', score: s.scan.score ?? 0 })}
                                                                className={`px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider rounded-md ${s.scan.level === 'high' ? 'bg-red-100 text-red-700' : 'bg-amber-100 text-amber-700'}`}
                                                            >
                                                                {s.scan.level === 'high' ? tModals('skills.riskHigh') : tModals('skills.riskMedium')}
                                                            </span>
                                                        ))}
                                                    </div>
                                                    <h3 className={`text-lg font-bold text-gray-900 mb-1 transition-colors line-clamp-1 ${invalid ? '' : 'group-hover:text-emerald-600'}`}>{s.title || s.name}</h3>
                                                    <div className="flex-1">
                                                        <p className="text-xs text-gray-500 line-clamp-4 leading-relaxed">{invalid ? (s.error || s.description) : s.description}</p>
                                                    </div>
                                                    <div className="mt-4 pt-3 border-t border-gray-100 flex items-center justify-between text-xs text-gray-400 group-hover:text-gray-600">
                                                        <span className="font-mono">{s.id}</span>
                                                        {canManage && (
                                                            <div className="flex items-center gap-1 opacity-0 group-hover:opacity-100 transition-opacity text-emerald-600 font-medium">
                                                                {tModals('skills.edit')} <ChevronRight size={12} />
                                                            </div>
                                                        )}
                                                    </div>
                                                </div>
                                                <div className={`h-2 border-t transition-colors ${invalid ? 'bg-red-50 border-red-100' : 'bg-gray-100 border-gray-200 group-hover:bg-emerald-50 group-hover:border-emerald-100'}`} />
                                            </div>
                                        );
                                    })}
                            </div>

                            {/* Empty state: no skills at all */}
                            {skills.length === 0 && skillsSearch === '' && (
                                <PanelEmptyState
                                    icon={<Sparkles size={32} />}
                                    title={tModals('skills.empty')}
                                    hint={tModals('skills.emptyHint')}
                                    accentBg="bg-emerald-50"
                                    accentText="text-emerald-400"
                                />
                            )}

                            {/* Empty state: search found nothing */}
                            {skills.length > 0 && skills.filter(s =>
                                skillsSearch === '' ||
                                s.name.toLowerCase().includes(skillsSearch.toLowerCase()) ||
                                s.description.toLowerCase().includes(skillsSearch.toLowerCase())
                            ).length === 0 && (
                                <div className="flex flex-col items-center justify-center py-20 text-center">
                                    <div className="w-16 h-16 bg-gray-100 rounded-full flex items-center justify-center mb-4 text-gray-400">
                                        <Search size={32} />
                                    </div>
                                    <h3 className="text-lg font-medium text-gray-900">{tModals('skills.noneFound')}</h3>
                                    <p className="text-sm text-gray-500 mt-1">{tModals('skills.noneFoundHint')}</p>
                                </div>
                            )}
                        </div>
                    </div>
                </div>
            )}

            {/* Trusted Sources Modal - same size as Tools/Workflows */}
            {showTrustedSourcesModal && (
                <div className="fixed inset-0 z-[60] flex items-center justify-center p-4 max-md:p-0" onClick={() => setShowTrustedSourcesModal(false)}>
                    <div className="absolute inset-0 bg-black/40 backdrop-blur-sm" />
                    <div
                        className="relative bg-white w-full max-w-[90vw] h-[85vh] rounded-2xl shadow-2xl border border-gray-200 flex flex-col animate-in fade-in zoom-in-95 duration-200 overflow-hidden max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0"
                        onClick={(e) => e.stopPropagation()}
                    >
                        <div className="h-20 border-b border-gray-100 flex items-center justify-between px-8 shrink-0 bg-white z-10">
                            <div>
                                <h2 className="text-2xl font-bold text-gray-800">{tModals('trustedSources.title')}</h2>
                                <p className="text-sm text-gray-500">{tModals('trustedSources.subtitle')}</p>
                            </div>
                            <button onClick={() => setShowTrustedSourcesModal(false)} className="p-2 text-gray-400 hover:text-gray-600 rounded-full hover:bg-gray-100 transition-colors">
                                <X size={24} />
                            </button>
                        </div>
                        <div className="flex-1 overflow-y-auto px-4 pt-2 pb-4 bg-gray-50/30 space-y-3 min-h-0">
                            {trustedSourcesError && (
                                <div className="rounded-xl bg-red-50 border border-red-200 px-4 py-3 text-sm text-red-700">
                                    {trustedSourcesError}
                                </div>
                            )}
                            {(trustedSources.categories ?? []).length === 0 && !onCreateTrustedCategory ? (
                                <div className="flex flex-col items-center justify-center py-12 text-center">
                                    <div className="w-14 h-14 rounded-xl bg-gray-100 flex items-center justify-center mb-3 text-gray-400">
                                        <Link2 size={28} />
                                    </div>
                                    <p className="text-sm text-gray-600">{tModals('trustedSources.noCategories')}</p>
                                </div>
                            ) : (
                            <div className="grid grid-cols-[repeat(auto-fill,minmax(280px,320px))] gap-x-3 gap-y-2 justify-center justify-items-stretch items-start content-start">
                                {onCreateTrustedCategory && (
                                    <div className="w-full min-w-0 bg-white rounded-xl border border-gray-200 shadow-sm p-4 flex flex-col min-h-[180px]">
                                        {!showCreateCategoryForm ? (
                                            <button
                                                type="button"
                                                onClick={() => setShowCreateCategoryForm(true)}
                                                className="flex-1 flex flex-col items-center justify-center gap-2 py-6 rounded-lg border-2 border-dashed border-gray-200 text-gray-400 hover:border-gray-300 hover:text-gray-600 hover:bg-gray-50/50 transition-colors w-full"
                                            >
                                                <Plus size={40} className="shrink-0" />
                                                <span className="text-sm font-medium">{tModals('trustedSources.newCategory')}</span>
                                            </button>
                                        ) : (
                                            <div className="space-y-3">
                                                <p className="text-sm font-medium text-gray-700">{tModals('trustedSources.categoryNameUnique')}</p>
                                                <input
                                                    type="text"
                                                    placeholder={tModals('trustedSources.namePlaceholder')}
                                                    value={newCategoryName}
                                                    onChange={(e) => setNewCategoryName(e.target.value)}
                                                    className="w-full px-4 py-3 rounded-xl bg-white border border-gray-300 text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400 text-sm"
                                                    autoFocus
                                                />
                                                <div className="flex gap-2">
                                                    <button
                                                        onClick={() => {
                                                            const name = newCategoryName.trim();
                                                            if (name) {
                                                                onCreateTrustedCategory(name);
                                                                setNewCategoryName('');
                                                                setShowCreateCategoryForm(false);
                                                            }
                                                        }}
                                                        className="px-4 py-2 rounded-lg font-medium bg-gray-900 dark:bg-[#e6e6e6] text-white dark:text-[#181818] hover:bg-gray-800 dark:hover:bg-[#f5f5f5] transition-colors"
                                                    >
                                                        {tCommon('create')}
                                                    </button>
                                                    <button
                                                        onClick={() => { setShowCreateCategoryForm(false); setNewCategoryName(''); }}
                                                        className="px-4 py-2 rounded-lg font-medium bg-gray-100 text-gray-700 hover:bg-gray-200 transition-colors"
                                                    >
                                                        {tCommon('cancel')}
                                                    </button>
                                                </div>
                                            </div>
                                        )}
                                    </div>
                                )}
                                {([...(trustedSources.categories ?? [])]
                                    .sort((a, b) => {
                                        const aCustom = a.is_custom === true || a.description === 'Custom category';
                                        const bCustom = b.is_custom === true || b.description === 'Custom category';
                                        if (aCustom && !bCustom) return -1;
                                        if (!aCustom && bCustom) return 1;
                                        return 0;
                                    })
                                    .map((cat) => (
                                        <div key={cat.id} className="w-full min-w-0 bg-white rounded-xl border border-gray-200 shadow-sm p-4 flex flex-col">
                                            <div className="flex items-start justify-between gap-2">
                                                <div>
                                                    <h3 className="text-lg font-semibold text-gray-900">{cat.name}</h3>
                                                    {cat.description && <p className="text-xs text-gray-500 mt-0.5">{cat.description}</p>}
                                                </div>
                                                <div className="flex items-center gap-1 shrink-0">
                                                    {onAddTrustedSource && (
                                                        <button
                                                            onClick={() => { setAddFormCategoryId(cat.id); setTrustedSourceForm({ categoryId: cat.id, name: '', url: '' }); }}
                                                            className="p-2 text-gray-400 hover:text-gray-700 hover:bg-gray-100 rounded-lg transition-colors"
                                                            title={tModals('trustedSources.addLink', { name: cat.name })}
                                                        >
                                                            <Plus size={18} />
                                                        </button>
                                                    )}
                                                    {(Boolean(cat.is_custom || cat.description === 'Custom category') && onDeleteTrustedCategory) ? (
                                                        <button
                                                            type="button"
                                                            onClick={(e) => {
                                                                e.preventDefault();
                                                                e.stopPropagation();
                                                                if (!confirm(tModals('trustedSources.deleteCategoryConfirm'))) return;
                                                                onDeleteTrustedCategory(cat.id);
                                                            }}
                                                            className="p-2 cursor-pointer relative z-10 text-gray-400 hover:text-red-600 hover:bg-red-50 rounded-lg transition-colors"
                                                            title={tCommon('delete')}
                                                        >
                                                            <Trash2 size={18} />
                                                        </button>
                                                    ) : null}
                                                </div>
                                            </div>
                                            <ul className="mt-3 space-y-2 flex-1">
                                                {(cat.sources ?? []).map((src, idx) => (
                                                    <li key={idx} className="flex items-center justify-between gap-2 py-2 px-3 rounded-lg bg-gray-50 border border-gray-100">
                                                        <div className="min-w-0 flex-1">
                                                            <a href={src.url} target="_blank" rel="noopener noreferrer" className="text-sm font-medium text-gray-900 hover:text-blue-600 truncate block">{src.name}</a>
                                                            <span className="text-xs text-gray-500 truncate block">{src.url}</span>
                                                        </div>
                                                        <div className="flex items-center gap-2 shrink-0">
                                                            <span className="text-xs px-2 py-0.5 rounded-full bg-gray-200 text-gray-600">{tModals('trustedSources.trustScore', { score: src.trust_score })}</span>
                                                            {onRemoveTrustedSource && (
                                                                <button
                                                                    onClick={() => {
                                                                        if (!confirm(tModals('trustedSources.removeSourceConfirm'))) return;
                                                                        onRemoveTrustedSource((src.domains && src.domains[0]) || '', src.is_custom);
                                                                    }}
                                                                    className="p-2 text-gray-400 hover:text-red-600 hover:bg-red-50 rounded-lg transition-colors"
                                                                    title={tCommon('delete')}
                                                                >
                                                                    <Trash2 size={16} />
                                                                </button>
                                                            )}
                                                        </div>
                                                    </li>
                                                ))}
                                            </ul>
                                            {/* Inline add form for this category */}
                                            {onAddTrustedSource && addFormCategoryId === cat.id && (
                                                <div className="mt-4 pt-4 border-t border-gray-100 space-y-3">
                                                    <p className="text-sm font-medium text-gray-700">{tModals('trustedSources.addLink', { name: cat.name })}</p>
                                                    <input
                                                        type="text"
                                                        placeholder={tModals('trustedSources.namePlaceholder')}
                                                        value={trustedSourceForm.categoryId === cat.id ? trustedSourceForm.name : ''}
                                                        onChange={(e) => setTrustedSourceForm((f) => ({ ...f, name: e.target.value }))}
                                                        className="w-full px-4 py-3 rounded-xl bg-white border border-gray-300 text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400 text-sm"
                                                    />
                                                    <input
                                                        type="url"
                                                        placeholder="https://..."
                                                        value={trustedSourceForm.categoryId === cat.id ? trustedSourceForm.url : ''}
                                                        onChange={(e) => setTrustedSourceForm((f) => ({ ...f, url: e.target.value }))}
                                                        className="w-full px-4 py-3 rounded-xl bg-white border border-gray-300 text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400 text-sm"
                                                    />
                                                    <div className="flex gap-2">
                                                        <button
                                                            onClick={() => {
                                                                if (trustedSourceForm.name.trim() && trustedSourceForm.url.trim()) {
                                                                    onAddTrustedSource(cat.id, trustedSourceForm.name.trim(), trustedSourceForm.url.trim());
                                                                    setTrustedSourceForm({ categoryId: '', name: '', url: '' });
                                                                    setAddFormCategoryId(null);
                                                                }
                                                            }}
                                                            className="px-4 py-2 rounded-lg font-medium bg-gray-900 dark:bg-[#e6e6e6] text-white dark:text-[#181818] hover:bg-gray-800 dark:hover:bg-[#f5f5f5] transition-colors"
                                                        >
                                                            {tCommon('save')}
                                                        </button>
                                                        <button
                                                            onClick={() => { setAddFormCategoryId(null); setTrustedSourceForm({ categoryId: '', name: '', url: '' }); }}
                                                            className="px-4 py-2 rounded-lg font-medium bg-gray-100 text-gray-700 hover:bg-gray-200 transition-colors"
                                                        >
                                                            {tCommon('cancel')}
                                                        </button>
                                                    </div>
                                                </div>
                                            )}
                                        </div>
                                    )))}
                                </div>
                            )}
                        </div>
                    </div>
                </div>
            )}

            {/* Update and Repair: version, update, and the service node map */}
            {showUpdateRepairModal && (
                <UpdateRepairModal
                    currentUser={currentUser}
                    onClose={() => setShowUpdateRepairModal(false)}
                />
            )}

            {/* Workflow Visualizer Modal */}
            {workflowModal && (
                <div className="fixed inset-0 z-[70] flex items-center justify-center p-4 max-md:p-0" onClick={() => setWorkflowModal(null)}>
                    <div className="absolute inset-0 bg-black/50 backdrop-blur-md" />
                    <div
                        className="relative bg-white w-full max-w-[90vw] h-[90vh] rounded-2xl shadow-2xl flex flex-col animate-in fade-in zoom-in-95 duration-200 overflow-hidden max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0"
                        onClick={(e) => e.stopPropagation()}
                    >
                        {/* Header */}
                        <div className="h-16 border-b border-gray-100 flex items-center justify-between px-6 shrink-0 bg-white z-10">
                            <div className="flex items-center gap-3">
                                <div className="w-8 h-8 rounded-lg bg-purple-50 text-purple-600 flex items-center justify-center">
                                    <GitBranch size={18} />
                                </div>
                                <div>
                                    <h2 className="text-lg font-bold text-gray-800">{workflowModal.name}</h2>
                                    <p className="text-xs text-gray-500">{tModals('workflows.flowVisualization')}</p>
                                </div>
                            </div>
                            <div className="flex items-center gap-2">
                                {workflowModal.is_custom && currentUser?.role === 'admin' && onUpdateWorkflow && (
                                    <button
                                        onClick={handleEditWorkflowFromModal}
                                        className="flex items-center gap-2 px-4 py-2 bg-purple-600 hover:bg-purple-700 text-white font-medium rounded-lg transition-colors text-sm"
                                    >
                                        <Edit size={16} />
                                        {tCommon('edit')}
                                    </button>
                                )}
                                <button onClick={() => setWorkflowModal(null)} className="p-2 text-gray-400 hover:text-gray-600 rounded-full hover:bg-gray-100 transition-colors">
                                    <X size={20} />
                                </button>
                            </div>
                        </div>
                        
                        {/* Content Split View */}
                        <div className="flex-1 flex overflow-hidden">
                            {/* Left: ReactFlow Canvas - Lazy loaded */}
                            <div className="flex-1 bg-gray-50 relative border-r border-gray-200">
                                <Suspense fallback={<ReactFlowFallback />}>
                                    <ReactFlow
                                        nodes={nodes}
                                        edges={edges}
                                        onNodesChange={onNodesChange}
                                        onEdgesChange={onEdgesChange}
                                        onNodeClick={onNodeClick}
                                        nodesDraggable={false}
                                        fitView
                                        fitViewOptions={{ padding: 0.2 }}
                                        proOptions={{ hideAttribution: true }}
                                    >
                                        <Background color="#ccc" gap={20} />
                                        <Controls />
                                    </ReactFlow>
                                </Suspense>
                            </div>

                            {/* Right: Code Viewer (Fixed 30%) */}
                            <div className="w-[30%] shrink-0 bg-[#1e1e1e] flex flex-col border-l border-gray-800">
                                <div className="h-10 border-b border-gray-700 flex items-center px-4 bg-[#252526] shrink-0">
                                    <span className="text-xs font-mono font-medium text-gray-400 uppercase tracking-wide">{tModals('workflows.stepDefinition')}</span>
                                </div>
                                <div className="flex-1 overflow-auto p-4 font-mono text-xs text-[#d4d4d4] leading-relaxed selection:bg-purple-500/30">
                                    <pre>{workflowModal.selectedCode}</pre>
                                </div>
                            </div>
                        </div>
                    </div>
                </div>
            )}

            {/* Memory System Modal */}
            {/* Chat archive. Same footprint as the memory graph, and the same split
                the memory tab uses: the search and its hits on the LEFT, the chats
                on the RIGHT. Clicking a hit opens that chat scrolled to the line the
                hit was found in - a search that only names the chat leaves the
                reader to find the sentence again by hand. */}
            {showArchive && (
                <div className="fixed inset-0 z-[60] flex items-center justify-center p-4 max-md:p-0" onClick={() => setShowArchive(false)}>
                    <div className="absolute inset-0 bg-black/40 backdrop-blur-sm" />
                    <div
                        className="relative bg-white dark:bg-[#181818] w-full max-w-[95vw] h-[90vh] rounded-2xl shadow-2xl border border-gray-200 dark:border-[#2a2a2a] flex flex-col animate-in fade-in zoom-in-95 duration-200 overflow-hidden max-md:max-w-none max-md:h-[100dvh] max-md:rounded-none max-md:border-0"
                        onClick={(e) => e.stopPropagation()}
                    >
                        <div className="flex items-center justify-between p-6 border-b border-gray-200 dark:border-[#2a2a2a] shrink-0 bg-gray-50 dark:bg-[#1f1f1f] max-md:p-4">
                            <div className="flex items-center gap-3 min-w-0">
                                <Folder className="w-5 h-5 text-gray-500" />
                                <div className="min-w-0">
                                    <h2 className="text-base font-semibold text-gray-900 dark:text-[#e6e6e6]">{tPersona('archive')}</h2>
                                    <p className="text-xs text-gray-500 truncate">{tPersona('archiveDesc')}</p>
                                </div>
                            </div>
                            <button type="button" onClick={() => setShowArchive(false)} className="text-gray-400 hover:text-gray-600">
                                <X className="w-5 h-5" />
                            </button>
                        </div>

                        <div className="flex-1 flex min-h-0 max-md:flex-col">
                            {/* LEFT: the archived chats, or the opened one. RIGHT: the
                                search and its hits - the reader searches, then reads, and
                                the reading surface is the wider one. */}
                            {!archiveOpenId ? (
                                <div className="flex-1 overflow-y-auto p-6 min-h-0">
                                    {archiveChats === null ? (
                                        // Closed boxes in the grid's own columns, each the height of
                                        // a real one (the drawing, its name and its line).
                                        <Skeleton>
                                            <div className="grid grid-cols-5 gap-4 max-xl:grid-cols-4 max-md:grid-cols-2">
                                                {Array.from({ length: 10 }).map((_, i) => (
                                                    <SkeletonBar key={i} className="h-[162px] rounded-2xl"
                                                        style={{ animationDelay: `${(i * 0.08).toFixed(2)}s` }} />
                                                ))}
                                            </div>
                                        </Skeleton>
                                    ) : archiveChats.length === 0 ? (
                                        <p className="text-sm text-gray-400">{tPersona('archiveEmpty')}</p>
                                    ) : (
                                        // A grid of archive boxes rather than a list of rows: the
                                        // panel is a place things were PUT AWAY, and a row reads like
                                        // a menu entry. Hovering lifts the box and swings its lid open
                                        // - the affordance says "there is something inside" without a
                                        // caption saying it.
                                        <div className="grid grid-cols-5 gap-4 max-xl:grid-cols-4 max-md:grid-cols-2">
                                            {archiveChats.map(c => (
                                                <button key={c.id} type="button" onClick={() => setArchiveOpenId(c.id)}
                                                        className="group/box text-center p-4 rounded-2xl border border-gray-200 dark:border-[#2a2a2a] bg-white dark:bg-[#1f1f1f] transition-[transform,border-color,box-shadow] duration-200 ease-out hover:-translate-y-1 hover:scale-[1.03] hover:border-gray-300 dark:hover:border-yellow-400/70 hover:shadow-lg dark:hover:shadow-yellow-400/5">
                                                    {/* Box on top, its caption centred underneath: the card is
                                                        a label on a container, and a drawing beside left-aligned
                                                        text left most of the card empty while reading as
                                                        off-centre. Narrower cards for the same reason. */}
                                                    <svg viewBox="0 0 64 52" className="w-24 h-20 mx-auto mb-3" aria-hidden="true">
                                                        {/* The lid lifts STRAIGHT up and stays level - the way one
                                                            comes off a document box - instead of hinging at the
                                                            back. Kept in the group so the whole card's hover
                                                            drives it. */}
                                                        <g className="transition-transform duration-300 ease-out group-hover/box:-translate-y-[7px]">
                                                            <rect x="6" y="10" width="52" height="10" rx="2"
                                                                  className="fill-gray-300 dark:fill-[#4a4a4a]" />
                                                            <rect x="26" y="13" width="12" height="4" rx="1"
                                                                  className="fill-gray-400 dark:fill-[#5e5e5e]" />
                                                        </g>
                                                        <path d="M8 22 h48 l-3 24 a2 2 0 0 1 -2 2 h-38 a2 2 0 0 1 -2 -2 z"
                                                              className="fill-gray-200 dark:fill-[#333]" />
                                                        <rect x="20" y="31" width="24" height="3" rx="1.5"
                                                              className="fill-gray-400/70 dark:fill-[#555]" />
                                                    </svg>
                                                    <div className="text-sm text-gray-800 dark:text-[#e6e6e6] truncate" title={c.name}>{c.name}</div>
                                                    <div className="text-xs text-gray-400 mt-0.5 truncate">
                                                        {tPersona('archiveMeta', { count: c.message_count, date: (c.updated_at || '').slice(0, 10) })}
                                                    </div>
                                                </button>
                                            ))}
                                        </div>
                                    )}
                                </div>
                            ) : (
                                <div className="flex-1 flex flex-col min-h-0">
                                    {/* The way back out, and the way to end it for good.
                                        Both need to be readable: the back link was grey on
                                        near-black, which is a control you have to hunt for. */}
                                    {/* A real header row ABOVE the scroller, not a sticky bar
                                        inside it. A sticky box is pinned by its MARGIN box, so
                                        the negative top margin that used to let the bar span
                                        the container's padding pushed the pinned row DOWN by
                                        that same amount instead, and the conversation scrolled
                                        through the uncovered strip it left above itself.
                                        Outside the scroller there is no strip to cover, and no
                                        offset that has to stay in sync with the padding. */}
                                    <div className="shrink-0 px-6 pt-6 pb-4 flex items-center justify-between gap-4">
                                        <button type="button" onClick={() => { setArchiveOpenId(null); setArchiveJump(null); }}
                                                className="inline-flex items-center gap-1.5 px-3 py-1.5 text-sm rounded-lg border border-gray-200 dark:border-[#2a2a2a] text-gray-700 dark:text-[#e6e6e6] hover:bg-gray-50 dark:hover:bg-[#242424] transition-colors">
                                            <ArrowLeft className="w-4 h-4" /> {tPersona('archiveBack')}
                                        </button>
                                        <button type="button"
                                                onClick={() => setArchiveToDelete(
                                                    archiveChats?.find(c => c.id === archiveOpenId) || null)}
                                                className="inline-flex items-center gap-1.5 px-3 py-1.5 text-sm rounded-lg border border-red-200 dark:border-red-900/50 text-red-600 dark:text-red-400 hover:bg-red-50 dark:hover:bg-red-950/30 transition-colors">
                                            <Trash2 className="w-4 h-4" /> {tPersona('archiveDelete')}
                                        </button>
                                    </div>
                                    <div className="flex-1 overflow-y-auto px-6 pb-6 min-h-0">
                                        {archiveMsgsFor !== archiveOpenId ? (
                                            <Skeleton>
                                                <div className="space-y-3 max-w-3xl">
                                                    {[44, 64, 44, 84, 44, 64].map((h, i) => (
                                                        <SkeletonBar key={i} className="rounded-xl"
                                                            style={{ height: h, animationDelay: `${(i * 0.08).toFixed(2)}s` }} />
                                                    ))}
                                                </div>
                                            </Skeleton>
                                        ) : (
                                        <div className="space-y-3 max-w-3xl">
                                            {archiveMsgs.map((m, i) => (
                                                <div key={i} id={`arch-msg-${i}`}
                                                     className={cn("p-3 rounded-xl text-sm whitespace-pre-wrap",
                                                         m.role === 'user'
                                                             ? "bg-gray-100 dark:bg-[#242424] text-gray-800 dark:text-[#e6e6e6]"
                                                             : "bg-white dark:bg-[#1f1f1f] border border-gray-200 dark:border-[#2a2a2a] text-gray-700 dark:text-[#c8c8c8]")}>
                                                    {(() => {
                                                        // The PASSAGE the agent would be handed for this hit,
                                                        // marked as one block, with the matching words picked
                                                        // out inside it: the question a reader has is "what
                                                        // does the model actually see", and a scatter of
                                                        // single marked words does not answer it.
                                                        const span = (archiveJump && archiveJump.index === i) ? archiveJump.span : undefined;
                                                        if (!span) return markMatches(m.content, archiveJump?.words);
                                                        const [a, b] = span;
                                                        return (<>
                                                            {m.content.slice(0, a)}
                                                            <span className="bg-black/10 dark:bg-yellow-300/25 rounded px-0.5 ring-1 ring-black/20 dark:ring-yellow-300/40">
                                                                {markMatches(m.content.slice(a, b), archiveJump?.words)}
                                                            </span>
                                                            {m.content.slice(b)}
                                                        </>);
                                                    })()}
                                                </div>
                                            ))}
                                        </div>
                                        )}
                                    </div>
                                </div>
                            )}

                            {/* RIGHT: search + hits */}
                            <div className="w-80 shrink-0 border-l border-gray-200 dark:border-[#2a2a2a] flex flex-col min-h-0 max-md:w-full max-md:border-l-0 max-md:border-t">
                                <div className="p-4 shrink-0">
                                    <div className="relative">
                                        <Search className="w-4 h-4 text-gray-400 absolute left-3 top-1/2 -translate-y-1/2" />
                                        <input
                                            value={archiveQuery}
                                            onChange={(e) => setArchiveQuery(e.target.value)}
                                            placeholder={tPersona('archiveSearch')}
                                            className="w-full pl-9 pr-3 py-2 text-sm rounded-lg border border-gray-200 dark:border-[#2a2a2a] bg-white dark:bg-[#1f1f1f] text-gray-800 dark:text-[#e6e6e6] outline-none focus:border-gray-400"
                                        />
                                    </div>
                                </div>
                                <div className="flex-1 overflow-y-auto px-4 pb-4 space-y-2">
                                    {archiveQuery.trim().length < 2 ? (
                                        <p className="text-xs text-gray-400">{tPersona('archiveSearchHint')}</p>
                                    ) : archiveHits.length === 0 ? (
                                        <p className="text-xs text-gray-400">{tPersona('archiveNoHits')}</p>
                                    ) : archiveHits.map((h, i) => (
                                        <button key={`${h.chat_id}-${h.index}-${i}`} type="button"
                                                onClick={() => {
                                                    setArchiveOpenId(h.chat_id);
                                                    setArchiveJump({ index: h.index, words: h.words || [], span: h.span });
                                                    if (h.index >= 0) {
                                                        setTimeout(() => {
                                                            document.getElementById(`arch-msg-${h.index}`)?.scrollIntoView({ block: 'center' });
                                                        }, 120);
                                                    }
                                                }}
                                                className="w-full text-left p-2 rounded-lg border border-gray-100 dark:border-[#242424] hover:bg-gray-50 dark:hover:bg-[#242424]">
                                            <div className="text-xs font-medium text-gray-700 dark:text-[#c8c8c8] truncate">{h.name}</div>
                                            <div className="text-xs text-gray-500 line-clamp-2">{markMatches(h.line, h.words)}</div>
                                        </button>
                                    ))}
                                </div>
                            </div>
                        </div>
                    </div>
                </div>
            )}

            {/* Deleting an archived chat. Same shape and same arming delay as the
                other destructive dialogs - what differs is what it has to say:
                this is the last copy, and the agent's memory loses it too. */}
            {archiveToDelete && (
                <div className="fixed inset-0 z-[120] flex items-center justify-center bg-black/60 backdrop-blur-sm p-4"
                     onClick={() => setArchiveToDelete(null)}>
                    <div className="relative bg-white dark:bg-[#181818] rounded-2xl shadow-2xl w-full max-w-md border border-gray-200 dark:border-[#2a2a2a] p-6"
                         onClick={(e) => e.stopPropagation()}>
                        <div className="flex items-center gap-3 mb-3">
                            <div className="w-9 h-9 rounded-xl bg-red-500/10 flex items-center justify-center shrink-0">
                                <Trash2 className="w-5 h-5 text-red-500" />
                            </div>
                            <div className="text-sm font-medium text-gray-900 dark:text-[#e6e6e6]">
                                {tPersona('archiveDeleteTitle')}
                            </div>
                        </div>
                        <p className="text-sm text-gray-600 dark:text-[#8a8a8a] mb-5">
                            {tPersona('archiveDeleteBody', { title: archiveToDelete.name })}
                        </p>
                        <div className="flex gap-2">
                            <button type="button" onClick={() => setArchiveToDelete(null)}
                                    className="flex-1 px-4 py-2 rounded-lg border border-gray-200 dark:border-[#2a2a2a] text-sm text-gray-700 dark:text-[#c8c8c8] hover:bg-gray-50 dark:hover:bg-[#242424] transition-colors">
                                {tPersona('archiveDeleteCancel')}
                            </button>
                            <button type="button"
                                    disabled={archiveArmedIn > 0}
                                    onClick={() => {
                                        const id = archiveToDelete.id;
                                        fetch(`${archiveBase}/api/archive/chats/${encodeURIComponent(id)}`,
                                              { method: 'DELETE', credentials: 'include' })
                                            .then(r => {
                                                if (!r.ok) return;
                                                setArchiveChats(list => (list ?? []).filter(c => c.id !== id));
                                                setArchiveOpenId(null);
                                                setArchiveJump(null);
                                                setArchiveHits(h => h.filter(x => x.chat_id !== id));
                                            })
                                            .catch(() => {})
                                            .finally(() => setArchiveToDelete(null));
                                    }}
                                    className="flex-1 px-4 py-2 rounded-lg bg-red-600 hover:bg-red-700 disabled:bg-red-600/40 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors">
                                <span className="inline-flex items-center justify-center gap-2">
                                    {archiveArmedIn > 0
                                        ? (<><Lock className="w-4 h-4" />{archiveArmedIn}</>)
                                        : (<><Unlock className="w-4 h-4" />{tPersona('archiveDeleteConfirm')}</>)}
                                </span>
                            </button>
                        </div>
                    </div>
                </div>
            )}

            {showMemoryModal && (
                <div className="fixed inset-0 z-[60] flex items-center justify-center p-4 max-md:p-0" onClick={() => setShowMemoryModal(false)}>
                    <div className="absolute inset-0 bg-black/40 backdrop-blur-sm" />
                    <div
                        className="relative bg-white w-full max-w-[95vw] h-[90vh] rounded-2xl shadow-2xl border border-gray-200 flex flex-col animate-in fade-in zoom-in-95 duration-200 overflow-hidden max-md:max-w-none max-md:h-[100dvh] max-md:rounded-none max-md:border-0"
                        onClick={(e) => e.stopPropagation()}
                    >
                        {/* Header (DESIGN: modal header, gray palette) */}
                        <div className="flex items-center justify-between p-6 border-b border-gray-200 shrink-0 bg-gray-50 z-10 max-md:p-4 max-md:gap-2">
                            <div className="flex items-center gap-3 min-w-0">
                                <div className="w-10 h-10 rounded-xl bg-gray-900 dark:bg-[#2e2e2e] flex items-center justify-center shrink-0 max-md:w-9 max-md:h-9">
                                    <Brain size={20} className="text-white" />
                                </div>
                                <div className="min-w-0">
                                    <h2 className="text-xl font-bold text-gray-900 max-md:text-base truncate">{tModals('memory.title')}</h2>
                                    <p className="text-sm text-gray-500">
                                        {memoryStats?.memories ?? 0} memories • {memoryStats?.chunks ?? 0} chunks • {memoryGraphEdgeCount} connections
                                    </p>
                                </div>
                            </div>
                            <div className="flex items-center gap-3 shrink-0 max-md:gap-1.5">
                                <button
                                    onClick={() => void fetchMemoryGraphAll()}
                                    disabled={memoryGraphLoading}
                                    className="flex items-center gap-2 px-4 py-2 max-md:px-2.5 bg-gray-100 hover:bg-gray-200 text-gray-700 font-medium rounded-lg transition-colors text-sm disabled:opacity-50"
                                >
                                    <RefreshCw size={16} className={memoryGraphLoading ? 'animate-spin' : ''} />
                                    <span className="max-md:hidden">{tCommon('refresh')}</span>
                                </button>
                                <a
                                    href="/memory"
                                    target="_blank"
                                    className="flex items-center gap-2 px-4 py-2 max-md:px-2.5 bg-gray-900 dark:bg-[#e6e6e6] hover:bg-gray-800 dark:hover:bg-[#f5f5f5] text-white dark:text-[#181818] font-medium rounded-lg transition-colors text-sm whitespace-nowrap"
                                >
                                    {tModals('memory.openFullView')}
                                    <ChevronRight size={16} className="max-md:hidden" />
                                </a>
                                <button onClick={() => setShowMemoryModal(false)} className="p-2 hover:bg-gray-200 rounded-lg transition-colors text-gray-500 hover:text-gray-700" title={tCommon('close')}>
                                    <X size={20} />
                                </button>
                            </div>
                        </div>
                        
                        {/* Graph Content - the same Sigma renderer as /memory
                            (loading/empty/error states live inside MemoryGraph) */}
                        <div className="flex-1 overflow-hidden bg-gray-50">
                            <MemoryGraph className="h-full w-full" />
                        </div>

                        {/* Footer Stats (DESIGN: meta text, status badges) */}
                        <div className="border-t border-gray-200 flex items-center justify-between px-6 py-3 bg-gray-50">
                            <div className="text-xs text-gray-400">Sigma.js WebGL</div>
                            <div className="flex items-center gap-2">
                                {memoryStats?.db_connected ? (
                                    <span className="text-xs px-2 py-0.5 rounded-full bg-green-100 text-green-700">
                                        {tModals('memory.connected')}
                                    </span>
                                ) : (
                                    <span className="text-xs px-2 py-0.5 rounded-full bg-red-100 text-red-600">
                                        {tModals('memory.disconnected')}
                                    </span>
                                )}
                            </div>
                        </div>
                    </div>
                </div>
            )}

            <AutomationCalendarModal
                isOpen={showCreateAutomationModal}
                onClose={() => { setShowCreateAutomationModal(false); setCalendarInitialDayTs(null); }}
                currentUser={currentUser}
                automations={automations}
                automationNotes={automationNotes}
                automationTodos={automationTodos}
                onSendPlannerMessage={onSendPlannerMessage}
                plannerState={plannerState}
                userTimeFormat={userTimeFormat}
                onSubmitCreateAutomation={onCreateAutomationSubmit}
                onAutomationCreated={onAutomationCreated}
                calendarVersion={calendarVersion}
                initialDayTs={calendarInitialDayTs}
                onEditAutomation={(auto) => setEditingAutomation({
                    id: auto.id,
                    name: auto.name,
                    prompt: auto.prompt ?? auto.description ?? '',
                    frequency: auto.frequency,
                    time: auto.time,
                    weekday: auto.weekday ?? undefined,
                    day: auto.day ?? undefined,
                })}
            />

            {editingAutomation && (
                <CreateAutomationPopup
                    isOpen={true}
                    onClose={() => setEditingAutomation(null)}
                    initialDate={new Date()}
                    initialHour={(() => { const p = (editingAutomation.time || '06:00').split(':'); return Math.max(0, Math.min(23, parseInt(p[0], 10) || 0)); })()}
                    initialMinute={(() => { const p = (editingAutomation.time || '06:00').split(':'); return Math.max(0, Math.min(59, parseInt(p[1], 10) || 0)); })()}
                    editTask={editingAutomation}
                    onCreated={() => { setEditingAutomation(null); onAutomationCreated?.(); }}
                    onSubmit={onCreateAutomationSubmit}
                    onDelete={(taskId) => { onDeleteAutomation?.(taskId); setEditingAutomation(null); onAutomationCreated?.(); }}
                />
            )}

            {/* User Identity Modal */}
            {showUserIdentityModal && (
                <div className="fixed inset-0 z-[60] flex items-center justify-center p-4 max-md:p-0" onClick={() => { setShowUserIdentityModal(false); setIsEditingUserIdentity(false); setUserIdentityDraft(null); }}>
                    <div className="absolute inset-0 bg-black/40 backdrop-blur-sm" />
                    <div
                        className="relative bg-white w-full max-w-[95vw] h-[90vh] rounded-2xl shadow-2xl border border-gray-200 flex flex-col animate-in fade-in zoom-in-95 duration-200 overflow-hidden max-md:max-w-none max-md:h-[100dvh] max-md:rounded-none max-md:border-0"
                        onClick={(e) => e.stopPropagation()}
                    >
                        <div className="flex items-center justify-between p-4 border-b border-gray-200 shrink-0 bg-amber-50">
                            <div className="flex items-center gap-3">
                                <div className="w-10 h-10 rounded-xl bg-amber-200 flex items-center justify-center">
                                    <User size={20} className="text-amber-800" />
                                </div>
                                <div>
                                    <h2 className="text-xl font-bold text-gray-900">{tModals('userIdentity.title')}</h2>
                                    <p className="text-sm text-gray-500">{tModals('userIdentity.subtitle')}</p>
                                </div>
                            </div>
                            <button onClick={() => setShowUserIdentityModal(false)} className="p-2 hover:bg-amber-100 rounded-lg transition-colors text-gray-500 hover:text-gray-700" title={tCommon('close')}>
                                <X size={20} />
                            </button>
                        </div>
                        <div className="flex-1 overflow-hidden flex min-h-0 max-md:flex-col">
                            {/* Left: User identity (human) – user_identity.json */}
                            <div className="flex-1 min-w-0 border-r border-gray-200 overflow-y-auto p-5 bg-gray-50 max-md:border-r-0 max-md:p-4">
                                <div className="flex items-center justify-between mb-3">
                                    <h3 className="text-sm font-semibold text-gray-700">{tModals('userIdentity.identityHeading')}</h3>
                                    {personaData?.user_identity && !isEditingUserIdentity && (
                                        <button
                                            onClick={startEditingUserIdentity}
                                            className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-amber-700 bg-amber-100 hover:bg-amber-200 rounded-lg transition-colors"
                                            title={tCommon('edit')}
                                        >
                                            <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M15.232 5.232l3.536 3.536m-2.036-5.036a2.5 2.5 0 113.536 3.536L6.5 21.036H3v-3.572L16.732 3.732z" />
                                            </svg>
                                            {tCommon('edit')}
                                        </button>
                                    )}
                                    {isEditingUserIdentity && (
                                        <div className="flex gap-2">
                                            <button
                                                onClick={saveUserIdentity}
                                                className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-white bg-green-500 hover:bg-green-600 rounded-lg transition-colors"
                                            >
                                                <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M5 13l4 4L19 7" />
                                                </svg>
                                                {tCommon('save')}
                                            </button>
                                            <button
                                                onClick={cancelEditingUserIdentity}
                                                className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-gray-700 bg-gray-200 hover:bg-gray-300 rounded-lg transition-colors"
                                            >
                                                {tCommon('cancel')}
                                            </button>
                                        </div>
                                    )}
                                </div>
                                <p className="text-xs text-gray-500 mb-4">
                                    {isEditingUserIdentity
                                        ? tModals('userIdentity.editHint')
                                        : tModals('userIdentity.viewHint')}
                                </p>

                                {personaData?.user_identity ? (
                                    isEditingUserIdentity && userIdentityDraft ? (
                                        /* Edit Mode - Text inputs */
                                        <div className="space-y-4 text-sm">
                                            <div>
                                                <label className="text-gray-500 font-medium text-xs uppercase tracking-wide">{tModals('userIdentity.name')}</label>
                                                <input
                                                    type="text"
                                                    value={userIdentityDraft.name}
                                                    onChange={(e) => setUserIdentityDraft({ ...userIdentityDraft, name: e.target.value })}
                                                    className="mt-1 w-full px-3 py-2 border border-gray-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-amber-500 focus:border-transparent text-sm"
                                                />
                                            </div>
                                            <div>
                                                <label className="text-gray-500 font-medium text-xs uppercase tracking-wide">{tModals('userIdentity.language')}</label>
                                                <input
                                                    type="text"
                                                    value={userIdentityDraft.preferred_language}
                                                    onChange={(e) => setUserIdentityDraft({ ...userIdentityDraft, preferred_language: e.target.value })}
                                                    className="mt-1 w-full px-3 py-2 border border-gray-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-amber-500 focus:border-transparent text-sm"
                                                    placeholder="e.g. de, en, tr"
                                                />
                                            </div>
                                            <div className="grid grid-cols-2 gap-3">
                                                <div>
                                                    <label className="text-gray-500 font-medium text-xs uppercase tracking-wide">{tModals('userIdentity.city')}</label>
                                                    <input
                                                        type="text"
                                                        value={userIdentityDraft.city}
                                                        onChange={(e) => setUserIdentityDraft({ ...userIdentityDraft, city: e.target.value })}
                                                        className="mt-1 w-full px-3 py-2 border border-gray-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-amber-500 focus:border-transparent text-sm"
                                                        placeholder="e.g. Berlin, Munich"
                                                    />
                                                </div>
                                                <div>
                                                    <label className="text-gray-500 font-medium text-xs uppercase tracking-wide">{tModals('userIdentity.country')}</label>
                                                    <input
                                                        type="text"
                                                        value={userIdentityDraft.country}
                                                        onChange={(e) => setUserIdentityDraft({ ...userIdentityDraft, country: e.target.value })}
                                                        className="mt-1 w-full px-3 py-2 border border-gray-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-amber-500 focus:border-transparent text-sm"
                                                        placeholder="e.g. Germany, DE"
                                                    />
                                                </div>
                                            </div>
                                            <p className="text-xs text-gray-400 -mt-1">{tModals('userIdentity.locationHint')}</p>
                                            <div>
                                                <label className="text-gray-500 font-medium text-xs uppercase tracking-wide">{tModals('userIdentity.mainMessenger')}</label>
                                                <select
                                                    value={userIdentityDraft.main_messenger || ''}
                                                    onChange={(e) => setUserIdentityDraft({ ...userIdentityDraft, main_messenger: e.target.value })}
                                                    className="mt-1 w-full px-3 py-2 border border-gray-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-amber-500 focus:border-transparent text-sm"
                                                >
                                                    <option value="">{tModals('userIdentity.notSet')}</option>
                                                    {MAIN_MESSENGERS.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}
                                                </select>
                                                <p className="text-xs text-gray-400 mt-0.5">{tModals('userIdentity.mainMessengerHint')}</p>
                                            </div>
                                            <div>
                                                <label className="text-gray-500 font-medium text-xs uppercase tracking-wide">{tModals('userIdentity.preferences')} <span className="text-gray-400 font-normal">{tModals('userIdentity.preferencesHint')}</span></label>
                                                <textarea
                                                    value={userIdentityDraft.preferences}
                                                    onChange={(e) => {
                                                        setUserIdentityDraft({ ...userIdentityDraft, preferences: e.target.value });
                                                        e.target.style.height = 'auto';
                                                        e.target.style.height = e.target.scrollHeight + 'px';
                                                    }}
                                                    ref={(el) => { if (el) { el.style.height = 'auto'; el.style.height = el.scrollHeight + 'px'; } }}
                                                    className="mt-1 w-full px-3 py-2 border border-gray-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-amber-500 focus:border-transparent text-sm font-mono resize-none overflow-hidden"
                                                    style={{ minHeight: '2.5rem' }}
                                                    placeholder="always address me as 'du'&#10;I prefer dark mode"
                                                />
                                            </div>
                                            <div>
                                                <label className="text-gray-500 font-medium text-xs uppercase tracking-wide">{tModals('userIdentity.dos')} <span className="text-gray-400 font-normal">{tModals('userIdentity.preferencesHint')}</span></label>
                                                <textarea
                                                    value={userIdentityDraft.dos}
                                                    onChange={(e) => {
                                                        setUserIdentityDraft({ ...userIdentityDraft, dos: e.target.value });
                                                        e.target.style.height = 'auto';
                                                        e.target.style.height = e.target.scrollHeight + 'px';
                                                    }}
                                                    ref={(el) => { if (el) { el.style.height = 'auto'; el.style.height = el.scrollHeight + 'px'; } }}
                                                    className="mt-1 w-full px-3 py-2 border border-gray-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-amber-500 focus:border-transparent text-sm font-mono resize-none overflow-hidden"
                                                    style={{ minHeight: '2.5rem' }}
                                                    placeholder="Use German for responses&#10;Be concise"
                                                />
                                            </div>
                                            <div>
                                                <label className="text-gray-500 font-medium text-xs uppercase tracking-wide">{tModals('userIdentity.donts')} <span className="text-gray-400 font-normal">{tModals('userIdentity.preferencesHint')}</span></label>
                                                <textarea
                                                    value={userIdentityDraft.donts}
                                                    onChange={(e) => {
                                                        setUserIdentityDraft({ ...userIdentityDraft, donts: e.target.value });
                                                        e.target.style.height = 'auto';
                                                        e.target.style.height = e.target.scrollHeight + 'px';
                                                    }}
                                                    ref={(el) => { if (el) { el.style.height = 'auto'; el.style.height = el.scrollHeight + 'px'; } }}
                                                    className="mt-1 w-full px-3 py-2 border border-gray-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-amber-500 focus:border-transparent text-sm font-mono resize-none overflow-hidden"
                                                    style={{ minHeight: '2.5rem' }}
                                                    placeholder="Don't use formal address&#10;Don't add emojis"
                                                />
                                            </div>
                                            <div>
                                                <label className="flex items-center gap-2 text-gray-500 font-medium text-xs uppercase tracking-wide">
                                                    <input type="checkbox" checked={userIdentityDraft.quiet_hours_enabled}
                                                        onChange={(e) => setUserIdentityDraft({
                                                            ...userIdentityDraft,
                                                            quiet_hours_enabled: e.target.checked,
                                                            // Pre-fill sensible 24h defaults when enabling with empty fields.
                                                            quiet_hours_start: e.target.checked && !userIdentityDraft.quiet_hours_start ? '23:00' : userIdentityDraft.quiet_hours_start,
                                                            quiet_hours_end: e.target.checked && !userIdentityDraft.quiet_hours_end ? '07:00' : userIdentityDraft.quiet_hours_end,
                                                        })}
                                                        className="rounded border-gray-300 text-amber-500 focus:ring-amber-500" />
                                                    {tModals('userIdentity.quietHours')}
                                                </label>
                                                <p className="text-gray-400 font-normal text-xs mt-1">{tModals('userIdentity.quietHoursHint')}</p>
                                                {userIdentityDraft.quiet_hours_enabled && (
                                                    <div className="flex items-center gap-4 mt-2">
                                                        {/* 24h HH:MM text fields — native <input type="time"> shows AM/PM per browser
                                                            locale and ignores our time_format; a text field is deterministically 24h. */}
                                                        <label className="text-xs text-gray-500 flex items-center gap-2">{tModals('userIdentity.quietHoursStart')}
                                                            <input type="text" inputMode="numeric" maxLength={5} placeholder="HH:MM" value={userIdentityDraft.quiet_hours_start}
                                                                onChange={(e) => setUserIdentityDraft({ ...userIdentityDraft, quiet_hours_start: e.target.value })}
                                                                className={`w-20 px-2 py-1 border rounded-lg text-sm font-mono text-center focus:outline-none focus:ring-2 ${userIdentityDraft.quiet_hours_start && !/^([01]\d|2[0-3]):[0-5]\d$/.test(userIdentityDraft.quiet_hours_start) ? 'border-red-400 focus:ring-red-400' : 'border-gray-300 focus:ring-amber-500'}`} />
                                                        </label>
                                                        <label className="text-xs text-gray-500 flex items-center gap-2">{tModals('userIdentity.quietHoursEnd')}
                                                            <input type="text" inputMode="numeric" maxLength={5} placeholder="HH:MM" value={userIdentityDraft.quiet_hours_end}
                                                                onChange={(e) => setUserIdentityDraft({ ...userIdentityDraft, quiet_hours_end: e.target.value })}
                                                                className={`w-20 px-2 py-1 border rounded-lg text-sm font-mono text-center focus:outline-none focus:ring-2 ${userIdentityDraft.quiet_hours_end && !/^([01]\d|2[0-3]):[0-5]\d$/.test(userIdentityDraft.quiet_hours_end) ? 'border-red-400 focus:ring-red-400' : 'border-gray-300 focus:ring-amber-500'}`} />
                                                        </label>
                                                        {/* Show the user's configured time format so they know which scale they're entering. */}
                                                        <span className="text-[11px] text-gray-400 self-center px-1.5 py-0.5 bg-gray-100 rounded">{((personaData?.user_identity as { time_format?: string })?.time_format === '12h') ? '12h' : '24h'}</span>
                                                    </div>
                                                )}
                                            </div>
                                        </div>
                                    ) : (
                                        /* View Mode - Display values */
                                        <div className="space-y-3 text-sm">
                                            <div className="bg-white rounded-lg p-3 border border-gray-100">
                                                <span className="text-gray-500 font-medium text-xs uppercase tracking-wide">{tModals('userIdentity.name')}</span>
                                                <p className="text-gray-900 mt-1">{personaData.user_identity.name || '—'}</p>
                                            </div>
                                            <div className="bg-white rounded-lg p-3 border border-gray-100">
                                                <span className="text-gray-500 font-medium text-xs uppercase tracking-wide">{tModals('userIdentity.language')}</span>
                                                <p className="text-gray-900 mt-1">{personaData.user_identity.preferred_language || '—'}</p>
                                            </div>
                                            <div className="bg-white rounded-lg p-3 border border-gray-100">
                                                <span className="text-gray-500 font-medium text-xs uppercase tracking-wide">{tModals('userIdentity.location')}</span>
                                                <p className="text-gray-900 mt-1">
                                                    {[personaData.user_identity.city, personaData.user_identity.country].filter(Boolean).join(', ') || '—'}
                                                </p>
                                            </div>
                                            <div className="bg-white rounded-lg p-3 border border-gray-100">
                                                <span className="text-gray-500 font-medium text-xs uppercase tracking-wide">{tModals('userIdentity.mainMessenger')}</span>
                                                <p className="text-gray-900 mt-1">{personaData.user_identity.main_messenger ? String(personaData.user_identity.main_messenger).charAt(0).toUpperCase() + String(personaData.user_identity.main_messenger).slice(1) : '—'}</p>
                                            </div>
                                            <div className="bg-white rounded-lg p-3 border border-gray-100">
                                                <span className="text-gray-500 font-medium text-xs uppercase tracking-wide">{tModals('userIdentity.preferences')}</span>
                                                {(personaData.user_identity.preferences?.length ?? 0) > 0 ? (
                                                    <ul className="mt-1 space-y-1">
                                                        {personaData.user_identity.preferences.map((p: string, i: number) => (
                                                            <li key={i} className="text-gray-900 flex items-start gap-2">
                                                                <span className="text-amber-500 mt-0.5">•</span>
                                                                <span>{p}</span>
                                                            </li>
                                                        ))}
                                                    </ul>
                                                ) : (
                                                    <p className="text-gray-400 mt-1">—</p>
                                                )}
                                            </div>
                                            <div className="bg-white rounded-lg p-3 border border-gray-100">
                                                <span className="text-gray-500 font-medium text-xs uppercase tracking-wide">{tModals('userIdentity.dos')}</span>
                                                {(personaData.user_identity.dos?.length ?? 0) > 0 ? (
                                                    <ul className="mt-1 space-y-1">
                                                        {personaData.user_identity.dos.map((d: string, i: number) => (
                                                            <li key={i} className="text-gray-900 flex items-start gap-2">
                                                                <span className="text-green-500 mt-0.5">✓</span>
                                                                <span>{d}</span>
                                                            </li>
                                                        ))}
                                                    </ul>
                                                ) : (
                                                    <p className="text-gray-400 mt-1">—</p>
                                                )}
                                            </div>
                                            <div className="bg-white rounded-lg p-3 border border-gray-100">
                                                <span className="text-gray-500 font-medium text-xs uppercase tracking-wide">{tModals('userIdentity.donts')}</span>
                                                {(personaData.user_identity.donts?.length ?? 0) > 0 ? (
                                                    <ul className="mt-1 space-y-1">
                                                        {personaData.user_identity.donts.map((d: string, i: number) => (
                                                            <li key={i} className="text-gray-900 flex items-start gap-2">
                                                                <span className="text-red-500 mt-0.5">✗</span>
                                                                <span>{d}</span>
                                                            </li>
                                                        ))}
                                                    </ul>
                                                ) : (
                                                    <p className="text-gray-400 mt-1">—</p>
                                                )}
                                            </div>
                                            <div className="bg-white rounded-lg p-3 border border-gray-100">
                                                <span className="text-gray-500 font-medium text-xs uppercase tracking-wide">{tModals('userIdentity.quietHours')}</span>
                                                <p className="text-gray-900 mt-1">{(personaData.user_identity as { quiet_hours_enabled?: boolean }).quiet_hours_enabled ? `${(personaData.user_identity as { quiet_hours_start?: string }).quiet_hours_start || '23:00'} – ${(personaData.user_identity as { quiet_hours_end?: string }).quiet_hours_end || '07:00'}` : tModals('userIdentity.quietHoursOff')}</p>
                                            </div>
                                        </div>
                                    )
                                ) : (
                                    <p className="text-gray-500 text-sm">{tModals('userIdentity.noDataYet')}</p>
                                )}
                            </div>
                            {/* Right: Timeline (change_log) - narrow, scrollable when there are many entries */}
                            <div className="w-80 shrink-0 min-h-0 flex flex-col border-l border-gray-100 max-md:w-full max-md:border-l-0 max-md:border-t max-md:max-h-[40vh]">
                                <h3 className="text-sm font-semibold text-gray-700 mb-3 shrink-0 p-4 pb-0">{tModals('userIdentity.timeline')}</h3>
                                {personaData?.user_identity?.change_log?.length > 0 ? (
                                    <div ref={timelineRef} className="flex-1 min-h-0 overflow-y-auto p-4 pt-3">
                                        <div className="relative">
                                            <div className="absolute left-3 top-2 bottom-2 w-0.5 bg-gradient-to-b from-amber-200 via-amber-300 to-amber-200" />
                                            <ul className="space-y-0">
                                                {[...(personaData?.user_identity?.change_log ?? []) as Array<{ at: string; action: string; source?: string }>].reverse().map((entry, i) => {
                                                    const isManual = entry.source === 'settings_ui';
                                                    const isNewEntry = i < newTimelineEntryCount;
                                                    return (
                                                        <li
                                                            key={i}
                                                            className={`relative flex gap-3 pb-4 last:pb-0 transition-all duration-500 ${
                                                                isNewEntry ? 'animate-pulse bg-blue-50/50 -mx-2 px-2 rounded-lg' : ''
                                                            }`}
                                                        >
                                                            <div className={`relative z-10 w-6 h-6 rounded-full shrink-0 mt-0.5 flex items-center justify-center transition-transform duration-300 ${
                                                                isNewEntry ? 'scale-110' : ''
                                                            } ${
                                                                isManual
                                                                    ? 'bg-blue-100 border-2 border-blue-400'
                                                                    : 'bg-amber-200 border-2 border-amber-500'
                                                            }`}>
                                                                {isManual ? (
                                                                    <svg className="w-3 h-3 text-blue-600" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                                                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M15.232 5.232l3.536 3.536m-2.036-5.036a2.5 2.5 0 113.536 3.536L6.5 21.036H3v-3.572L16.732 3.732z" />
                                                                    </svg>
                                                                ) : (
                                                                    <svg className="w-3 h-3 text-amber-600" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                                                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9.663 17h4.673M12 3v1m6.364 1.636l-.707.707M21 12h-1M4 12H3m3.343-5.657l-.707-.707m2.828 9.9a5 5 0 117.072 0l-.548.547A3.374 3.374 0 0014 18.469V19a2 2 0 11-4 0v-.531c0-.895-.356-1.754-.988-2.386l-.548-.547z" />
                                                                    </svg>
                                                                )}
                                                            </div>
                                                            <div className="flex-1 min-w-0">
                                                                <div className="flex items-center gap-2">
                                                                    <p className="text-xs text-gray-500 font-mono">{typeof entry.at === 'string' ? new Date(entry.at).toLocaleString() : entry.at}</p>
                                                                    {isManual && (
                                                                        <span className="text-[10px] px-1.5 py-0.5 bg-blue-100 text-blue-700 rounded-full">{tModals('userIdentity.manual')}</span>
                                                                    )}
                                                                    {isNewEntry && (
                                                                        <span className="text-[10px] px-1.5 py-0.5 bg-green-100 text-green-700 rounded-full animate-bounce">{tModals('userIdentity.new')}</span>
                                                                    )}
                                                                </div>
                                                                <p className="text-sm text-gray-900 font-medium mt-0.5">{entry.action || 'update'}</p>
                                                            </div>
                                                        </li>
                                                    );
                                                })}
                                            </ul>
                                        </div>
                                    </div>
                                ) : (
                                    <div className="flex-1 min-h-0 overflow-y-auto p-4 pt-0">
                                        <p className="text-gray-500 text-sm">{tModals('userIdentity.noUpdatesYet')}</p>
                                    </div>
                                )}
                            </div>
                        </div>
                    </div>
                </div>
            )}

            {/* Add User Modal */}
            {showAddUserModal && (
                <div className="fixed inset-0 z-[70] flex items-center justify-center p-4 max-md:p-0" onClick={() => setShowAddUserModal(false)}>
                    <div className="absolute inset-0 bg-black/40 backdrop-blur-sm" />
                    <div
                        className="relative bg-white w-full max-w-3xl rounded-2xl shadow-2xl border border-gray-200 flex flex-col animate-in fade-in zoom-in-95 duration-200 max-h-[90vh] overflow-hidden max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0"
                        onClick={(e) => e.stopPropagation()}
                    >
                        {/* Header */}
                        <div className="flex items-center justify-between p-6 border-b border-gray-200 bg-gray-50">
                            <div className="flex items-center gap-3">
                                <div className="w-10 h-10 rounded-xl bg-gray-900 dark:bg-[#2e2e2e] flex items-center justify-center">
                                    <Users className="w-5 h-5 text-white" />
                                </div>
                                <div>
                                    <h2 className="text-xl font-bold text-gray-900">{tModals('addUser.title')}</h2>
                                    <p className="text-sm text-gray-500">{tModals('addUser.subtitle')}</p>
                                </div>
                            </div>
                            <button onClick={() => setShowAddUserModal(false)} className="p-2 hover:bg-gray-200 rounded-lg transition-colors">
                                <X className="w-5 h-5 text-gray-500" />
                            </button>
                        </div>

                        {/* Content */}
                        <div className="p-6 space-y-6 overflow-y-auto">
                            {/* Basic Info */}
                            <div className="grid grid-cols-2 gap-4 max-md:grid-cols-1">
                                <Input
                                    label={tModals('addUser.usernameRequired')}
                                    value={newUser.username}
                                    onChange={(v) => setNewUser({...newUser, username: v})}
                                    placeholder="johndoe"
                                />
                                <Input
                                    label={tModals('addUser.emailRequired')}
                                    value={newUser.email}
                                    onChange={(v) => setNewUser({...newUser, email: v})}
                                    placeholder="john@example.com"
                                />
                                <Select
                                    label={tModals('addUser.roleRequired')}
                                    value={newUser.role}
                                    onChange={(v) => setNewUser({...newUser, role: v})}
                                    options={[
                                        { value: 'User', label: tModals('addUser.roleUser') },
                                        { value: 'Admin', label: tModals('addUser.roleAdmin') },
                                        { value: 'Guest', label: tModals('addUser.roleGuest') }
                                    ]}
                                />
                                <div className="flex flex-col gap-1.5 w-full">
                                    <label className="text-sm font-medium text-gray-700 ml-1">{tModals('addUser.initialPassword')}</label>
                                    <div className="relative">
                                        <input
                                            type={showNewUserPassword ? 'text' : 'password'}
                                            value={newUser.password}
                                            onChange={(e) => setNewUser({...newUser, password: e.target.value})}
                                            placeholder={tModals('addUser.autoGenerated')}
                                            className="px-4 pr-11 h-10 w-full bg-white border border-gray-200 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-gray-500 transition-all placeholder:text-gray-400"
                                        />
                                        <button
                                            type="button"
                                            onClick={() => setShowNewUserPassword(!showNewUserPassword)}
                                            className="absolute right-2 top-1/2 -translate-y-1/2 p-1.5 text-gray-500 hover:text-gray-700 rounded hover:bg-gray-100 transition-colors"
                                            title={showNewUserPassword ? tModals('addUser.hidePassword') : tModals('addUser.showPassword')}
                                            aria-label={showNewUserPassword ? tModals('addUser.hidePassword') : tModals('addUser.showPassword')}
                                        >
                                            {showNewUserPassword ? <EyeOff size={18} /> : <Eye size={18} />}
                                        </button>
                                    </div>
                                    <p className="text-xs text-gray-400 ml-1">{tModals('addUser.passwordRule', { n: MIN_PASSWORD_LEN })}</p>
                                </div>
                            </div>

                            <AccessPresetSection
                                role={newUser.role}
                                tools={pickerTools}
                                workflows={workflows}
                                universe={toolUniverse.state}
                                onRetryUniverse={toolUniverse.retry}
                                preset={accessPreset}
                                storedTools={newUser.tools}
                                storedWorkflows={newUser.workflows}
                                onPresetChange={setAccessPreset}
                                onToolsChange={(t) => setNewUser(prev => ({ ...prev, tools: t }))}
                                onWorkflowsChange={(w) => setNewUser(prev => ({ ...prev, workflows: w }))}
                            />

                            {/* Memory Database Toggle */}
                            <div className="flex items-center gap-4 p-4 bg-white border border-gray-200 rounded-xl shadow-sm">
                                <div className="w-10 h-10 rounded-xl bg-gray-100 flex items-center justify-center">
                                    <Database size={20} className="text-gray-600" />
                                </div>
                                <div className="flex-1">
                                    <div className="text-sm font-medium text-gray-900">{tModals('addUser.enableMemory')}</div>
                                    <div className="text-xs text-gray-500">
                                        {newUser.createDb
                                            ? tModals('addUser.enableMemoryOn')
                                            : tModals('addUser.enableMemoryOff')}
                                    </div>
                                </div>
                                <button
                                    type="button"
                                    onClick={() => setNewUser({...newUser, createDb: !newUser.createDb})}
                                    className={cn(
                                        "relative w-11 h-6 rounded-full transition-colors",
                                        newUser.createDb ? "bg-gray-800 dark:bg-[#d9d9d9]" : "bg-gray-300 dark:bg-[#333333]"
                                    )}
                                >
                                    <div className={cn(
                                        "absolute top-1 w-4 h-4 rounded-full bg-white shadow transition-transform",
                                        newUser.createDb ? "translate-x-6 dark:bg-[#1a1a1a]" : "translate-x-1 dark:bg-[#e8e8e8]"
                                    )} />
                                </button>
                            </div>
                        </div>

                        {/* Footer */}
                        <div className="flex items-center justify-between p-6 border-t border-gray-200 bg-gray-50">
                            <button
                                onClick={() => setShowAddUserModal(false)}
                                className="text-gray-600 hover:bg-gray-200 px-4 py-2 rounded-lg transition-colors"
                            >
                                {tCommon('cancel')}
                            </button>
                            <button onClick={handleCreateUser} disabled={presetSaveBlocked(accessPreset, toolUniverse.state)} className="bg-gray-900 dark:bg-[#e6e6e6] hover:bg-gray-800 dark:hover:bg-[#f5f5f5] text-white dark:text-[#181818] px-6 py-2 rounded-lg font-medium flex items-center gap-2 transition-colors disabled:opacity-50 disabled:cursor-not-allowed">
                                <Plus size={18} />
                                {tModals('addUser.createUser')}
                            </button>
                        </div>
                    </div>
                </div>
            )}

            {/* Edit User Modal */}
            {editingUser && (
                <div className="fixed inset-0 z-[70] flex items-center justify-center p-4 max-md:p-0" onClick={() => setEditingUser(null)}>
                    <div className="absolute inset-0 bg-black/40 backdrop-blur-sm" />
                    <div
                        className="relative bg-white w-full max-w-3xl max-h-[90vh] rounded-2xl shadow-2xl border border-gray-200 flex flex-col overflow-hidden animate-in fade-in zoom-in-95 duration-200 max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0"
                        onClick={(e) => e.stopPropagation()}
                    >
                        <div className="flex items-center justify-between p-6 border-b border-gray-100 bg-gray-50/50 rounded-t-2xl shrink-0">
                            <div className="flex items-center gap-3">
                                <div className="w-10 h-10 rounded-full bg-blue-100 flex items-center justify-center text-blue-600 font-bold border border-blue-200">
                                    {editingUser.username[0].toUpperCase()}
                                </div>
                                <div>
                                    <h2 className="text-xl font-bold text-gray-900">{tModals('editUser.title')}</h2>
                                    <p className="text-sm text-gray-500">{editingUser.username}</p>
                                </div>
                            </div>
                            <button onClick={() => setEditingUser(null)} className="p-2 text-gray-400 hover:text-gray-600 rounded-lg hover:bg-gray-100 transition-colors">
                                <X size={20} />
                            </button>
                        </div>
                        
                        <div className="flex-1 overflow-y-auto p-6 space-y-6">
                            <div className="space-y-4">
                                <div className="grid grid-cols-2 gap-4 max-md:grid-cols-1">
                                    <Input
                                        label={tLocalNet('username')}
                                        value={editingUser.username}
                                        onChange={(v) => setEditingUser({...editingUser, username: v})}
                                    />
                                    {editingUser.id === currentUser?.id ? (
                                        <div>
                                            <label className="block text-sm font-medium text-gray-600 mb-2">{tLocalNet('role')}</label>
                                            <div className="px-4 py-2.5 border border-gray-200 rounded-xl bg-gray-50 text-sm text-gray-500" title={tModals('editUser.selfEditHint')}>
                                                {editingUser.role} - {tModals('editUser.selfRoleLocked')}
                                            </div>
                                        </div>
                                    ) : (
                                        <Select
                                            label={tLocalNet('role')}
                                            value={editingUser.role}
                                            onChange={(v) => setEditingUser({...editingUser, role: v})}
                                            options={[
                                                { value: 'User', label: tModals('addUser.roleUser') },
                                                { value: 'Admin', label: tModals('addUser.roleAdmin') },
                                                { value: 'Guest', label: tModals('addUser.roleGuest') }
                                            ]}
                                        />
                                    )}
                                </div>
                                <Input
                                    label="E-Mail"
                                    value={editingUser.email}
                                    onChange={(v) => setEditingUser({...editingUser, email: v})}
                                />
                            </div>

                            <Section title={tModals('addUser.access')}>
                                <div className="space-y-4">
                                    <AccessPresetSection
                                        role={editingUser.role}
                                        tools={pickerTools}
                                        workflows={workflows}
                                        universe={toolUniverse.state}
                                        onRetryUniverse={toolUniverse.retry}
                                        preset={editAccessPreset}
                                        storedTools={editingUser.tools || []}
                                        storedWorkflows={editingUser.workflows || []}
                                        onPresetChange={setEditAccessPreset}
                                        onToolsChange={(t) => setEditingUser({ ...editingUser, tools: t })}
                                        onWorkflowsChange={(w) => setEditingUser({ ...editingUser, workflows: w })}
                                    />
                                    <Switch
                                        label={tModals('editUser.confirmationBypass')}
                                        description={tModals('editUser.confirmationBypassDesc')}
                                        checked={editingUser.confirmation_bypass ?? false}
                                        onChange={(v: boolean) => setEditingUser({ ...editingUser, confirmation_bypass: v })}
                                    />
                                    <StandingGrantsSection endpoint={`/api/users/${editingUser.id}/grants`} own={false} />
                                </div>
                            </Section>

                            <Section title={tModals('editUser.securityAccess')}>
                                <div className="space-y-3">
                                    <div className={`flex items-center justify-between p-3 border border-gray-200 rounded-lg hover:border-gray-300 transition-colors ${pwResetTemp ? 'flex-wrap gap-y-2' : ''}`}>
                                        <div className={`flex items-center gap-3 min-w-0 ${pwResetTemp ? 'flex-1 basis-36' : ''}`}>
                                            <div className="p-2 bg-yellow-50 text-yellow-600 rounded-lg">
                                                <Lock size={16} />
                                            </div>
                                            <div className="min-w-0">
                                                <span className="text-sm font-medium text-gray-700">{tModals('editUser.password')}</span>
                                                {editingUser.must_change_password && (
                                                    <p className="text-xs text-gray-500 mt-0.5">{tModals('editUser.passwordChangeDue')}</p>
                                                )}
                                            </div>
                                        </div>
                                        {pwResetTemp ? (
                                            <span className="shrink-0 whitespace-nowrap ml-auto text-xs font-mono text-gray-800 bg-gray-100 px-2 py-1 rounded select-all" title={tModals('editUser.tempPasswordHint')}>{pwResetTemp}</span>
                                        ) : (
                                            <button onClick={handleResetPassword} className="text-xs font-medium text-blue-600 hover:text-blue-700 hover:underline">{tCommon('reset')}</button>
                                        )}
                                    </div>

                                    <div className="flex items-center justify-between p-3 border border-gray-200 rounded-lg hover:border-gray-300 transition-colors">
                                        <div className="flex items-center gap-3">
                                            <div className="p-2 bg-purple-50 text-purple-600 rounded-lg">
                                                <Shield size={16} />
                                            </div>
                                            <span className="text-sm font-medium text-gray-700">{tModals('editUser.twoFaStatus')}</span>
                                        </div>
                                        {twoFaResetDone ? (
                                            <span className="text-xs text-green-600">{tModals('editUser.twoFaResetDone')}</span>
                                        ) : (
                                            <button onClick={handleReset2fa} className="text-xs font-medium text-blue-600 hover:text-blue-700 hover:underline">{tModals('editUser.resetTwoFa')}</button>
                                        )}
                                    </div>

                                    <div className="flex items-center justify-between p-3 border border-gray-200 rounded-lg hover:border-gray-300 transition-colors">
                                        <div className="flex items-center gap-3">
                                            <div className="p-2 bg-gray-100 text-gray-600 rounded-lg">
                                                <LogOut size={16} />
                                            </div>
                                            <span className="text-sm font-medium text-gray-700">{tModals('editUser.sessions')}</span>
                                        </div>
                                        {signedOutCount !== null ? (
                                            <span className="text-xs text-green-600">{tModals('editUser.signedOutEverywhere', { count: signedOutCount })}</span>
                                        ) : (
                                            <button onClick={handleSignOutEverywhere} className="text-xs font-medium text-blue-600 hover:text-blue-700 hover:underline">{tModals('editUser.signOutEverywhere')}</button>
                                        )}
                                    </div>

                                    <div className="flex items-center justify-between p-3 border border-gray-200 rounded-lg hover:border-gray-300 transition-colors">
                                        <div className="flex items-center gap-3">
                                            <div className={cn("p-2 rounded-lg transition-colors", editingUser.accountActive !== false ? "bg-green-50 text-green-600" : "bg-red-50 text-red-600")}>
                                                {editingUser.accountActive !== false ? <CheckCircle size={16} /> : <XCircle size={16} />}
                                            </div>
                                            <div>
                                                <div className="flex items-center gap-2">
                                                    <span className="text-sm font-medium text-gray-700">{tModals('editUser.accountStatus')}</span>
                                                    <span className={cn("text-xs font-semibold px-2 py-0.5 rounded-full",
                                                        editingUser.accountActive !== false
                                                            ? "bg-green-50 text-green-700 border border-green-200"
                                                            : "bg-red-50 text-red-700 border border-red-200")}>
                                                        {editingUser.accountActive !== false ? tModals('editUser.accountActive') : tModals('editUser.accountDeactivated')}
                                                    </span>
                                                </div>
                                                <p className="text-xs text-gray-400 mt-0.5 max-w-md">
                                                    {editingUser.id === currentUser?.id
                                                        ? tModals('editUser.selfEditHint')
                                                        : (editingUser.accountActive !== false
                                                            ? tModals('editUser.accountActiveDesc')
                                                            : tModals('editUser.accountDeactivatedDesc'))}
                                                </p>
                                            </div>
                                        </div>
                                        {editingUser.id !== currentUser?.id && (
                                            <Switch 
                                                label="" 
                                                checked={editingUser.accountActive !== false} 
                                                onChange={(v) => setEditingUser({...editingUser, accountActive: v})} 
                                            />
                                        )}
                                    </div>
                                </div>
                            </Section>
                        </div>

                        <div className="flex items-center justify-between p-6 border-t border-gray-100 bg-gray-50/50 rounded-b-2xl shrink-0">
                            <button onClick={() => setDeletingUser(editingUser)} disabled={editingUser.id === currentUser?.id} title={editingUser.id === currentUser?.id ? tAccountEnd('errOwn') : undefined} className="px-4 py-2 text-red-600 hover:bg-red-50 font-medium rounded-lg transition-colors flex items-center gap-2 disabled:opacity-40 disabled:cursor-not-allowed">
                                <Trash2 size={16} /> {tModals('editUser.deleteUser')}
                            </button>
                            <div className="flex gap-3">
                                <button onClick={() => setEditingUser(null)} className="px-4 py-2 text-gray-600 hover:bg-gray-200 font-medium rounded-lg transition-colors">
                                    {tCommon('cancel')}
                                </button>
                                <button onClick={handleUpdateUser} disabled={presetSaveBlocked(editAccessPreset, toolUniverse.state)} className="px-6 py-2 rounded-lg font-medium bg-gray-900 dark:bg-[#e6e6e6] text-white dark:text-[#181818] hover:bg-black dark:hover:bg-[#f5f5f5] shadow-sm hover:shadow dark:shadow-none transition-all flex items-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed">
                                    <Save size={16} /> {tCommon('saveChanges')}
                                </button>
                            </div>
                        </div>
                    </div>
                </div>
            )}

            {deletingUser && (
                <DeleteUserDialog key={deletingUser.id} user={deletingUser}
                    onClose={() => setDeletingUser(null)} onChanged={accountsChanged} />
            )}
            <SilentKeyringDialog refusal={silentKeyring} onClose={() => setSilentKeyring(null)}
                onRemoved={() => setEndedVersion(v => v + 1)} />

            {/* The generated password, shown once. Deliberately a blocking dialog rather than a
                toast: it cannot be retrieved again, only replaced by a password reset. */}
            {createdUserCreds && (
                <div className="fixed inset-0 z-[90] flex items-center justify-center p-4">
                    <div className="absolute inset-0 bg-black/40 backdrop-blur-sm" />
                    <div className="relative bg-white w-full max-w-md rounded-2xl shadow-2xl border border-gray-200 p-6 space-y-4 animate-in fade-in zoom-in-95 duration-200">
                        <div className="flex items-center gap-3">
                            <div className="p-2 bg-green-50 text-green-600 rounded-lg"><CheckCircle size={18} /></div>
                            <h3 className="text-lg font-semibold text-gray-900">{tModals('addUser.createdTitle')}</h3>
                        </div>
                        <p className="text-sm text-gray-500">{tModals('addUser.createdHint')}</p>
                        <div className="space-y-2">
                            <div className="flex items-center justify-between p-3 bg-gray-50 border border-gray-200 rounded-xl">
                                <span className="text-xs uppercase tracking-wide font-semibold text-gray-500">{tLocalNet('username')}</span>
                                <span className="text-sm font-mono text-gray-800 select-all">{createdUserCreds.username}</span>
                            </div>
                            <div className="flex items-center justify-between p-3 bg-gray-50 border border-gray-200 rounded-xl">
                                <span className="text-xs uppercase tracking-wide font-semibold text-gray-500">{tModals('editUser.password')}</span>
                                <span className="text-sm font-mono text-gray-800 select-all">{createdUserCreds.password}</span>
                            </div>
                        </div>
                        <div className="flex justify-end gap-2 pt-1">
                            <button
                                onClick={() => { copyText(createdUserCreds.password); }}
                                className="px-4 py-2 text-sm font-medium text-gray-600 hover:bg-gray-100 rounded-lg transition-colors"
                            >
                                {tCommon('copy')}
                            </button>
                            <button
                                onClick={() => setCreatedUserCreds(null)}
                                className="px-5 py-2 text-sm font-medium rounded-lg bg-gray-900 dark:bg-[#e6e6e6] text-white dark:text-[#181818] hover:bg-black dark:hover:bg-[#f5f5f5] transition-colors"
                            >
                                {tModals('addUser.createdDone')}
                            </button>
                        </div>
                    </div>
                </div>
            )}

            {/* User Detail Modal */}
            {selectedUser && (
                <div className="fixed inset-0 z-[80] flex items-center justify-center p-4 max-md:p-0" onClick={() => setSelectedUser(null)}>
                    <div className="absolute inset-0 bg-black/40 backdrop-blur-sm" />
                    <div
                        className="relative bg-white w-full max-w-2xl max-h-[90vh] rounded-2xl shadow-2xl border border-gray-200 flex flex-col animate-in fade-in zoom-in-95 duration-200 overflow-hidden max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0"
                        onClick={(e) => e.stopPropagation()}
                    >
                        {/* Header */}
                        <div className="h-20 border-b border-gray-100 flex items-center justify-between px-8 shrink-0 bg-gray-50/50">
                            <div className="flex items-center gap-4">
                                <div className="w-12 h-12 rounded-full bg-blue-100 text-blue-600 flex items-center justify-center text-xl font-bold">
                                    {selectedUser.username[0].toUpperCase()}
                                </div>
                                <div>
                                    <h2 className="text-xl font-bold text-gray-900">{selectedUser.username}</h2>
                                    <div className="flex items-center gap-2 mt-0.5">
                                        <span className="px-2 py-0.5 bg-gray-200 text-gray-700 text-[10px] font-bold uppercase tracking-wider rounded">
                                            {selectedUser.role}
                                        </span>
                                        {/* Two badges because they are two truths: the ACCOUNT flag (may this
                                            person sign in) and PRESENCE (are they connected right now). One
                                            badge read `status` - presence - under the label "Active Account",
                                            so every offline user looked deactivated. */}
                                        <span className={cn("text-xs font-medium px-2 py-0.5 rounded-full border",
                                            selectedUser.accountActive !== false
                                                ? "bg-green-50 text-green-700 border-green-200"
                                                : "bg-red-50 text-red-700 border-red-200")}>
                                            {selectedUser.accountActive !== false ? tModals('userDetail.activeAccount') : tModals('editUser.accountDeactivated')}
                                        </span>
                                        <span className={cn("text-xs flex items-center gap-1", selectedUser.status === 'active' ? "text-green-600" : "text-gray-400")}>
                                            <div className={cn("w-1.5 h-1.5 rounded-full", selectedUser.status === 'active' ? "bg-green-500" : "bg-gray-400")} />
                                            {selectedUser.status === 'active' ? tCommon('online') : tCommon('offline')}
                                        </span>
                                    </div>
                                </div>
                            </div>
                            <button onClick={() => setSelectedUser(null)} className="p-2 text-gray-400 hover:text-gray-600 rounded-full hover:bg-gray-200 transition-colors">
                                <X size={24} />
                            </button>
                        </div>
                        
                        {/* Content */}
                        <div className="flex-1 overflow-y-auto p-8 space-y-8">
                            
                            {/* Stats Grid */}
                            <div className="grid grid-cols-3 gap-4">
                                <div className="p-4 bg-gray-50 rounded-xl border border-gray-100">
                                    <div className="text-xs text-gray-500 uppercase tracking-wide font-semibold mb-1">{tModals('userDetail.lastActive')}</div>
                                    <div className="text-lg font-mono font-medium text-gray-900">{selectedUser.lastActive}</div>
                                </div>
                                <div className="p-4 bg-gray-50 rounded-xl border border-gray-100">
                                    <div className="text-xs text-gray-500 uppercase tracking-wide font-semibold mb-1">{tModals('userDetail.accessLevel')}</div>
                                    <div className="text-lg font-medium text-gray-900 capitalize">{selectedUser.access}</div>
                                </div>
                                <div className="p-4 bg-gray-50 rounded-xl border border-gray-100">
                                    <div className="text-xs text-gray-500 uppercase tracking-wide font-semibold mb-1">{tModals('userDetail.memoryUsage')}</div>
                                    <div className="text-lg font-mono font-medium text-gray-900">24.5 MB</div>
                                </div>
                            </div>

                            {/* Permissions */}
                            <div className="space-y-6">
                                <div>
                                    <h4 className="text-sm font-bold text-gray-900 mb-3 flex items-center gap-2">
                                        <Cpu size={16} /> {tModals('userDetail.authorizedTools')}
                                    </h4>
                                    <div className="grid grid-cols-2 gap-2">
                                        {['Web Search', 'File System', 'Code Interpreter', 'Memory System', 'Data Analysis', 'Image Gen'].map(tool => {
                                            const isEnabled = selectedUser.tools.includes('all') || selectedUser.tools.includes(tool.toLowerCase().replace(' ', '_'));
                                            return (
                                                <div key={tool} className={cn(
                                                    "flex items-center justify-between p-3 rounded-lg border transition-all",
                                                    isEnabled ? "bg-white border-green-200 shadow-sm" : "bg-gray-50 border-gray-100 opacity-60"
                                                )}>
                                                    <span className={cn("text-sm", isEnabled ? "text-gray-900 font-medium" : "text-gray-500")}>{tool}</span>
                                                    {isEnabled && <CheckCircle size={16} className="text-green-500" />}
                                                </div>
                                            );
                                        })}
                                    </div>
                                </div>

                                <div>
                                    <h4 className="text-sm font-bold text-gray-900 mb-3 flex items-center gap-2">
                                        <Workflow size={16} /> {tModals('userDetail.activeWorkflows')}
                                    </h4>
                                    <div className="space-y-2">
                                        {['Daily Summary', 'Code Review', 'Data Sync'].map(wf => {
                                            const isEnabled = selectedUser.workflows.includes('all');
                                            return (
                                                <div key={wf} className="flex items-center justify-between p-3 bg-white border border-gray-200 rounded-lg">
                                                    <span className="text-sm text-gray-700">{wf}</span>
                                                    <Switch label="" checked={isEnabled} onChange={() => {}} />
                                                </div>
                                            );
                                        })}
                                    </div>
                                </div>
                            </div>
                        </div>

                        {/* Footer */}
                        <div className="h-20 border-t border-gray-100 flex items-center justify-end px-8 gap-4 bg-gray-50/50 shrink-0">
                            <button
                                onClick={() => setSelectedUser(null)}
                                className="px-6 py-2.5 rounded-xl font-medium text-gray-600 hover:bg-gray-200 transition-colors"
                            >
                                {tCommon('close')}
                            </button>
                            <button
                                onClick={() => {
                                    openUserEditor(selectedUser);
                                    setSelectedUser(null);
                                }}
                                className="px-6 py-2.5 rounded-xl font-medium bg-blue-600 dark:bg-[#e6e6e6] text-white dark:text-[#181818] hover:bg-blue-700 dark:hover:bg-[#f5f5f5] shadow-lg shadow-blue-200 dark:shadow-none transition-all flex items-center gap-2"
                            >
                                <Edit size={16} /> {tModals('userDetail.editUser')}
                            </button>
                        </div>
                    </div>
                </div>
            )}

            {/* Network Topology Modal */}
            {showNetworkModal && (
                <div className="fixed inset-0 z-[80] flex items-center justify-center p-4 max-md:p-0" onClick={() => setShowNetworkModal(false)}>
                    <div className="absolute inset-0 bg-black/40 backdrop-blur-sm" />
                    <div
                        className="relative bg-white w-full max-w-[90vw] h-[90vh] rounded-2xl shadow-2xl border border-gray-200 flex flex-col animate-in fade-in zoom-in-95 duration-200 overflow-hidden max-md:max-w-none max-md:h-[100dvh] max-md:rounded-none max-md:border-0"
                        onClick={(e) => e.stopPropagation()}
                    >
                        {/* Header */}
                        <div className="h-20 border-b border-gray-100 flex items-center justify-between px-8 shrink-0 bg-white z-10">
                            <div className="flex items-center gap-4">
                                <div className="w-12 h-12 rounded-xl bg-gray-100 text-gray-700 flex items-center justify-center shadow-sm">
                                    <Network size={24} />
                                </div>
                                <div>
                                    <h2 className="text-2xl font-bold text-gray-800">{tModals('networkMap.title')}</h2>
                                    <p className="text-sm text-gray-500">
                                        {tModals('networkMap.realtimeTopology')}{networkNodes.length > 1 ? ` • ${tModals('networkMap.devices', { count: networkNodes.length - 1 })}` : ` • ${tModals('networkMap.noActiveDevices')}`}
                                    </p>
                                </div>
                            </div>
                            <div className="flex items-center gap-3">
                                <div className="px-3 py-1.5 bg-green-50 text-green-700 text-xs font-medium rounded-full border border-green-100 flex items-center gap-2">
                                    <div className="w-2 h-2 rounded-full bg-green-500 animate-pulse" />
                                    {tModals('networkMap.systemOnline')}
                                </div>
                                <button onClick={() => setShowNetworkModal(false)} className="p-2 text-gray-400 hover:text-gray-600 rounded-full hover:bg-gray-100 transition-colors">
                                    <X size={24} />
                                </button>
                            </div>
                        </div>
                        
                        {/* Graph Content - Lazy loaded */}
                        <div className="flex-1 overflow-hidden bg-gray-50 relative">
                            <Suspense fallback={<ReactFlowFallback />}>
                                <ReactFlow
                                    className="vaf-netmap"
                                    nodes={networkNodes}
                                    edges={networkEdges}
                                    onNodesChange={onNetworkNodesChange}
                                    onEdgesChange={onNetworkEdgesChange}
                                    fitView
                                    fitViewOptions={{ padding: 0.3 }}
                                    minZoom={0.2}
                                    nodesDraggable={false}
                                    nodesConnectable={false}
                                    elementsSelectable={false}
                                    proOptions={{ hideAttribution: true }}
                                >
                                    <Background color="#e5e7eb" gap={20} />
                                    <Controls
                                        position="bottom-right"
                                        showInteractive={false}
                                        className="bg-white border border-gray-200 shadow-sm text-gray-500 rounded-lg overflow-hidden"
                                    />
                                </ReactFlow>
                            </Suspense>

                            {/* Legend Overlay */}
                            <div className="absolute top-6 left-6 p-4 bg-white/90 backdrop-blur rounded-xl border border-gray-200 shadow-lg space-y-3 z-10">
                                <h4 className="text-xs font-bold text-gray-500 uppercase tracking-wide">{tModals('networkMap.deviceTypes')}</h4>
                                <div className="space-y-2">
                                    <div className="flex items-center gap-2 text-sm text-gray-600">
                                        <div className="w-6 h-6 rounded bg-gray-900 dark:bg-[#2e2e2e] flex items-center justify-center text-white"><Server size={12} /></div>
                                        <span>{tModals('networkMap.vafHost')}</span>
                                    </div>
                                    <div className="flex items-center gap-2 text-sm text-gray-600">
                                        <div className="w-6 h-6 rounded bg-green-100 text-green-600 flex items-center justify-center border border-green-200"><Monitor size={12} /></div>
                                        <span>{tModals('networkMap.desktop')}</span>
                                    </div>
                                    <div className="flex items-center gap-2 text-sm text-gray-600">
                                        <div className="w-6 h-6 rounded bg-purple-100 text-purple-600 flex items-center justify-center border border-purple-200"><Laptop size={12} /></div>
                                        <span>{tModals('networkMap.laptop')}</span>
                                    </div>
                                    <div className="flex items-center gap-2 text-sm text-gray-600">
                                        <div className="w-6 h-6 rounded bg-pink-100 text-pink-600 flex items-center justify-center border border-pink-200"><Smartphone size={12} /></div>
                                        <span>{tModals('networkMap.mobile')}</span>
                                    </div>
                                </div>
                            </div>
                        </div>
                    </div>
                </div>
            )}

            {/* Network Security Warning Modal */}
            {showNetworkWarning && (
                <div className="fixed inset-0 z-[80] flex items-center justify-center p-4">
                    <div className="absolute inset-0 bg-black/60 backdrop-blur-sm" onClick={() => setShowNetworkWarning(false)} />
                    <div className="relative bg-white rounded-xl shadow-xl w-full max-w-md overflow-hidden animate-in fade-in zoom-in-95 duration-200">
                        <div className="p-6 text-center space-y-4">
                            <div className="w-16 h-16 bg-yellow-100 rounded-full flex items-center justify-center mx-auto mb-2">
                                <ShieldAlert size={32} className="text-yellow-600" />
                            </div>
                            <h3 className="text-xl font-bold text-gray-900">{tLocalNet('securityWarningTitle')}</h3>
                            <p className="text-sm text-gray-600 leading-relaxed">
                                {tLocalNet('securityWarningText')}
                                <br/><br/>
                                <strong className="text-gray-800">{tLocalNet('securityWarningStrong')}</strong>
                            </p>
                        </div>
                        <div className="flex items-center border-t border-gray-100 bg-gray-50/50 p-4 gap-3">
                            <button 
                                onClick={() => setShowNetworkWarning(false)}
                                className="flex-1 py-2.5 bg-white border border-gray-200 text-gray-700 font-medium rounded-lg hover:bg-gray-50 transition-colors"
                            >
                                {tCommon('cancel')}
                            </button>
                            <button
                                onClick={() => {
                                    handleChange('local_network_enabled', true);
                                    handleChange('local_network_tls_enabled', true);
                                    setShowNetworkWarning(false);
                                }}
                                className="flex-1 py-2.5 bg-gray-900 dark:bg-[#e6e6e6] text-white dark:text-[#181818] font-medium rounded-lg hover:bg-black dark:hover:bg-[#f5f5f5] transition-colors"
                            >
                                {tLocalNet('enableHosting')}
                            </button>
                        </div>
                    </div>
                </div>
            )}

            {/* Restarting Animation Modal */}
            {isRestarting && (
                <div className="fixed inset-0 z-[90] flex items-center justify-center p-4">
                    <div className="absolute inset-0 bg-black/60 backdrop-blur-sm cursor-wait" />
                    <div className="relative bg-white rounded-2xl shadow-2xl p-8 flex flex-col items-center gap-4 animate-in fade-in zoom-in-95 duration-300">
                        <div className="relative">
                            <div className="w-16 h-16 border-4 border-gray-100 border-t-gray-900 rounded-full animate-spin" />
                            <div className="absolute inset-0 flex items-center justify-center">
                                <Network size={24} className="text-gray-900" />
                            </div>
                        </div>
                        <div className="text-center">
                            <h3 className="text-lg font-bold text-gray-900">{tLocalNet('applyingNetworkSettings')}</h3>
                            <p className="text-sm text-gray-500 mt-1">{tLocalNet('restartingServer')}</p>
                        </div>
                    </div>
                </div>
            )}

            {/* Discord Setup Wizard - renders as full-screen modal */}
            <DiscordSetupWizard
                isOpen={showDiscordWizard}
                onClose={() => setShowDiscordWizard(false)}
                onComplete={handleDiscordComplete}
                existingConfig={localConfig.discord_config}
            />

            {/* Telegram Setup Wizard */}
            <TelegramSetupWizard
                isOpen={showTelegramWizard}
                onClose={() => setShowTelegramWizard(false)}
                onComplete={handleTelegramComplete}
                existingConfig={localConfig.telegram_config}
            />

            {/* WhatsApp Setup Wizard */}
            <WhatsAppSetupWizard
                isOpen={showWhatsAppWizard}
                onClose={() => setShowWhatsAppWizard(false)}
                onComplete={() => {
                    setShowWhatsAppWizard(false);
                    onRefreshConfig?.();
                }}
            />

            {/* Veyllo App: pairing a phone with this account, and for admins the relay */}
            <VeylloAppSetupWizard
                isOpen={showVeylloAppWizard}
                onClose={() => { setShowVeylloAppWizard(false); setVeylloAppRefresh(n => n + 1); }}
                onComplete={() => onRefreshConfig?.()}
                isAdmin={currentUser?.role === 'admin'}
                onOpenAccount={() => {
                    setShowVeylloAppWizard(false);
                    setActiveTab('account');
                }}
            />

            {/* WhatsApp Dashboard (when configured, Settings opens this) */}
            <WhatsAppDashboard
                isOpen={showWhatsAppDashboard}
                onClose={() => setShowWhatsAppDashboard(false)}
                config={localConfig}
                onConfigChange={handleChange}
                onOpenSetupWizard={() => {
                    setShowWhatsAppDashboard(false);
                    setShowWhatsAppWizard(true);
                }}
                onOpenContacts={() => {
                    setShowWhatsAppDashboard(false);
                    setShowContactsDashboard(true);
                }}
                initialChatId={chatJump?.channel === 'whatsapp' ? chatJump.chatId : null}
                initialDraft={chatJump?.channel === 'whatsapp' ? !!chatJump.draft : false}
            />

            {/* Telegram Dashboard (when configured, Settings opens this) */}
            <TelegramDashboard
                isOpen={showTelegramDashboard}
                onClose={() => setShowTelegramDashboard(false)}
                config={localConfig}
                onConfigChange={handleChange}
                initialChatId={chatJump?.channel === 'telegram' ? chatJump.chatId : null}
            />

            {/* Contacts (list + personal file, from Connections) */}
            <ContactsDashboard
                isOpen={showContactsDashboard}
                onClose={() => setShowContactsDashboard(false)}
                onOpenChat={(channel: 'whatsapp' | 'telegram', chatId: string) => {
                    setShowContactsDashboard(false);
                    setChatJump({ channel, chatId });
                    if (channel === 'whatsapp') setShowWhatsAppDashboard(true);
                    else setShowTelegramDashboard(true);
                }}
                onOpenCalendar={(ts: number) => {
                    setShowContactsDashboard(false);
                    setCalendarInitialDayTs(ts);
                    setShowCreateAutomationModal(true);
                }}
            />

            {/* Front Office (which channels let contacts reach the agent, from Connections) */}
            <FrontOfficeDashboard
                isOpen={showFrontOfficeDashboard}
                onClose={() => setShowFrontOfficeDashboard(false)}
                onOpenContacts={() => { setShowFrontOfficeDashboard(false); setShowContactsDashboard(true); }}
                onOpenInbox={onOpenInbox ? () => { setShowFrontOfficeDashboard(false); onOpenInbox(); } : undefined}
                // The card in Connections refetches on refreshTrigger, so a change made in the
                // window shows on the card the moment the window closes.
                onChanged={() => setCloudDashboardRefresh(v => v + 1)}
            />

            {/* Discord Dashboard (when configured, Settings opens this) */}
            <DiscordDashboard
                isOpen={showDiscordDashboard}
                onClose={() => setShowDiscordDashboard(false)}
                config={localConfig}
                onConfigChange={handleChange}
                initialChatId={chatJump?.channel === 'discord' ? chatJump.chatId : null}
            />

            {/* The mail client (three-pane window opened from the Email tile). Its
                gear opens the in-client account panel, which owns account add /
                connect / remove; there is no separate mail dashboard or setup
                wizard any more. Closing it bumps cloudDashboardRefresh so the
                Connections tile re-reads the account list - that bump used to come
                from the wizard's callbacks. */}
            <MailClient
                isOpen={showMailClient}
                onClose={() => {
                    setShowMailClient(false);
                    setCloudDashboardRefresh(r => r + 1);
                }}
                initialThread={mailJump?.threadId ?? null}
                initialDraft={mailJump?.draft ?? false}
            />

            {/* Calendar Setup Wizard (reuses Email OAuth; opened from Connections Calendar cards) */}
            <CalendarSetupWizard
                isOpen={showCalendarWizard}
                onClose={() => {
                    setShowCalendarWizard(false);
                    setCalendarWizardProvider(undefined);
                    setCloudDashboardRefresh(r => r + 1);
                }}
                onComplete={() => {
                    setShowCalendarWizard(false);
                    setCalendarWizardProvider(undefined);
                    setCloudDashboardRefresh(r => r + 1);
                }}
                initialProvider={calendarWizardProvider}
            />

            {/* Calendar Dashboard (accounts left, events in the middle) */}
            <CalendarDashboard
                isOpen={showCalendarDashboard}
                onClose={() => {
                    setShowCalendarDashboard(false);
                    setCloudDashboardRefresh(r => r + 1);
                }}
                onOpenAddWizard={(provider) => {
                    // Adding a CALENDAR account belongs in the calendar wizard. This
                    // used to open the mail dashboard (and dropped the provider on the
                    // way), which is why the calendar path showed up in a mail teardown.
                    setShowCalendarDashboard(false);
                    setCalendarWizardProvider(provider);
                    setShowCalendarWizard(true);
                }}
                refreshTrigger={cloudDashboardRefresh + calendarVersion}
                onOpenCalendar={() => { setShowCalendarDashboard(false); setShowCreateAutomationModal(true); }}
            />

            {/* Cloud Storage Dashboard (Mail-style: accounts left, files middle) */}
            <CloudDashboard
                isOpen={showCloudDashboard}
                onClose={() => setShowCloudDashboard(false)}
                onOpenAddWizard={(provider?: string) => {
                    setShowCloudDashboard(false);
                    setCloudWizardProvider(provider);
                    setShowCloudWizard(true);
                }}
                refreshTrigger={cloudDashboardRefresh}
            />

            {/* Cloud Storage Setup Wizard */}
            <CloudSetupWizard
                isOpen={showCloudWizard}
                onClose={() => {
                    setShowCloudWizard(false);
                    setCloudWizardProvider(undefined);
                }}
                onComplete={() => {
                    setShowCloudWizard(false);
                    setCloudWizardProvider(undefined);
                    setCloudDashboardRefresh(r => r + 1);
                    onRefreshConfig?.();
                }}
                initialProvider={cloudWizardProvider}
                currentUser={currentUser}
            />

            {/* GitHub Setup Wizard (OAuth or PAT) */}
            <GitHubSetupWizard
                isOpen={showGitHubWizard}
                onClose={() => {
                    setShowGitHubWizard(false);
                    setGitHubDashboardRefresh(r => r + 1);
                }}
                onComplete={() => {
                    setShowGitHubWizard(false);
                    setGitHubDashboardRefresh(r => r + 1);
                    onRefreshConfig?.();
                }}
                currentUser={currentUser}
            />

            <GitHubDashboard
                isOpen={showGitHubDashboard}
                onClose={() => setShowGitHubDashboard(false)}
                onOpenAddWizard={() => setShowGitHubWizard(true)}
                refreshTrigger={gitHubDashboardRefresh}
            />

            {/* Soul Wizard Modal */}
            <SoulWizard
                isOpen={showSoulWizard}
                onClose={() => setShowSoulWizard(false)}
                username={currentUser?.username || 'Admin'}
                onComplete={(content) => {
                    if (personaData) {
                        editPersona({ ...personaData, soul: content });
                    }
                    fetch('/api/user/soul', {
                        method: 'PUT',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ content })
                    });
                }}
            />
        </div>
    );
}

// UI Components with explicit types

// browser_pool_max is "auto" or a count. The server reads anything that is not an
// integer as auto (vaf/core/browser_pool.py _pool_setting), so the switch does too.
function browserPoolIsAuto(value: unknown): boolean {
    if (typeof value === 'number') return false;
    return !/^\s*-?\d+\s*$/.test(String(value ?? ''));
}


// Centered empty state for the management panels (Skills / Tools / Workflows / MCP).
// Absolutely centered in its (relative) panel body, with the panel's own accent color.
function PanelEmptyState({ icon, title, hint, accentBg, accentText }: {
    icon: React.ReactNode;
    title: string;
    hint: string;
    accentBg: string;
    accentText: string;
}) {
    return (
        <div className="absolute inset-0 flex flex-col items-center justify-center text-center px-6 pointer-events-none">
            <div className={`w-16 h-16 ${accentBg} rounded-full flex items-center justify-center mb-4 ${accentText}`}>
                {icon}
            </div>
            <h3 className="text-lg font-medium text-gray-900">{title}</h3>
            <p className="text-sm text-gray-500 mt-1 max-w-sm">{hint}</p>
        </div>
    );
}



interface SwitchProps {
    label: string;
    description?: string;
    checked: boolean;
    onChange: (checked: boolean) => void;
}

const Switch = ({ label, description, checked, onChange }: SwitchProps) => (
    <div className="flex items-start justify-between">
        <div className="flex flex-col gap-0.5">
            <span className="text-sm font-medium text-gray-700">{label}</span>
            {description && <span className="text-xs text-gray-400">{description}</span>}
        </div>
        <button
            type="button"
            onClick={() => onChange(!checked)}
            className={cn(
                "w-11 h-6 rounded-full transition-colors relative shrink-0",
                checked ? "bg-gray-800 dark:bg-[#d9d9d9]" : "bg-gray-200 dark:bg-[#333333]"
            )}
        >
            <div className={cn(
                "absolute top-0.5 left-0.5 w-5 h-5 bg-white rounded-full shadow-sm transition-transform duration-200",
                checked ? "translate-x-5 dark:bg-[#1a1a1a]" : "translate-x-0 dark:bg-[#e8e8e8]"
            )} />
        </button>
    </div>
);

/** Stable DOM id for a section from its (localized) title — used as the scroll target by search. */
const slugifySection = (s: string) => 'setting-sec-' + s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/(^-+|-+$)/g, '');
/** `anchor`: the job (vaf/core/model_roles.py ROLES) this section sets, the overview's jump target.
 *  Rendered as `data-setting-role`, which unlike the slug id is the same in every language. */
const Section = ({ title, children, anchor }: { title: string, children: React.ReactNode, anchor?: string }) => (
    <div id={slugifySection(title)} data-setting-role={anchor} className="bg-gray-50/50 p-6 rounded-xl border border-gray-100 scroll-mt-2">
        <h3 className="text-sm font-bold text-gray-900 uppercase tracking-wide mb-4">{title}</h3>
        {children}
    </div>
);
