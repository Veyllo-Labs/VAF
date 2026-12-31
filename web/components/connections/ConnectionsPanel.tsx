'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

import React, { useState, useEffect, useRef } from 'react';
import {
    MessageCircle, Phone, Mail, Slack, Plus, Settings,
    CheckCircle2, XCircle, Loader2, Trash2, Power,
    Calendar, Cloud, HardDrive, FolderSync, Users,
    Video, Gamepad2, Building2, ShoppingBag, Briefcase, Code2, Search, Headphones, Smartphone
} from 'lucide-react';
import { useTranslations } from 'next-intl';
import { cn } from '@/lib/utils';
import { codedText } from '@/lib/apiRefusal';
import { latestGate } from '@/lib/latestOnly';
import McpSignIns from './McpSignIns';

/** GitHub logo (official mark) as black SVG for Connections. */
function GitHubLogo({ className }: { className?: string }) {
    return (
        <svg
            className={className}
            viewBox="0 0 24 24"
            fill="currentColor"
            aria-hidden
        >
            <path
                fillRule="evenodd"
                clipRule="evenodd"
                d="M12 2C6.477 2 2 6.477 2 12c0 4.42 2.865 8.166 6.839 9.489.5.092.682-.217.682-.482 0-.237-.008-.866-.013-1.7-2.782.603-3.369-1.34-3.369-1.34-.454-1.156-1.11-1.464-1.11-1.464-.908-.62.069-.608.069-.608 1.003.07 1.531 1.03 1.531 1.03.892 1.529 2.341 1.087 2.91.831.092-.646.35-1.086.636-1.336-2.22-.253-4.555-1.11-4.555-4.943 0-1.091.39-1.984 1.029-2.683-.103-.253-.446-1.27.098-2.647 0 0 .84-.269 2.75 1.025A9.578 9.578 0 0112 6.836c.85.004 1.705.114 2.504.336 1.909-1.294 2.747-1.025 2.747-1.025.546 1.377.203 2.394.1 2.647.64.699 1.028 1.592 1.028 2.683 0 3.842-2.339 4.687-4.566 4.935.359.309.678.919.678 1.852 0 1.336-.012 2.415-.012 2.743 0 .267.18.578.688.48C19.138 20.163 22 16.418 22 12c0-5.523-4.477-10-10-10z"
            />
        </svg>
    );
}

interface ConnectionsPanelProps {
    config: any;
    onConfigChange: (key: string, value: any) => void;
    /** Current user for per-user cloud config (admin uses cloud_config, others use cloud_config_by_user);
     *  the role decides whether the Front Office card is shown (its policy is an admin key). */
    currentUser?: { username?: string; role?: string } | null;
    /** Bump to refetch cloud accounts (e.g. when cloud wizard completes) */
    refreshTrigger?: number;
    onOpenDiscordWizard: () => void;
    onOpenDiscordDashboard?: () => void;
    onOpenTelegramWizard: () => void;
    onOpenWhatsAppWizard?: () => void;
    onOpenWhatsAppDashboard?: () => void;
    /** Open the Veyllo App window (pairing, and for admins the relay). */
    onOpenVeylloAppWizard?: () => void;
    onOpenTelegramDashboard?: () => void;
    onOpenEmailDashboard?: () => void;
    onOpenCloudDashboard?: () => void;
    onOpenCloudWizard?: (provider?: string) => void;
    onOpenContactsDashboard?: () => void;
    /** Open the Front Office window (which channels let contacts reach the agent). */
    onOpenFrontOfficeDashboard?: () => void;
    /** Open the calendar setup wizard (it mints its consent through the shared OAuth hub). */
    onOpenCalendarWizard?: (provider?: 'google_calendar' | 'outlook_calendar') => void;
    /** Open calendar dashboard (accounts left, events in the middle). When provided and calendar is configured, Settings opens this. */
    onOpenCalendarDashboard?: () => void;
    /** Open GitHub setup wizard (OAuth or PAT). When provided, Connect on GitHub card opens this. */
    onOpenGitHubWizard?: () => void;
    /** Open GitHub dashboard (accounts, agent activity, permissions). */
    onOpenGitHubDashboard?: () => void;
}

export interface ConnectionApp {
    id: string;
    name: string;
    icon: React.ElementType;
    category: 'contacts' | 'communication' | 'calendar' | 'cloud' | 'productivity' | 'social' | 'developer';
    description: string;
    configKey: string;
    available: boolean;
    comingSoon?: boolean;
    iconColor?: string;
}

export const CONNECTION_APPS: ConnectionApp[] = [
    // ============ Contacts (own category, top) ============
    {
        id: 'contacts',
        name: 'Contacts',
        icon: Users,
        category: 'contacts',
        description: 'Central contact list with personal file and assistant whitelist',
        configKey: 'contacts',
        available: true,
        comingSoon: false,
        iconColor: 'bg-gray-600',
    },
    {
        id: 'front_office',
        name: 'Inbound',
        icon: Headphones,
        category: 'contacts',
        description: 'Lets your agent answer incoming requests',
        configKey: 'channel_ingress_policy',
        available: true,
        comingSoon: false,
        iconColor: 'bg-amber-600',
    },

    // ============ Communication ============
    {
        // The account's own devices: no on/off switch and no disconnect here. Access ends per
        // device (Settings, Account), the channel's switch is the installation's, and the
        // relay secret goes only with the relay instance.
        id: 'veyllo_app',
        name: 'Veyllo App',
        icon: Smartphone,
        category: 'communication',
        description: 'Chat with your agent in the Veyllo App, through the Veyllo Relay or over your own network',
        configKey: 'veyllo_app_config',
        available: true,
        comingSoon: false,
        iconColor: 'bg-teal-700',
    },
    {
        id: 'discord',
        name: 'Discord',
        icon: MessageCircle,
        category: 'communication',
        description: 'Chat with your agent via Discord DMs or channels',
        configKey: 'discord_config',
        available: true,
        iconColor: 'bg-indigo-600',
    },
    {
        id: 'telegram',
        name: 'Telegram',
        icon: MessageCircle,
        category: 'communication',
        description: 'Message VAF from Telegram; VAF can reach you there',
        configKey: 'telegram_config',
        available: true,
        iconColor: 'bg-sky-500',
    },
    {
        id: 'slack',
        name: 'Slack',
        icon: Slack,
        category: 'communication',
        description: 'Integrate VAF into your Slack workspace',
        configKey: 'slack_config',
        available: false,
        comingSoon: true,
        iconColor: 'bg-purple-600',
    },
    {
        id: 'signal',
        name: 'Signal',
        icon: MessageCircle,
        category: 'communication',
        description: 'Chat with your agent via Signal',
        configKey: 'signal_config',
        available: false,
        comingSoon: true,
        iconColor: 'bg-cyan-600',
    },
    {
        id: 'whatsapp',
        name: 'WhatsApp',
        icon: Phone,
        category: 'communication',
        description: 'Your agent gets its own WhatsApp number to reach contacts and, if you register yours, you',
        configKey: 'whatsapp_config',
        available: true,
        comingSoon: false,
        iconColor: 'bg-green-600',
    },
    {
        id: 'email',
        name: 'Email',
        icon: Mail,
        category: 'communication',
        description: 'Receive and respond to emails automatically',
        configKey: 'email_config',
        available: true,
        comingSoon: false,
        iconColor: 'bg-red-500',
    },
    {
        id: 'microsoft_teams',
        name: 'Microsoft Teams',
        icon: MessageCircle,
        category: 'communication',
        description: 'Bot Framework integration for Teams',
        configKey: 'teams_config',
        available: false,
        comingSoon: true,
        iconColor: 'bg-indigo-700',
    },
    {
        id: 'matrix',
        name: 'Matrix (Element)',
        icon: MessageCircle,
        category: 'communication',
        description: 'Open-source chat protocol',
        configKey: 'matrix_config',
        available: false,
        comingSoon: true,
        iconColor: 'bg-green-700',
    },
    {
        id: 'irc',
        name: 'IRC',
        icon: MessageCircle,
        category: 'communication',
        description: 'Classic IRC for communities',
        configKey: 'irc_config',
        available: false,
        comingSoon: true,
        iconColor: 'bg-emerald-600',
    },
    // ============ Calendar ============
    {
        id: 'google_calendar',
        name: 'Google Calendar',
        icon: Calendar,
        category: 'calendar',
        description: 'Sync events, create reminders, and manage your Google Calendar',
        configKey: 'google_calendar_config',
        available: true,
        comingSoon: false,
        iconColor: 'bg-blue-500',
    },
    {
        id: 'outlook_calendar',
        name: 'Microsoft Outlook',
        icon: Calendar,
        category: 'calendar',
        description: 'Connect to Outlook/Microsoft 365 calendar',
        configKey: 'outlook_calendar_config',
        available: true,
        comingSoon: false,
        iconColor: 'bg-blue-600',
    },
    {
        id: 'apple_calendar',
        name: 'Apple Calendar',
        icon: Calendar,
        category: 'calendar',
        description: 'Sync with iCloud Calendar on macOS',
        configKey: 'apple_calendar_config',
        available: false,
        comingSoon: true,
        iconColor: 'bg-gray-600',
    },
    {
        id: 'caldav',
        name: 'CalDAV (Local)',
        icon: Calendar,
        category: 'calendar',
        description: 'Connect to any CalDAV server (Nextcloud, etc.)',
        configKey: 'caldav_config',
        available: false,
        comingSoon: true,
        iconColor: 'bg-orange-500',
    },
    {
        id: 'calendly',
        name: 'Calendly',
        icon: Calendar,
        category: 'calendar',
        description: 'Appointment scheduling and booking',
        configKey: 'calendly_config',
        available: false,
        comingSoon: true,
        iconColor: 'bg-blue-400',
    },

    // ============ Cloud Storage ============
    {
        id: 'google_drive',
        name: 'Google Drive',
        icon: Cloud,
        category: 'cloud',
        description: 'Sync files with Google Drive via VAF Sync folder',
        configKey: 'cloud_config',
        available: true,
        comingSoon: false,
        iconColor: 'bg-yellow-500',
    },
    {
        id: 'onedrive',
        name: 'Microsoft OneDrive',
        icon: Cloud,
        category: 'cloud',
        description: 'Sync files with OneDrive via VAF Sync folder',
        configKey: 'cloud_config',
        available: true,
        comingSoon: false,
        iconColor: 'bg-blue-500',
    },
    {
        id: 'icloud',
        name: 'Apple iCloud',
        icon: Cloud,
        category: 'cloud',
        description: 'Sync files via iCloud Drive (macOS only)',
        configKey: 'cloud_config',
        available: true,
        comingSoon: false,
        iconColor: 'bg-sky-400',
    },
    {
        id: 'dropbox',
        name: 'Dropbox',
        icon: FolderSync,
        category: 'cloud',
        description: 'Sync files with Dropbox via VAF Sync folder',
        configKey: 'cloud_config',
        available: true,
        comingSoon: false,
        iconColor: 'bg-blue-600',
    },
    {
        id: 'nextcloud',
        name: 'Nextcloud',
        icon: HardDrive,
        category: 'cloud',
        description: 'Sync files with self-hosted Nextcloud via WebDAV',
        configKey: 'cloud_config',
        available: true,
        comingSoon: false,
        iconColor: 'bg-cyan-600',
    },
    // ============ Developer ============
    {
        id: 'github',
        name: 'GitHub',
        icon: Code2, // fallback; rendered as GitHubLogo in UI
        category: 'developer',
        description: 'Connect GitHub so agent can read repos, PRs',
        configKey: 'github_config',
        available: true,
        comingSoon: false,
        iconColor: 'bg-white',
    },
    // ============ Social ============
    {
        id: 'linkedin',
        name: 'LinkedIn',
        icon: Briefcase,
        category: 'social',
        description: 'Messaging API for professional contacts and lead generation',
        configKey: 'linkedin_config',
        available: false,
        comingSoon: true,
        iconColor: 'bg-blue-700',
    },
    {
        id: 'x_twitter',
        name: 'X (Twitter)',
        icon: MessageCircle,
        category: 'social',
        description: 'Twitter API v2 for DMs, mentions, and tweet interactions',
        configKey: 'twitter_config',
        available: false,
        comingSoon: true,
        iconColor: 'bg-gray-800',
    },
    {
        id: 'facebook_messenger',
        name: 'Facebook Messenger',
        icon: MessageCircle,
        category: 'social',
        description: 'Messenger Platform (similar to Instagram)',
        configKey: 'facebook_messenger_config',
        available: false,
        comingSoon: true,
        iconColor: 'bg-blue-600',
    },
    {
        id: 'reddit',
        name: 'Reddit',
        icon: MessageCircle,
        category: 'social',
        description: 'Reddit API for PMs, comments, and subreddit moderation',
        configKey: 'reddit_config',
        available: false,
        comingSoon: true,
        iconColor: 'bg-orange-600',
    },
    {
        id: 'youtube',
        name: 'YouTube',
        icon: Video,
        category: 'social',
        description: 'YouTube Data API for comments and Community tab',
        configKey: 'youtube_config',
        available: false,
        comingSoon: true,
        iconColor: 'bg-red-600',
    },
    {
        id: 'twitch',
        name: 'Twitch',
        icon: Video,
        category: 'social',
        description: 'Twitch API for chat bots and subscriber messages',
        configKey: 'twitch_config',
        available: false,
        comingSoon: true,
        iconColor: 'bg-purple-600',
    },
    {
        id: 'steam',
        name: 'Steam',
        icon: Gamepad2,
        category: 'social',
        description: 'Steam Chat API for gaming community',
        configKey: 'steam_config',
        available: false,
        comingSoon: true,
        iconColor: 'bg-gray-700',
    },
    // ============ Productivity / Business ============
    {
        id: 'hubspot',
        name: 'HubSpot',
        icon: Building2,
        category: 'productivity',
        description: 'CRM integration via HubSpot API',
        configKey: 'hubspot_config',
        available: false,
        comingSoon: true,
        iconColor: 'bg-orange-500',
    },
    {
        id: 'salesforce',
        name: 'Salesforce',
        icon: Building2,
        category: 'productivity',
        description: 'CRM integration via Salesforce API',
        configKey: 'salesforce_config',
        available: false,
        comingSoon: true,
        iconColor: 'bg-blue-600',
    },
    {
        id: 'shopify',
        name: 'Shopify',
        icon: ShoppingBag,
        category: 'productivity',
        description: 'Customer support and order updates',
        configKey: 'shopify_config',
        available: false,
        comingSoon: true,
        iconColor: 'bg-green-600',
    },
];

export const CATEGORIES = [
    { id: 'contacts', label: 'Contacts', description: 'Central contact list with personal file' },
    { id: 'communication', label: 'Communication', description: 'Messaging & chat platforms' },
    { id: 'calendar', label: 'Calendar', description: 'Scheduling & event management' },
    { id: 'cloud', label: 'Cloud Storage', description: 'File sync & cloud drives' },
    { id: 'developer', label: 'Developer', description: 'Code repositories and development' },
    { id: 'productivity', label: 'Productivity', description: 'Work tools & integrations' },
    { id: 'social', label: 'Social', description: 'Social media platforms' },
];

/** Use relative /api/ so Next.js rewrites to backend. */
const api = (path: string) => path.startsWith('/') ? path : `/${path}`;

/** A shared bot (Discord, Telegram) reads "Connected" only while it runs, this user has a
 *  pairing on it, and their switch is on as the page shows it. The status routes answer from
 *  the SAVED switch, so a switch just turned off and not saved yet must not read Connected. */
function sharedBotBadge(bot: { running: boolean; configured: boolean } | undefined, enabled: boolean): 'connected' | 'disconnected' {
    return bot && bot.running && bot.configured && enabled ? 'connected' : 'disconnected';
}

export default function ConnectionsPanel({ config, onConfigChange, currentUser, refreshTrigger = 0, onOpenDiscordWizard, onOpenDiscordDashboard, onOpenTelegramWizard, onOpenWhatsAppWizard, onOpenWhatsAppDashboard, onOpenVeylloAppWizard, onOpenTelegramDashboard, onOpenEmailDashboard, onOpenCloudDashboard, onOpenCloudWizard, onOpenContactsDashboard, onOpenFrontOfficeDashboard, onOpenCalendarWizard, onOpenCalendarDashboard, onOpenGitHubWizard, onOpenGitHubDashboard }: ConnectionsPanelProps) {
    const t = useTranslations('settings.connectionsPanel');
    const tf = useTranslations('settings.frontOffice');
    const tVeylloApp = useTranslations('settings.veylloApp');
    const tCommon = useTranslations('common');
    // The words for the WhatsApp routes' answers, by their code.
    const tWhatsApp = useTranslations('settings.whatsappAnswers');
    /** The Front Office state (GET /api/front-office) for the card's status line; the switch lives in the window. */
    const [frontOffice, setFrontOffice] = useState<{ enabled: boolean; channels: Record<string, boolean>; reachable_contacts: number }>({ enabled: false, channels: {}, reachable_contacts: 0 });
    const [connectionSearchQuery, setConnectionSearchQuery] = useState('');
    /** How many MCP sign-in rows the search leaves (McpSignIns reports it). */
    const [mcpShown, setMcpShown] = useState(0);
    const [connectionStatus, setConnectionStatus] = useState<Record<string, 'connected' | 'linked' | 'disconnected' | 'checking'>>({});
    const [whatsappInfo, setWhatsappInfo] = useState<{ linked_phone: string | null; owner_number: string | null }>({ linked_phone: null, owner_number: null });
    /** The account's Veyllo App link as GET /api/app-link/status reports it. */
    const [veylloApp, setVeylloApp] = useState<{ devices: number; connected: boolean; relayEnabled: boolean }>({ devices: 0, connected: false, relayEnabled: true });
    /** The shared Discord and Telegram bots as their status routes last reported them, apart from
     *  this user's switch; the badge combines the two (`sharedBotBadge`). */
    const [sharedBots, setSharedBots] = useState<Record<string, { running: boolean; configured: boolean; paired: boolean }>>({});
    /** An account pairing its OWN Telegram with the running bot: the one-time code while it is out
     *  (POST/GET api/telegram/pair; vaf/core/channel_pairing.py). */
    const [telegramPairing, setTelegramPairing] = useState<{ code: string; command: string; link: string | null; botUsername: string | null; expiresIn: number } | null>(null);
    const [telegramPairError, setTelegramPairError] = useState<string | null>(null);
    // Why the WhatsApp switch or the disconnect did not do what was asked (the words for the
    // server's code, or a fallback); cleared on the next of either.
    const [whatsappSwitchError, setWhatsappSwitchError] = useState<string | null>(null);
    // Two quick toggles send two requests whose answers can arrive in either order: only the
    // newest toggle's answer is applied (`latestGate`).
    const whatsappToggles = useRef(latestGate());
    // Whether the last status read found WhatsApp linked, so a link made since clears the line.
    const whatsappWasLinked = useRef<boolean | null>(null);
    // Whether the line is about a start: only then does a running WhatsApp settle it. A refused
    // switch-off or disconnect leaves it running, and the line is what says so.
    const whatsappAskedToRun = useRef(true);
    // The block as it is now, for a handler that waited for an answer: the one it started with
    // would undo a setting changed meanwhile.
    const whatsappConfig = useRef(config.whatsapp_config);
    useEffect(() => { whatsappConfig.current = config.whatsapp_config; }, [config]);
    const showWhatsappSwitch = (enabled: boolean) => {
        const now = whatsappConfig.current || {};
        if (now.enabled !== enabled) onConfigChange('whatsapp_config', { ...now, enabled });
    };
    /** Cloud accounts from API (source of truth; config can be stale after OAuth) */
    const [cloudAccountsFromApi, setCloudAccountsFromApi] = useState<any[]>([]);
    /** Email accounts from API (source of truth; config only has legacy email_config, not email_config_by_user) */
    const [emailAccountsFromApi, setEmailAccountsFromApi] = useState<any[]>([]);
    /** Calendar status from API (google_available, microsoft_available from connected email accounts) */
    const [calendarStatus, setCalendarStatus] = useState<{ google_available: boolean; microsoft_available: boolean }>({ google_available: false, microsoft_available: false });
    /** GitHub accounts from API (source of truth for connected state) */
    const [githubAccountsFromApi, setGitHubAccountsFromApi] = useState<any[]>([]);

    useEffect(() => {
        checkConnectionStatus();
    }, [config, refreshTrigger]);

    const fetchEmailAccounts = async () => {
        try {
            const res = await fetch(api('api/email/accounts'), { credentials: 'include' });
            const data = await res.json();
            const accounts = data?.accounts ?? [];
            setEmailAccountsFromApi(Array.isArray(accounts) ? accounts : []);
            setConnectionStatus(prev => ({
                ...prev,
                email: (Array.isArray(accounts) && accounts.length > 0) ? 'connected' : 'disconnected'
            }));
        } catch {
            setEmailAccountsFromApi([]);
            setConnectionStatus(prev => ({ ...prev, email: 'disconnected' }));
        }
    };

    const fetchCloudAccounts = async () => {
        try {
            const res = await fetch(api('api/cloud/accounts'), { credentials: 'include' });
            if (res.ok) {
                const data = await res.json();
                setCloudAccountsFromApi(data.accounts || []);
            }
            // On error: keep previous list so a transient API/network failure doesn't hide existing connections
        } catch {
            // Keep previous cloudAccountsFromApi; do not set to []
        }
    };

    const fetchCalendarStatus = async () => {
        try {
            const res = await fetch(api('api/calendar/status'), { credentials: 'include' });
            if (res.ok) {
                const data = await res.json();
                const googleOk = !!data.google_available;
                const microsoftOk = !!data.microsoft_available;
                setCalendarStatus({
                    google_available: googleOk,
                    microsoft_available: microsoftOk,
                });
                // When calendar is connected, ensure the "Daily calendar check" automation exists (visible in Automations UI).
                if (googleOk || microsoftOk) {
                    fetch(api('api/calendar/ensure-daily-check-automation'), { method: 'POST', credentials: 'include' }).catch(() => {});
                }
            }
        } catch {
            setCalendarStatus({ google_available: false, microsoft_available: false });
        }
    };

    const fetchGitHubStatus = async () => {
        try {
            const res = await fetch(api('api/github/accounts'), { credentials: 'include' });
            if (res.ok) {
                const data = await res.json();
                setGitHubAccountsFromApi(data.accounts || []);
            }
        } catch {
            setGitHubAccountsFromApi([]);
        }
    };

    /** Re-reads every card's status; answers WhatsApp's stored switch for this account
     *  (`enabled` of `/api/whatsapp/status`), null when it could not be read. */
    const checkConnectionStatus = async (): Promise<{ whatsappEnabled: boolean | null }> => {
        let whatsappEnabled: boolean | null = null;
        if (config.discord_config?.verified) {
            setConnectionStatus(prev => ({ ...prev, discord: 'checking' }));
            try {
                const res = await fetch(api('api/discord/status'), { credentials: 'include' });
                const status = await res.json();
                const bot = { running: !!status.running, configured: true, paired: true };
                setSharedBots(prev => ({ ...prev, discord: bot }));
                setConnectionStatus(prev => ({ ...prev, discord: sharedBotBadge(bot, config.discord_config?.enabled === true) }));
            } catch {
                setConnectionStatus(prev => ({ ...prev, discord: 'disconnected' }));
            }
        } else {
            setConnectionStatus(prev => ({ ...prev, discord: 'disconnected' }));
        }
        if (config.telegram_config?.verified) {
            setConnectionStatus(prev => ({ ...prev, telegram: 'checking' }));
            try {
                const res = await fetch(api('api/telegram/status'), { credentials: 'include' });
                const status = await res.json();
                const bot = {
                    running: !!(status.bridge_running ?? status.running),
                    configured: !!status.configured,
                    paired: !!status.paired,
                };
                setSharedBots(prev => ({ ...prev, telegram: bot }));
                setConnectionStatus(prev => ({ ...prev, telegram: sharedBotBadge(bot, config.telegram_config?.enabled === true) }));
            } catch {
                setConnectionStatus(prev => ({ ...prev, telegram: 'disconnected' }));
            }
        } else {
            setConnectionStatus(prev => ({ ...prev, telegram: 'disconnected' }));
        }
        // Asked regardless of the on/off toggle: "configured" means an account is linked
        // (the agent's own number), and that is known only to the backend.
        setConnectionStatus(prev => ({ ...prev, whatsapp: 'checking' }));
        // The newest toggle when this read starts: what it finds clears the red line only while
        // no newer toggle was sent, whose own refusal it must not erase.
        const toggleSeen = whatsappToggles.current.peek();
        try {
            const res = await fetch(api('api/whatsapp/status'), { credentials: 'include' });
            const status = await res.json();
            if (res.ok && typeof status?.enabled === 'boolean') whatsappEnabled = status.enabled;
            // The red line has done its job once WhatsApp runs, if it was about a start, or once
            // WhatsApp was linked since the last read: a new link settles a disconnect's line too.
            if (res.ok && whatsappToggles.current.isLatest(toggleSeen) && ((whatsappAskedToRun.current && status?.running === true)
                || (status?.linked === true && whatsappWasLinked.current === false))) {
                setWhatsappSwitchError(null);
            }
            // Only a current read records the link state: a stale one recording "linked" would
            // swallow the transition the next current read needs to clear an obsolete line.
            if (res.ok && whatsappToggles.current.isLatest(toggleSeen)) whatsappWasLinked.current = status?.linked === true;
            setWhatsappInfo({ linked_phone: status.linked_phone || null, owner_number: status.owner_number || null });
            setConnectionStatus(prev => ({
                ...prev,
                whatsapp: status.linked && status.running ? 'connected' : status.linked ? 'linked' : 'disconnected',
            }));
        } catch {
            setConnectionStatus(prev => ({ ...prev, whatsapp: 'disconnected' }));
        }
        try {
            const res = await fetch(api('api/app-link/status'), { credentials: 'include', cache: 'no-store' });
            if (!res.ok) throw new Error(String(res.status));
            const link = await res.json();
            const devices = Array.isArray(link.my_devices) ? link.my_devices : [];
            const connected = devices.some((d: any) => d.connected);
            setVeylloApp({ devices: devices.length, connected, relayEnabled: link.relay?.enabled !== false });
            setConnectionStatus(prev => ({ ...prev, veyllo_app: devices.length === 0 ? 'disconnected' : connected ? 'connected' : 'linked' }));
        } catch {
            setVeylloApp({ devices: 0, connected: false, relayEnabled: true });
            setConnectionStatus(prev => ({ ...prev, veyllo_app: 'disconnected' }));
        }
        await fetchEmailAccounts();
        await fetchCloudAccounts();
        await fetchCalendarStatus();
        await fetchGitHubStatus();
        await fetchFrontOffice();
        return { whatsappEnabled };
    };

    const startTelegramPairing = async () => {
        setTelegramPairError(null);
        try {
            const res = await fetch(api('api/telegram/pair'), { method: 'POST', credentials: 'include' });
            const data = await res.json().catch(() => ({}));
            if (!res.ok) {
                setTelegramPairError(data?.detail || t('telegramPairFailed'));
                return;
            }
            setTelegramPairing({ code: data.code, command: data.command, link: data.link ?? null, botUsername: data.bot_username ?? null, expiresIn: Number(data.expires_in) || 600 });
        } catch {
            setTelegramPairError(t('telegramPairFailed'));
        }
    };

    // While a code is out, ask every few seconds whether the bot has paired it; the code
    // runs out on the server, and the wait stops with it.
    useEffect(() => {
        if (!telegramPairing) return;
        const started = Date.now();
        const timer = setInterval(async () => {
            if (Date.now() - started > telegramPairing.expiresIn * 1000) {
                setTelegramPairing(null);
                return;
            }
            try {
                const res = await fetch(api('api/telegram/pair'), { credentials: 'include' });
                const data = await res.json();
                if (data?.paired) {
                    setTelegramPairing(null);
                    // The pairing turned this account's switch on on the server; show it so.
                    onConfigChange('telegram_config', { ...(config.telegram_config || {}), enabled: true });
                    await checkConnectionStatus();
                }
            } catch { /* keep waiting */ }
        }, 3000);
        return () => clearInterval(timer);
    }, [telegramPairing]);

    const fetchFrontOffice = async () => {
        try {
            const res = await fetch(api('api/front-office'), { credentials: 'include' });
            if (res.ok) {
                const data = await res.json();
                setFrontOffice({ enabled: !!data.enabled, channels: data.channels || {}, reachable_contacts: Number(data.reachable_contacts) || 0 });
            }
        } catch { /* the card keeps its last state */ }
    };

    // Discord and Telegram each run ONE bot for the whole instance. Starting, stopping and
    // removing it is an admin's (the routes refuse anybody else); another user's switch is
    // their own lane, which the save stores per scope, and the bot keeps running for the rest.
    const isAdmin = currentUser?.role === 'admin';

    const handleToggleConnection = async (appId: string, enabled: boolean) => {
        if (appId === 'discord') {
            const currentConfig = config.discord_config || {};
            onConfigChange('discord_config', { ...currentConfig, enabled });
            if (!isAdmin) {
                setConnectionStatus(prev => ({ ...prev, discord: sharedBotBadge(sharedBots.discord, enabled) }));
                return;
            }
            try {
                if (enabled) {
                    await fetch(api('api/discord/start'), { method: 'POST', credentials: 'include' });
                } else {
                    await fetch(api('api/discord/stop'), { method: 'POST', credentials: 'include' });
                }
                setConnectionStatus(prev => ({ ...prev, discord: enabled ? 'connected' : 'disconnected' }));
            } catch (e) {
                console.error('Failed to toggle Discord:', e);
            }
        }
        if (appId === 'telegram') {
            const currentConfig = config.telegram_config || {};
            onConfigChange('telegram_config', { ...currentConfig, enabled });
            if (!isAdmin) {
                setConnectionStatus(prev => ({ ...prev, telegram: sharedBotBadge(sharedBots.telegram, enabled) }));
                return;
            }
            try {
                if (enabled) {
                    await fetch(api('api/telegram/start'), { method: 'POST', credentials: 'include' });
                } else {
                    await fetch(api('api/telegram/stop'), { method: 'POST', credentials: 'include' });
                }
                setConnectionStatus(prev => ({ ...prev, telegram: enabled ? 'connected' : 'disconnected' }));
            } catch (e) {
                console.error('Failed to toggle Telegram:', e);
            }
        }
        if (appId === 'whatsapp') {
            // This account's own switch and own connection, for admins too: one call writes
            // the switch and then starts or stops this account's WhatsApp and nobody else's.
            const currentConfig = config.whatsapp_config || {};
            const token = whatsappToggles.current.begin();
            whatsappAskedToRun.current = enabled;
            onConfigChange('whatsapp_config', { ...currentConfig, enabled });
            setWhatsappSwitchError(null);
            let refused: string | null = null;
            let answered: boolean | null = null;
            try {
                const res = await fetch(api('api/whatsapp/switch'), {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ enabled }),
                    credentials: 'include',
                });
                const json = await res.json().catch(() => null);
                if (!res.ok) refused = codedText(tWhatsApp, json, t('whatsappSwitchFailed'));
                else answered = typeof json?.enabled === 'boolean' ? json.enabled : enabled;
            } catch {
                refused = t('whatsappSwitchFailed');
            }
            // A newer toggle was sent meanwhile: its answer decides what the card shows.
            if (!whatsappToggles.current.isLatest(token)) return;
            if (answered !== null) showWhatsappSwitch(answered);
            const { whatsappEnabled } = await checkConnectionStatus();
            if (!whatsappToggles.current.isLatest(token)) return;
            // After a refusal the switch shows what is stored, whatever was asked; the line is
            // set after the status read, which clears an old line once WhatsApp runs.
            if (refused !== null) {
                setWhatsappSwitchError(refused);
                if (whatsappEnabled !== null) showWhatsappSwitch(whatsappEnabled);
            }
        }
    };

    const handleDisconnect = async (appId: string) => {
        if (appId === 'google_calendar' || appId === 'outlook_calendar') {
            const msg = appId === 'google_calendar'
                ? 'Calendar uses your Gmail account. To disconnect, remove the Gmail account under Email.'
                : 'Calendar uses your Outlook account. To disconnect, remove the Outlook account under Email.';
            alert(msg);
            return;
        }
        if ((appId === 'discord' || appId === 'telegram') && !isAdmin) {
            // What this user can disconnect is their own lane, the same switch as the toggle;
            // the bot and its stored login stay for everybody else.
            await handleToggleConnection(appId, false);
            return;
        }
        const app = CONNECTION_APPS.find(a => a.id === appId);
        const appName = app?.name ?? appId;
        if (!confirm(`Are you sure you want to disconnect ${appName}? This will remove the connection and associated data.`)) return;
        if (appId === 'discord' || appId === 'telegram') {
            // One route stops the bridge and removes the login from the key ring and the block
            // from config.json. A save cannot: an empty token means "not re-sent" and a saved
            // null block is kept by the merge, which is how Discord's disconnect used to leave
            // everything on disk.
            try {
                const res = await fetch(api(`api/config/channels/${appId}/credentials`), { method: 'DELETE', credentials: 'include' });
                if (!res.ok) throw new Error(`HTTP ${res.status}`);
            } catch (e) {
                console.error(`Failed to disconnect ${appName}:`, e);
                alert(`${appName} could not be disconnected. Its login is still stored; try again.`);
                return;
            }
            onConfigChange(`${appId}_config`, null);
            setConnectionStatus(prev => ({ ...prev, [appId]: 'disconnected' }));
        }
        if (appId === 'whatsapp') {
            // In the toggle's order: a refusal shows only while no toggle was sent after it.
            const token = whatsappToggles.current.begin();
            whatsappAskedToRun.current = false;
            setWhatsappSwitchError(null);
            let refused: string | null = null;
            try {
                // The reset stops this account's own process first, and nobody else's.
                const res = await fetch(api('api/whatsapp/qr/reset'), { method: 'POST', credentials: 'include' });
                if (!res.ok) refused = codedText(tWhatsApp, await res.json().catch(() => null), t('whatsappDisconnectFailed'));
            } catch {
                refused = t('whatsappDisconnectFailed');
            }
            if (refused !== null) {
                if (!whatsappToggles.current.isLatest(token)) return;
                // The login may still be there, so the login's card stays; the line is set after the read.
                const { whatsappEnabled } = await checkConnectionStatus();
                if (!whatsappToggles.current.isLatest(token)) return;
                setWhatsappSwitchError(refused);
                // This token outran a toggle still under way, so its answer was dropped: the switch
                // takes what is stored, as after a refused toggle.
                if (whatsappEnabled !== null) showWhatsappSwitch(whatsappEnabled);
                return;
            }
            onConfigChange('whatsapp_config', null);
            setConnectionStatus(prev => ({ ...prev, whatsapp: 'disconnected' }));
        }
        if (appId === 'email') {
            try {
                const accounts = config?.email_config?.accounts || [];
                for (const a of accounts) {
                    const id = a.account_id || a.email;
                    if (id) {
                        await fetch(api(`api/email/accounts/${encodeURIComponent(id)}`), { method: 'DELETE', credentials: 'include' });
                    }
                }
                onConfigChange('email_config', { accounts: [] });
            } catch (e) {
                console.error('Failed to disconnect email accounts', e);
            }
        }
        if (isCloudApp(appId)) {
            try {
                const res = await fetch(api('api/cloud/accounts'), { credentials: 'include' });
                if (res.ok) {
                    const data = await res.json();
                    const accounts = data.accounts || [];
                    const providerAccounts = accounts.filter((a: any) => a.provider === appId);
                    for (const a of providerAccounts) {
                        const id = a.account_id;
                        if (id) {
                            const delRes = await fetch(api(`api/cloud/accounts/${encodeURIComponent(id)}`), { method: 'DELETE', credentials: 'include' });
                            if (!delRes.ok) {
                                console.error(`Failed to delete cloud account ${id}:`, delRes.status);
                            }
                        }
                    }
                    // Refresh accounts and update config so UI reflects the change (match user scope)
                    const refreshRes = await fetch(api('api/cloud/accounts'), { credentials: 'include' });
                    if (refreshRes.ok) {
                        const refreshed = await refreshRes.json();
                        const remaining = refreshed.accounts || [];
                        const localAdmin = ((config?.local_admin_username || 'admin') as string).trim().toLowerCase();
                        const username = (currentUser?.username || '').trim().toLowerCase();
                        if (!username || username === localAdmin) {
                            onConfigChange('cloud_config', { ...(config?.cloud_config || {}), accounts: remaining });
                        } else {
                            const byUser = { ...(config?.cloud_config_by_user || {}) };
                            byUser[username] = { ...(byUser[username] || {}), accounts: remaining };
                            onConfigChange('cloud_config_by_user', byUser);
                        }
                    }
                }
                setConnectionStatus(prev => ({ ...prev, [appId]: 'disconnected' }));
            } catch (e) {
                console.error(`Failed to disconnect ${appId}`, e);
            }
        }
        if (appId === 'github') {
            try {
                const res = await fetch(api('api/github/accounts'), { credentials: 'include' });
                if (res.ok) {
                    const data = await res.json();
                    const accounts = data.accounts || [];
                    for (const a of accounts) {
                        const id = a.account_id;
                        if (id) {
                            await fetch(api(`api/github/accounts/${encodeURIComponent(id)}`), { method: 'DELETE', credentials: 'include' });
                        }
                    }
                }
                await fetchGitHubStatus();
                const localAdmin = ((config?.local_admin_username || 'admin') as string).trim().toLowerCase();
                const username = (currentUser?.username || '').trim().toLowerCase();
                if (!username || username === localAdmin) {
                    onConfigChange('github_config', { accounts: [] });
                } else {
                    const byUser = { ...(config?.github_config_by_user || {}) };
                    byUser[username] = { ...(byUser[username] || {}), accounts: [] };
                    onConfigChange('github_config_by_user', byUser);
                }
            } catch (e) {
                console.error('Failed to disconnect GitHub', e);
            }
        }
    };

    const getAppsByCategory = (category: string) => {
        return CONNECTION_APPS.filter(app => app.category === category)
            // The Front Office switch writes an instance-wide policy key: admin only. Discord
            // is the local admin's lane (messaging_connections.get_discord_user_id): another
            // account has nothing on it to connect, switch or see.
            .filter(app => (app.id !== 'front_office' && app.id !== 'discord') || isAdmin);
    };

    /** Filter apps by search query (name, id, description, category label). */
    const matchesSearch = (app: ConnectionApp) => {
        const q = (connectionSearchQuery || '').trim().toLowerCase();
        if (!q) return true;
        const cat = CATEGORIES.find(c => c.id === app.category);
        const searchable = [
            app.name,
            app.id,
            app.description,
            cat?.label ?? '',
            cat?.description ?? '',
        ].join(' ').toLowerCase();
        return searchable.includes(q) || q.split(/\s+/).every(part => searchable.includes(part));
    };

    const getFilteredAppsByCategory = (category: string) => {
        return getAppsByCategory(category).filter(matchesSearch);
    };

    const CLOUD_IDS = ['google_drive', 'onedrive', 'icloud', 'dropbox', 'nextcloud'];
    const isCloudApp = (id: string) => CLOUD_IDS.includes(id);

    /** Cloud accounts from config (fallback when API fails or before first load), scoped to current user */
    const cloudAccountsFromConfig = (() => {
        const localAdmin = ((config?.local_admin_username ?? 'admin') as string).trim().toLowerCase();
        const username = (currentUser?.username ?? '').trim().toLowerCase();
        if (!username || username === localAdmin) {
            return Array.isArray(config?.cloud_config?.accounts) ? config.cloud_config.accounts : [];
        }
        const byUser = config?.cloud_config_by_user as Record<string, { accounts?: unknown[] }> | undefined;
        const userAccounts = byUser?.[username]?.accounts;
        return Array.isArray(userAccounts) ? userAccounts : [];
    })();

    const isConfigured = (app: ConnectionApp) => {
        if (app.id === 'contacts') return true;
        if (app.id === 'front_office') return true;
        if (app.id === 'email') {
            const fromApi = emailAccountsFromApi.length > 0;
            const fromConfig = Array.isArray(config?.email_config?.accounts) && config.email_config.accounts.length > 0;
            return fromApi || fromConfig;
        }
        if (app.id === 'google_calendar') {
            if (calendarStatus.google_available) return true;
            return emailAccountsFromApi.some((a: any) => (a.provider || '').toLowerCase() === 'gmail' && a.enabled !== false);
        }
        if (app.id === 'outlook_calendar') {
            if (calendarStatus.microsoft_available) return true;
            return emailAccountsFromApi.some((a: any) => (a.provider || '').toLowerCase() === 'microsoft' && a.enabled !== false);
        }
        if (app.id === 'whatsapp') {
            // Linked account = the agent's own number = configured. A registered main-user
            // number is optional on top (outbound-only is a complete setup).
            return connectionStatus.whatsapp === 'connected' || connectionStatus.whatsapp === 'linked';
        }
        if (app.id === 'veyllo_app') return veylloApp.devices > 0;
        if (isCloudApp(app.id)) {
            const fromApi = cloudAccountsFromApi.some((a: any) => a.provider === app.id);
            const fromConfig = cloudAccountsFromConfig.some((a: any) => a.provider === app.id);
            return fromApi || fromConfig;
        }
        if (app.id === 'github') {
            const fromApi = githubAccountsFromApi.length > 0;
            const byUser = config?.github_config_by_user as Record<string, { accounts?: unknown[] }> | undefined;
            const username = (currentUser?.username ?? '').trim().toLowerCase();
            const localAdmin = ((config?.local_admin_username ?? 'admin') as string).trim().toLowerCase();
            const isAdmin = !username || username === localAdmin;
            // Admin sees global github_config; non-admin sees only their own github_config_by_user entry
            const fromConfig = isAdmin && Array.isArray(config?.github_config?.accounts) && config.github_config.accounts.length > 0;
            const userAccounts = isAdmin ? null : byUser?.[currentUser?.username ?? '']?.accounts;
            const fromConfigUser = Array.isArray(userAccounts) && userAccounts.length > 0;
            return fromApi || fromConfig || fromConfigUser;
        }
        const appConfig = config[app.configKey];
        return appConfig?.verified === true;
    };

    const isEnabled = (app: ConnectionApp) => {
        if (app.id === 'contacts') return true;
        if (app.id === 'front_office') return frontOffice.enabled;
        if (app.id === 'email') {
            const accounts = emailAccountsFromApi.length > 0 ? emailAccountsFromApi : (config?.email_config?.accounts ?? []);
            return Array.isArray(accounts) && accounts.length > 0 && (accounts as any[]).some((a: any) => a.enabled !== false);
        }
        if (app.id === 'google_calendar') {
            if (calendarStatus.google_available) return true;
            return emailAccountsFromApi.some((a: any) => (a.provider || '').toLowerCase() === 'gmail' && a.enabled !== false);
        }
        if (app.id === 'outlook_calendar') {
            if (calendarStatus.microsoft_available) return true;
            return emailAccountsFromApi.some((a: any) => (a.provider || '').toLowerCase() === 'microsoft' && a.enabled !== false);
        }
        if (app.id === 'whatsapp') {
            return config?.whatsapp_config?.enabled === true;
        }
        if (isCloudApp(app.id)) {
            const fromApi = cloudAccountsFromApi.some((a: any) => a.provider === app.id && a.sync_enabled !== false);
            const fromConfig = cloudAccountsFromConfig.some((a: any) => a.provider === app.id && a.sync_enabled !== false);
            return fromApi || fromConfig;
        }
        if (app.id === 'github') {
            return isConfigured(CONNECTION_APPS.find(a => a.id === 'github')!);
        }
        const appConfig = config[app.configKey];
        return appConfig?.enabled === true;
    };

    return (
        <div className="space-y-6">
            <div className="relative">
                <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-gray-400 pointer-events-none" />
                <input
                    type="text"
                    value={connectionSearchQuery}
                    onChange={(e) => setConnectionSearchQuery(e.target.value)}
                    placeholder={t('searchPlaceholder')}
                    className="w-full pl-9 pr-4 py-2.5 text-sm border border-gray-200 rounded-xl bg-gray-50 focus:bg-white focus:border-gray-300 focus:ring-2 focus:ring-gray-200 focus:outline-none transition-colors"
                    aria-label={t('searchPlaceholder')}
                />
            </div>
            <p className="text-sm text-gray-500">
                Connect external apps and services to interact with your VAF agent.
            </p>

            {connectionSearchQuery.trim() && mcpShown === 0 && !CATEGORIES.some(cat => getFilteredAppsByCategory(cat.id).length > 0) && (
                <p className="text-sm text-gray-500 py-4">{t('noResults')}</p>
            )}
            {CATEGORIES.filter(cat => getFilteredAppsByCategory(cat.id).length > 0).map(category => (
                <div key={category.id} className="space-y-3">
                    <div>
                        <h4 className="text-sm font-medium text-gray-700">{category.label}</h4>
                        <p className="text-xs text-gray-400">{category.description}</p>
                    </div>

                    <div className="space-y-2">
                        {getFilteredAppsByCategory(category.id).map(app => {
                            // A coming-soon app always renders as not-configured (greyed "Coming Soon",
                            // disabled Connect) even if a config exists, so it is fully non-clickable.
                            const configured = isConfigured(app) && !app.comingSoon;
                            const enabled = isEnabled(app);
                            const status = app.id === 'email'
                                ? (connectionStatus.email ?? ((config?.email_config?.accounts?.length ?? 0) > 0 ? 'connected' : 'disconnected'))
                                : isCloudApp(app.id)
                                    ? (configured ? 'connected' : 'disconnected')
                                    : (app.id === 'google_calendar' || app.id === 'outlook_calendar' || app.id === 'github')
                                        ? (configured ? 'connected' : 'disconnected')
                                        : connectionStatus[app.id];
                            const Icon = app.icon;
                            // One entry point per connection: the card itself and its gear open the
                            // same thing (the dashboard when configured, the wizard when not).
                            const openApp = () => {
                                if (app.comingSoon) return;
                                if (app.id === 'contacts') onOpenContactsDashboard?.();
                                if (app.id === 'front_office') onOpenFrontOfficeDashboard?.();
                                if (app.id === 'discord') {
                                    if (onOpenDiscordDashboard && configured) onOpenDiscordDashboard();
                                    else onOpenDiscordWizard();
                                }
                                if (app.id === 'telegram') {
                                    if (onOpenTelegramDashboard && configured) onOpenTelegramDashboard();
                                    else if (isAdmin) onOpenTelegramWizard();   // setting the bot up is an admin's
                                }
                                if (app.id === 'whatsapp') (onOpenWhatsAppDashboard && configured ? onOpenWhatsAppDashboard() : onOpenWhatsAppWizard?.());
                                if (app.id === 'veyllo_app') onOpenVeylloAppWizard?.();
                                if (app.id === 'email') onOpenEmailDashboard?.();
                                if (app.id === 'google_calendar' || app.id === 'outlook_calendar') {
                                    if (onOpenCalendarDashboard && configured) onOpenCalendarDashboard();
                                    else onOpenCalendarWizard?.(app.id);
                                }
                                if (isCloudApp(app.id)) {
                                    if (onOpenCloudDashboard && configured) onOpenCloudDashboard();
                                    else if (onOpenCloudWizard) onOpenCloudWizard(app.id);
                                }
                                if (app.id === 'github') {
                                    if (onOpenGitHubDashboard && configured) onOpenGitHubDashboard();
                                    else fetchGitHubStatus();
                                }
                            };

                            return (
                                <div
                                    key={app.id}
                                    className={cn(
                                        // The hover lives on the card's edge (border), not on a box in
                                        // the middle: the whole card is one thing you open.
                                        "p-4 rounded-xl border transition-all",
                                        configured
                                            ? "bg-white border-gray-200 shadow-sm"
                                            : "bg-gray-50 border-gray-200",
                                        !app.comingSoon && app.available && "hover:border-gray-400",
                                        app.comingSoon && "opacity-60"
                                    )}
                                >
                                    <div className="flex items-center justify-between gap-3">
                                        <button
                                            type="button"
                                            onClick={openApp}
                                            disabled={app.comingSoon || !app.available}
                                            className="flex items-center gap-3 text-left min-w-0 flex-1 disabled:cursor-default"
                                        >
                                            <div className={cn(
                                                "w-10 h-10 rounded-xl flex items-center justify-center shrink-0",
                                                app.id === 'github'
                                                    ? (configured ? "bg-white border border-gray-200 text-gray-900" : "bg-gray-100 text-gray-500")
                                                    : ("text-white " + (configured ? (app.iconColor || "bg-gray-900") : "bg-gray-300 text-gray-500"))
                                            )}>
                                                {app.id === 'github' ? (
                                                    <GitHubLogo className="w-6 h-6" />
                                                ) : (
                                                    <Icon className="w-5 h-5" />
                                                )}
                                            </div>
                                            <div>
                                                <div className="flex items-center gap-2">
                                                    <span className="font-medium text-gray-900">{app.name}</span>
                                                    {app.comingSoon && (
                                                        <span className="text-xs px-2 py-0.5 rounded-full bg-gray-100 text-gray-500">
                                                            Coming Soon
                                                        </span>
                                                    )}
                                                    {configured && !['contacts', 'front_office'].includes(app.id) && (
                                                        <span className={cn(
                                                            "text-xs px-2 py-0.5 rounded-full",
                                                            status === 'connected' ? "bg-green-100 text-green-700" :
                                                            status === 'linked' ? "bg-amber-100 text-amber-700" :
                                                            status === 'checking' ? "bg-yellow-100 text-yellow-700" :
                                                            "bg-gray-100 text-gray-500"
                                                        )}>
                                                            {status === 'connected' ? 'Connected' :
                                                             status === 'linked' ? 'Linked' :
                                                             status === 'checking' ? 'Checking...' :
                                                             'Disconnected'}
                                                        </span>
                                                    )}
                                                </div>
                                                <p className="text-sm text-gray-500 line-clamp-1">{app.id === 'veyllo_app' ? t('veylloApp.description') : app.description}</p>
                                                {configured && app.id === 'veyllo_app' && (
                                                    <p className="text-xs text-gray-600 mt-1">
                                                        {t(veylloApp.relayEnabled ? 'veylloApp.cardLineOn' : 'veylloApp.cardLineOff', { count: veylloApp.devices })}
                                                    </p>
                                                )}
                                                {configured && app.id === 'discord' && config[app.configKey]?.admin_username && (
                                                    <p className="text-xs text-gray-600 mt-1">
                                                        Admin: @{config[app.configKey].admin_username}
                                                    </p>
                                                )}
                                                {configured && app.id === 'telegram' && sharedBots.telegram && (
                                                    <p className="text-xs text-gray-600 mt-1">
                                                        {sharedBots.telegram.paired
                                                            ? 'You can message from Telegram; VAF can reach you there.'
                                                            : t('telegramNotPaired')}
                                                    </p>
                                                )}
                                                {!configured && app.id === 'telegram' && !isAdmin && (
                                                    <p className="text-xs text-gray-600 mt-1">{t('telegramAdminSetsUp')}</p>
                                                )}
                                                {configured && app.id === 'whatsapp' && (
                                                    <p className="text-xs text-gray-600 mt-1">
                                                        {whatsappInfo.linked_phone ? `Agent number ${whatsappInfo.linked_phone}. ` : ''}
                                                        {whatsappInfo.owner_number
                                                            ? `VAF reaches you at ${whatsappInfo.owner_number}, and you can chat with it from there.`
                                                            : 'Outbound only: register your own number in the dashboard to be reachable.'}
                                                    </p>
                                                )}
                                                {app.id === 'whatsapp' && whatsappSwitchError && (
                                                    <p className="text-xs text-red-600 mt-1 break-words [overflow-wrap:anywhere]" role="alert">{whatsappSwitchError}</p>
                                                )}
                                                {app.id === 'front_office' && (
                                                    <p className="text-xs text-gray-600 mt-1">
                                                        {frontOffice.enabled
                                                            ? tf('cardOn', {
                                                                channels: ['whatsapp', 'telegram'].filter(c => frontOffice.channels[c]).map(c => c === 'whatsapp' ? 'WhatsApp' : 'Telegram').join(', '),
                                                                count: frontOffice.reachable_contacts,
                                                            })
                                                            : tf('cardOff')}
                                                    </p>
                                                )}
                                                {configured && app.id === 'email' && (
                                                    <p className="text-xs text-gray-600 mt-1">
                                                        {(emailAccountsFromApi.length || (config?.email_config?.accounts?.length ?? 0))} account(s) connected. Open Settings to add or remove.
                                                    </p>
                                                )}
                                                {configured && (app.id === 'google_calendar' || app.id === 'outlook_calendar') && (
                                                    <p className="text-xs text-gray-600 mt-1">
                                                        Calendar uses your {app.id === 'google_calendar' ? 'Gmail' : 'Outlook'} account. The agent can list and create events.
                                                    </p>
                                                )}
                                                {configured && app.id === 'github' && githubAccountsFromApi.length > 0 && (
                                                    <p className="text-xs text-gray-600 mt-1">
                                                        Connected as @{(githubAccountsFromApi[0] as any)?.login ?? (githubAccountsFromApi[0] as any)?.account_id}. The agent can read repos, list issues/PRs, and optionally commit.
                                                    </p>
                                                )}
                                            </div>
                                        </button>

                                        <div className="flex items-center gap-2 shrink-0">
                                            {app.id === 'contacts' ? (
                                                <button
                                                    onClick={openApp}
                                                    className="p-2 hover:bg-gray-100 rounded-lg transition-colors"
                                                    title="Open contacts"
                                                >
                                                    <Settings className="w-4 h-4 text-gray-500" />
                                                </button>
                                            ) : app.id === 'front_office' ? (
                                                <button
                                                    onClick={openApp}
                                                    className="p-2 hover:bg-gray-100 rounded-lg transition-colors"
                                                    title={tf('open')}
                                                >
                                                    <Settings className="w-4 h-4 text-gray-500" />
                                                </button>
                                            ) : app.id === 'veyllo_app' && configured ? (
                                                <button
                                                    onClick={openApp}
                                                    className="p-2 hover:bg-gray-100 rounded-lg transition-colors"
                                                    title={tVeylloApp('title')}
                                                >
                                                    <Settings className="w-4 h-4 text-gray-500" />
                                                </button>
                                            ) : configured ? (
                                                <>
                                                    {/* Toggle Switch (not for calendar or GitHub: no on/off toggle) */}
                                                    {(app.id !== 'google_calendar' && app.id !== 'outlook_calendar' && app.id !== 'github') && (
                                                        <button
                                                            onClick={() => handleToggleConnection(app.id, !enabled)}
                                                            className={cn(
                                                                "relative w-11 h-6 rounded-full transition-colors",
                                                                enabled ? "bg-gray-800 dark:bg-[#d9d9d9]" : "bg-gray-300 dark:bg-[#333333]"
                                                            )}
                                                        >
                                                            <div className={cn(
                                                                "absolute top-1 w-4 h-4 rounded-full bg-white shadow transition-transform",
                                                                enabled ? "translate-x-6 dark:bg-[#1a1a1a]" : "translate-x-1 dark:bg-[#e8e8e8]"
                                                            )} />
                                                        </button>
                                                    )}

                                                    {/* Settings */}
                                                    <button
                                                        onClick={openApp}
                                                        className="p-2 hover:bg-gray-100 rounded-lg transition-colors"
                                                        title={
                                                            (app.id === 'google_calendar' || app.id === 'outlook_calendar') && configured
                                                                ? 'Open calendar'
                                                                : isCloudApp(app.id) && configured
                                                                    ? 'Open cloud dashboard'
                                                                    : app.id === 'github' && configured
                                                                        ? 'Open GitHub dashboard'
                                                                        : app.id === 'github'
                                                                            ? 'Refresh GitHub status'
                                                                            : 'Add account'
                                                        }
                                                    >
                                                        <Settings className="w-4 h-4 text-gray-500" />
                                                    </button>

                                                    {/* Disconnect */}
                                                    <button
                                                        onClick={() => handleDisconnect(app.id)}
                                                        className="p-2 hover:bg-red-50 rounded-lg transition-colors group"
                                                        title="Disconnect"
                                                    >
                                                        <Trash2 className="w-4 h-4 text-gray-400 group-hover:text-red-500" />
                                                    </button>
                                                </>
                                            ) : (
                                                <button
                                                    onClick={() => {
                                                        if (app.id === 'discord') onOpenDiscordWizard();
                                                        if (app.id === 'telegram') onOpenTelegramWizard();
                                                        if (app.id === 'whatsapp') onOpenWhatsAppWizard?.();
                                                        if (app.id === 'veyllo_app') onOpenVeylloAppWizard?.();
                                                        if (app.id === 'email') onOpenEmailDashboard?.();
                                                        if (app.id === 'google_calendar' || app.id === 'outlook_calendar') {
                                                            onOpenCalendarWizard?.(app.id);
                                                        }
                                                        if (isCloudApp(app.id) && onOpenCloudWizard) onOpenCloudWizard(app.id);
                                                        if (app.id === 'github') {
                                                            if (onOpenGitHubWizard) {
                                                                onOpenGitHubWizard();
                                                            } else {
                                                                setConnectionStatus(prev => ({ ...prev, github: 'checking' }));
                                                                const redirectBase = typeof window !== 'undefined' ? window.location.origin : '';
                                                                fetch(api(`api/github/oauth/start?redirect_base=${encodeURIComponent(redirectBase)}`), { credentials: 'include' })
                                                                    .then(async (r) => {
                                                                        const data = await r.json().catch(() => ({}));
                                                                        if (!r.ok) {
                                                                            setConnectionStatus(prev => ({ ...prev, github: 'disconnected' }));
                                                                            alert(data?.detail || r.statusText || 'GitHub connection failed. An admin must set GitHub OAuth Client ID and Secret in Settings first.');
                                                                            return;
                                                                        }
                                                                        const url = data?.authorization_url;
                                                                        if (url) window.location.href = url;
                                                                        else {
                                                                            setConnectionStatus(prev => ({ ...prev, github: 'disconnected' }));
                                                                            alert(data?.detail || 'Could not start GitHub login.');
                                                                        }
                                                                    })
                                                                    .catch(() => {
                                                                        setConnectionStatus(prev => ({ ...prev, github: 'disconnected' }));
                                                                        alert('Request failed. Is the VAF backend running?');
                                                                    });
                                                            }
                                                        }
                                                    }}
                                                    disabled={app.comingSoon || !app.available || (app.id === 'telegram' && !isAdmin)}
                                                    className={cn(
                                                        "flex items-center gap-2 px-4 py-2 rounded-lg font-medium transition-colors",
                                                        app.comingSoon || !app.available || (app.id === 'telegram' && !isAdmin)
                                                            ? "bg-gray-100 text-gray-400 cursor-not-allowed"
                                                            : "bg-gray-900 hover:bg-gray-800 text-white dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                                    )}
                                                >
                                                    <Plus className="w-4 h-4" />
                                                    Connect
                                                </button>
                                            )}
                                        </div>
                                    </div>
                                    {app.id === 'telegram' && configured && sharedBots.telegram && !sharedBots.telegram.paired && (
                                        <div className="mt-3 pl-[52px] space-y-2">
                                            {!telegramPairing ? (
                                                <button
                                                    type="button"
                                                    onClick={startTelegramPairing}
                                                    className="px-3 py-1.5 rounded-lg text-sm font-medium bg-gray-900 hover:bg-gray-800 text-white dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] transition-colors"
                                                >
                                                    {t('telegramPair')}
                                                </button>
                                            ) : (
                                                <div className="p-3 rounded-lg border border-gray-200 bg-gray-50 space-y-2">
                                                    <p className="text-sm text-gray-700">
                                                        {telegramPairing.botUsername
                                                            ? t('telegramPairIntroBot', { bot: `@${telegramPairing.botUsername}` })
                                                            : t('telegramPairIntro')}
                                                    </p>
                                                    <div className="flex flex-wrap items-center gap-2">
                                                        <code className="font-mono text-sm text-gray-900 bg-white border border-gray-200 rounded px-2 py-1 select-all">{telegramPairing.command}</code>
                                                        {telegramPairing.link && (
                                                            <a
                                                                href={telegramPairing.link}
                                                                target="_blank"
                                                                rel="noopener noreferrer"
                                                                className="px-3 py-1.5 rounded-lg text-sm font-medium bg-gray-900 hover:bg-gray-800 text-white dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] transition-colors"
                                                            >
                                                                {t('telegramPairOpen')}
                                                            </a>
                                                        )}
                                                        <button
                                                            type="button"
                                                            onClick={() => setTelegramPairing(null)}
                                                            className="px-3 py-1.5 rounded-lg text-sm text-gray-600 hover:bg-gray-100 transition-colors"
                                                        >
                                                            {tCommon('cancel')}
                                                        </button>
                                                    </div>
                                                    <p className="text-xs text-gray-500">{t('telegramPairWaiting', { minutes: Math.round(telegramPairing.expiresIn / 60) })}</p>
                                                </div>
                                            )}
                                            {telegramPairError && <p className="text-xs text-red-600">{telegramPairError}</p>}
                                        </div>
                                    )}
                                </div>
                            );
                        })}
                    </div>
                </div>
            ))}
            {/* MCP servers that sign every account in: one row per server, this account's own state. */}
            <McpSignIns query={connectionSearchQuery} onShownCount={setMcpShown} />
        </div>
    );
}
