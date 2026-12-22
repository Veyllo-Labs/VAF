'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

import React, { useState, useEffect, useRef } from 'react';
import { useLocale, useTranslations } from 'next-intl';
import { useDialogFocus } from '@/hooks/useDialogFocus';
import {
    X, ChevronRight, ChevronLeft, Cloud, Loader2, AlertCircle,
    ExternalLink, CheckCircle2, Shield, FolderSync, HardDrive,
    RefreshCw, Trash2
} from 'lucide-react';
import { cn } from '@/lib/utils';
import { displayOAuthValue, BUILTIN_GOOGLE_CLIENT_ID } from '@/lib/oauth_defaults';
import { reserveAuthTab } from '@/lib/authTab';
import { refusalText } from '@/lib/apiRefusal';
import { agoPhrase } from '@/lib/retryAfter';
import { SetupStepper } from '@/components/connections/SetupWizardShell';

const api = (path: string) => path.startsWith('/') ? path : `/${path}`;

interface CloudSetupWizardProps {
    isOpen: boolean;
    onClose: () => void;
    onComplete?: () => void;
    initialProvider?: string;
    currentUser?: { role?: string };
}

// The header's words per step come from the catalogue (settings.cloudWizard).
const STEPS = [
    { id: 'intro' },
    { id: 'connect' },
    { id: 'complete' },
] as const;

interface ProviderOption {
    id: string;
    name: string;
    icon: React.ElementType;
    authType: 'oauth' | 'webdav' | 'local';
    iconColor: string;
}

// Deliberate: the product names are the same in every language, so they stay literal here.
const PROVIDER_OPTIONS: ProviderOption[] = [
    { id: 'google_drive', name: 'Google Drive', icon: Cloud, authType: 'oauth', iconColor: 'bg-yellow-500' },
    { id: 'onedrive', name: 'Microsoft OneDrive', icon: Cloud, authType: 'oauth', iconColor: 'bg-blue-500' },
    { id: 'dropbox', name: 'Dropbox', icon: FolderSync, authType: 'oauth', iconColor: 'bg-blue-600' },
    { id: 'nextcloud', name: 'Nextcloud', icon: HardDrive, authType: 'webdav', iconColor: 'bg-cyan-600' },
    { id: 'icloud', name: 'Apple iCloud', icon: Cloud, authType: 'local', iconColor: 'bg-sky-400' },
];
const ICLOUD_DRIVE = 'Apple iCloud Drive';

type OAuthProvider = 'google_drive' | 'onedrive' | 'dropbox';

// Where an admin gets each vendor's app credentials. Deliberate: the vendor names and the
// address formats are the same in every language.
const OAUTH_CREDENTIALS: Record<OAuthProvider, { vendor: string; href: string; idPlaceholder?: string }> = {
    google_drive: { vendor: 'Google', href: 'https://console.cloud.google.com/apis/credentials', idPlaceholder: 'xxx.apps.googleusercontent.com' },
    onedrive: { vendor: 'Microsoft', href: 'https://portal.azure.com/#blade/Microsoft_AAD_RegisteredApps/ApplicationsListBlade' },
    dropbox: { vendor: 'Dropbox', href: 'https://www.dropbox.com/developers/apps' },
};

interface CloudAccount {
    account_id: string;
    provider: string;
    display_name?: string;
    sync_enabled?: boolean;
    last_synced_at?: number | null;
}

export default function CloudSetupWizard({ isOpen, onClose, onComplete, initialProvider, currentUser }: CloudSetupWizardProps) {
    const t = useTranslations('settings.cloudWizard');
    const tCommon = useTranslations('common');
    const tGeneral = useTranslations('settings.general');
    const locale = useLocale();
    const stepWords: Record<typeof STEPS[number]['id'], readonly [string, string]> = {
        intro: [t('stepIntroTitle'), t('stepIntroSubtitle')],
        connect: [t('stepConnectTitle'), t('stepConnectSubtitle')],
        complete: [t('stepCompleteTitle'), t('stepCompleteSubtitle')],
    };
    const [currentStep, setCurrentStep] = useState(0);
    const [provider, setProvider] = useState<string>('');
    const [authUrl, setAuthUrl] = useState('');
    const [accounts, setAccounts] = useState<CloudAccount[]>([]);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState('');
    const [syncLoading, setSyncLoading] = useState<string | null>(null);

    // WebDAV (Nextcloud) fields
    const [webdavUrl, setWebdavUrl] = useState('');
    const [webdavUser, setWebdavUser] = useState('');
    const [webdavPass, setWebdavPass] = useState('');

    // OAuth status
    const [oauthStatus, setOauthStatus] = useState<Record<string, boolean>>({});

    // Admin OAuth config
    const [oauthGoogleId, setOauthGoogleId] = useState('');
    const [oauthGoogleSecret, setOauthGoogleSecret] = useState('');
    const [oauthMicrosoftId, setOauthMicrosoftId] = useState('');
    const [oauthMicrosoftSecret, setOauthMicrosoftSecret] = useState('');
    const [oauthDropboxId, setOauthDropboxId] = useState('');
    const [oauthDropboxSecret, setOauthDropboxSecret] = useState('');
    const [adminSaveStatus, setAdminSaveStatus] = useState<'idle' | 'saving' | 'ok' | 'fail'>('idle');

    const fetchAccounts = async () => {
        try {
            const res = await fetch(api('api/cloud/accounts'), { credentials: 'include' });
            if (res.ok) {
                const data = await res.json().catch(() => null);
                setAccounts(data?.accounts || []);
            }
        } catch { setAccounts([]); }
    };

    const fetchOAuthStatus = async () => {
        try {
            const res = await fetch(api('api/cloud/providers'), { credentials: 'include' });
            if (res.ok) {
                const data = await res.json().catch(() => null);
                const status: Record<string, boolean> = {};
                for (const p of (data?.providers || [])) {
                    status[p.id] = p.oauth_configured;
                }
                setOauthStatus(status);
            }
        } catch { /* ignore */ }
    };

    const loadAdminConfig = async () => {
        try {
            const res = await fetch(api('api/config'), { credentials: 'include' });
            const c = await res.json().catch(() => null);
            if (res.ok && c) {
                setOauthGoogleId(displayOAuthValue(c.cloud_oauth_google_client_id, BUILTIN_GOOGLE_CLIENT_ID));
                setOauthGoogleSecret((c.cloud_oauth_google_client_secret ?? '').trim());
                setOauthMicrosoftId((c.cloud_oauth_microsoft_client_id ?? '').trim());
                setOauthMicrosoftSecret((c.cloud_oauth_microsoft_client_secret ?? '').trim());
                setOauthDropboxId((c.cloud_oauth_dropbox_client_id ?? '').trim());
                setOauthDropboxSecret((c.cloud_oauth_dropbox_client_secret ?? '').trim());
            }
        } catch { /* ignore */ }
    };

    const initialProviderHandled = React.useRef(false);

    useEffect(() => {
        if (isOpen) {
            // Reset state on open
            setAuthUrl('');
            setError('');
            setLoading(false);
            initialProviderHandled.current = false;

            const params = typeof window !== 'undefined' ? new URLSearchParams(window.location.search) : null;
            const fromOAuthSuccess = params?.get('cloud_oauth') === 'success';

            fetchOAuthStatus();
            fetchAccounts().then(() => {
                if (fromOAuthSuccess) setCurrentStep(2);
            });
            if (currentUser?.role === 'admin') loadAdminConfig();
            if (initialProvider) {
                setProvider(initialProvider);
                // If returning from OAuth success, show completion step (2); else show Connect step (1)
                setCurrentStep(fromOAuthSuccess ? 2 : 1);
            } else {
                setProvider('');
                setCurrentStep(fromOAuthSuccess ? 2 : 0);
            }
        }
    }, [isOpen, currentUser?.role, initialProvider]);

    // When opened with a specific provider, skip intro + choose steps and go straight to connect,
    // EXCEPT when returning from OAuth success: then we must NOT start OAuth again (would cause a loop)
    useEffect(() => {
        if (!isOpen || !initialProvider || initialProviderHandled.current) return;
        const params = typeof window !== 'undefined' ? new URLSearchParams(window.location.search) : null;
        if (params?.get('cloud_oauth') === 'success') return; // Coming back from callback: show completion, don't re-trigger OAuth
        initialProviderHandled.current = true;
        handleChooseProvider(initialProvider);
    }, [isOpen, initialProvider]);

    useEffect(() => {
        if (isOpen && accounts.length > 0 && currentStep === 0) setCurrentStep(2);
    }, [isOpen, accounts.length, currentStep]);

    const handleChooseProvider = (id: string) => {
        setProvider(id);
        setError('');
        const opt = PROVIDER_OPTIONS.find(p => p.id === id);
        if (!opt) return;

        if (opt.authType === 'webdav' || opt.authType === 'local') {
            setCurrentStep(1);
            return;
        }

        // OAuth flow: pass redirect_base so post-OAuth redirect matches the host (localhost vs 127.0.0.1)
        // The tab is taken now, while the click still allows one (lib/authTab.ts); the step below
        // keeps the address as a link for a browser that blocked it anyway.
        const tab = reserveAuthTab();
        setLoading(true);
        // A link from an earlier attempt must not outlive it (another provider, a failed start).
        setAuthUrl('');
        const redirectBase = typeof window !== 'undefined' ? encodeURIComponent(window.location.origin) : '';
        const startUrl = redirectBase
            ? api(`api/cloud/oauth/start?provider=${id}&redirect_base=${redirectBase}`)
            : api(`api/cloud/oauth/start?provider=${id}`);
        fetch(startUrl, { credentials: 'include' })
            .then(r => {
                // The step below explains an unconfigured provider, so the status is all the
                // catch needs; it shows the one sentence for every failed start.
                if (!r.ok) throw new Error(String(r.status));
                return r.json().catch(() => null);
            })
            .then(data => {
                const url = data?.authorization_url || '';
                setAuthUrl(url);
                setCurrentStep(1);
                if (!url) tab.cancel();
                if (url && typeof window !== 'undefined') {
                    // Open in the SYSTEM browser, not the embedded desktop (Qt) webview: Google blocks
                    // OAuth inside embedded webviews ("this browser may not be secure"), and the desktop
                    // window cannot load the https callback (self-signed cert).
                    // Losing the new tab's session cookie is fine: the loopback callback is authorized
                    // via the signed, single-use OAuth state (see oauth_session_binding loopback path).
                    tab.open(url);
                } else if (!url) {
                    setError(t('noSignInUrl'));
                }
            })
            .catch(() => {
                tab.cancel();
                setError(t('startFailed'));
                setCurrentStep(1);
            })
            .finally(() => setLoading(false));
    };

    const handleConnectWebdav = async () => {
        if (!webdavUrl.trim() || !webdavUser.trim() || !webdavPass.trim()) {
            setError(t('fieldsRequired'));
            return;
        }
        setLoading(true);
        setError('');
        try {
            const res = await fetch(api('api/cloud/accounts/webdav'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({
                    url: webdavUrl.trim(),
                    username: webdavUser.trim(),
                    password: webdavPass,
                }),
            });
            const refusal = refusalText(res.ok, await res.json().catch(() => null), t('connectFailed'));
            if (refusal) {
                setError(refusal);
                return;
            }
            await fetchAccounts();
            setWebdavUrl('');
            setWebdavUser('');
            setWebdavPass('');
            setCurrentStep(2);
        } catch {
            setError(t('connectFailed'));
        } finally { setLoading(false); }
    };

    const handleConnectICloud = async () => {
        setLoading(true);
        setError('');
        try {
            const res = await fetch(api('api/cloud/accounts/webdav'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({ url: 'local://icloud', username: 'local', password: '' }),
            });
            const refusal = refusalText(res.ok, await res.json().catch(() => null), t('icloudFailed'));
            if (refusal) {
                setError(refusal);
                return;
            }
            await fetchAccounts();
            setCurrentStep(2);
        } catch {
            setError(t('icloudFailed'));
        } finally { setLoading(false); }
    };

    const handleRemoveAccount = async (accountId: string) => {
        setError('');
        try {
            const res = await fetch(api(`api/cloud/accounts/${encodeURIComponent(accountId)}`), {
                method: 'DELETE', credentials: 'include',
            });
            const refusal = refusalText(res.ok, await res.json().catch(() => null), t('removeFailed'));
            if (refusal) {
                setError(refusal);
                return;
            }
            await fetchAccounts();
        } catch {
            setError(t('removeFailed'));
        }
    };

    const handleTriggerSync = async (accountId: string) => {
        setSyncLoading(accountId);
        setError('');
        try {
            const res = await fetch(api(`api/cloud/accounts/${encodeURIComponent(accountId)}/sync`), {
                method: 'POST', credentials: 'include',
            });
            const body = await res.json().catch(() => null);
            // The route answers 200 with `ok: false` for a sync that failed. With its own `error`
            // the run threw and saved no time, so that is a refusal and the line keeps the last
            // good time. Without one some files failed while the run's time was saved, so the
            // accounts are reloaded and the banner says so.
            const failed = res.ok && body?.ok === false;
            if (failed && !body?.error) {
                setError(t('syncPartial'));
                await fetchAccounts();
                return;
            }
            const refusal = refusalText(res.ok && !failed, failed ? { detail: body?.error } : body, t('syncFailed'));
            if (refusal) setError(refusal);
            else await fetchAccounts();
        } catch { setError(t('syncFailed')); }
        finally { setSyncLoading(null); }
    };

    const handleSaveAdminOAuth = async () => {
        setAdminSaveStatus('saving');
        try {
            const res = await fetch(api('api/config'), {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({
                    cloud_oauth_google_client_id: oauthGoogleId.trim(),
                    cloud_oauth_google_client_secret: oauthGoogleSecret.trim(),
                    cloud_oauth_microsoft_client_id: oauthMicrosoftId.trim(),
                    cloud_oauth_microsoft_client_secret: oauthMicrosoftSecret.trim(),
                    cloud_oauth_dropbox_client_id: oauthDropboxId.trim(),
                    cloud_oauth_dropbox_client_secret: oauthDropboxSecret.trim(),
                }),
            });
            if (!res.ok) {
                setAdminSaveStatus('fail');
                return;
            }
            setAdminSaveStatus('ok');
            fetchOAuthStatus();
        } catch {
            setAdminSaveStatus('fail');
        }
    };

    const handleFinish = () => {
        onComplete?.();
        onClose();
    };

    const prevStep = () => {
        if (currentStep === 2) { setCurrentStep(1); setProvider(''); return; }
        if (currentStep > 0) { if (currentStep === 1) setProvider(''); setCurrentStep(currentStep - 1); }
    };

    const handleNextClick = () => {
        if (currentStep === 0) { setCurrentStep(1); return; }
        if (currentStep === 1 && provider === 'nextcloud') { handleConnectWebdav(); return; }
        if (currentStep === 1 && provider === 'icloud') { handleConnectICloud(); return; }
        if (currentStep < STEPS.length - 1) setCurrentStep(currentStep + 1);
    };

    const dialogRef = useRef<HTMLDivElement>(null);
    useDialogFocus(dialogRef, isOpen);

    if (!isOpen) return null;

    const providerOpt = PROVIDER_OPTIONS.find(p => p.id === provider);
    const oauthApp = provider in OAUTH_CREDENTIALS ? OAUTH_CREDENTIALS[provider as OAuthProvider] : undefined;
    // The admin form's two fields per vendor; the labels are the Settings form's, for the same keys.
    const oauthFields: Record<OAuthProvider, {
        idLabel: string; id: string; setId: (v: string) => void;
        secretLabel: string; secret: string; setSecret: (v: string) => void;
    }> = {
        google_drive: {
            idLabel: tGeneral('googleClientId'), id: oauthGoogleId, setId: setOauthGoogleId,
            secretLabel: tGeneral('googleClientSecret'), secret: oauthGoogleSecret, setSecret: setOauthGoogleSecret,
        },
        onedrive: {
            idLabel: tGeneral('microsoftClientId'), id: oauthMicrosoftId, setId: setOauthMicrosoftId,
            secretLabel: tGeneral('microsoftClientSecret'), secret: oauthMicrosoftSecret, setSecret: setOauthMicrosoftSecret,
        },
        dropbox: {
            idLabel: tGeneral('dropboxAppKey'), id: oauthDropboxId, setId: setOauthDropboxId,
            secretLabel: tGeneral('dropboxAppSecret'), secret: oauthDropboxSecret, setSecret: setOauthDropboxSecret,
        },
    };
    const fields = oauthApp ? oauthFields[provider as OAuthProvider] : undefined;
    const isNextDisabled =
        (currentStep === 1 && !provider) ||
        (currentStep === 1 && provider === 'nextcloud' && (!webdavUrl.trim() || !webdavUser.trim() || !webdavPass.trim())) ||
        loading;

    return (
        <div ref={dialogRef} role="dialog" aria-labelledby="cloud-setup-title" aria-modal="true" tabIndex={-1} className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 backdrop-blur-sm max-md:p-0 focus:outline-none">
            <div className="bg-white rounded-2xl shadow-2xl w-full max-w-2xl mx-4 overflow-hidden border border-gray-200 max-md:max-w-none max-md:mx-0 max-md:h-[100dvh] max-md:rounded-none max-md:border-0 max-md:flex max-md:flex-col">
                {/* Header */}
                <div className="flex items-center justify-between p-6 border-b border-gray-200 bg-gray-50 max-md:p-4 max-md:shrink-0">
                    <div className="flex items-center gap-3">
                        <div className="w-10 h-10 rounded-xl bg-gray-900 dark:bg-[#2e2e2e] flex items-center justify-center">
                            <Cloud className="w-5 h-5 text-white" />
                        </div>
                        <div>
                            <h2 id="cloud-setup-title" className="text-xl font-bold text-gray-900">{stepWords[STEPS[currentStep].id][0]}</h2>
                            <p className="text-sm text-gray-500">{stepWords[STEPS[currentStep].id][1]}</p>
                        </div>
                    </div>
                    <button onClick={onClose} aria-label={tCommon('close')} className="p-2 hover:bg-gray-200 rounded-lg transition-colors">
                        <X className="w-5 h-5 text-gray-500" />
                    </button>
                </div>

                <div className="px-6 pt-4 pb-1">
                    <SetupStepper steps={STEPS.length} current={currentStep} />
                </div>

                {/* Content */}
                <div className="p-6 min-h-[350px] max-md:min-h-0 max-md:flex-1 max-md:overflow-y-auto max-md:p-4">
                    {error && (
                        <div className="mb-4 p-3 rounded-lg bg-red-50 border border-red-200 flex items-center gap-2 text-red-700 text-sm">
                            <AlertCircle className="w-4 h-4 shrink-0" />
                            {error}
                        </div>
                    )}

                    {/* Step 0: Intro */}
                    {currentStep === 0 && (
                        <div className="space-y-6">
                            <div className="text-center py-8">
                                <div className="w-20 h-20 mx-auto rounded-2xl bg-gray-900 dark:bg-[#2e2e2e] flex items-center justify-center mb-4">
                                    <Cloud className="w-10 h-10 text-white" />
                                </div>
                                <h3 className="text-2xl font-bold text-gray-900 mb-2">{t('introHeading')}</h3>
                                <p className="text-gray-500 max-w-md mx-auto">{t('introBody')}</p>
                            </div>
                            <div className="grid grid-cols-2 gap-4 max-md:grid-cols-1">
                                <div className="p-4 rounded-xl bg-gray-50 border border-gray-200">
                                    <Shield className="w-8 h-8 text-green-600 mb-2" />
                                    <h4 className="font-semibold text-gray-900">{t('secureTitle')}</h4>
                                    <p className="text-sm text-gray-500">{t('secureDesc')}</p>
                                </div>
                                <div className="p-4 rounded-xl bg-gray-50 border border-gray-200">
                                    <FolderSync className="w-8 h-8 text-gray-700 mb-2" />
                                    <h4 className="font-semibold text-gray-900">{t('uploadTitle')}</h4>
                                    <p className="text-sm text-gray-500">{t('uploadDesc', { button: t('syncNow') })}</p>
                                </div>
                            </div>
                        </div>
                    )}

                    {/* Step 1: Connect */}
                    {currentStep === 1 && providerOpt?.authType === 'oauth' && (
                        <div className="space-y-6">
                            <h3 className="text-lg font-semibold text-gray-900">{t('signInHeading', { provider: providerOpt.name })}</h3>
                            {authUrl ? (
                                <>
                                    <p className="text-sm text-gray-600">{t('browserOpened')}</p>
                                    <a href={authUrl} target="_blank" rel="noopener noreferrer"
                                        className="inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-gray-900 text-white text-sm font-medium hover:bg-gray-800 dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none">
                                        <ExternalLink className="w-4 h-4" />
                                        {tCommon('openSignInPage')}
                                    </a>
                                    <button onClick={() => fetchAccounts()}
                                        className="block w-full py-2 text-sm text-gray-600 hover:text-gray-900 border border-gray-200 rounded-lg">
                                        {t('signedInRefresh')}
                                    </button>
                                </>
                            ) : currentUser?.role === 'admin' && oauthApp && fields ? (
                                <>
                                    <p className="text-sm text-gray-600">
                                        {t('notConfiguredAdmin', { provider: providerOpt.name, vendor: oauthApp.vendor })}
                                    </p>
                                    <a href={oauthApp.href} target="_blank" rel="noopener noreferrer"
                                        className="inline-flex items-center gap-2 text-sm text-blue-600 hover:text-blue-800">
                                        <ExternalLink className="w-4 h-4" />
                                        {t('credentialsLink', { vendor: oauthApp.vendor })}
                                    </a>
                                    <div className="space-y-3">
                                        <div>
                                            <label className="block text-sm font-medium text-gray-700 mb-1">{fields.idLabel}</label>
                                            <input type="text" value={fields.id} onChange={e => { fields.setId(e.target.value); setAdminSaveStatus('idle'); }}
                                                placeholder={oauthApp.idPlaceholder}
                                                className="w-full px-4 py-3 rounded-xl border border-gray-300 text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400" />
                                        </div>
                                        <div>
                                            <label className="block text-sm font-medium text-gray-700 mb-1">{fields.secretLabel}</label>
                                            <input type="password" value={fields.secret} onChange={e => { fields.setSecret(e.target.value); setAdminSaveStatus('idle'); }}
                                                className="w-full px-4 py-3 rounded-xl border border-gray-300 text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400" />
                                        </div>
                                    </div>
                                    <div className="flex items-center gap-2 flex-wrap">
                                        <button onClick={handleSaveAdminOAuth} disabled={adminSaveStatus === 'saving'}
                                            className="px-4 py-2 rounded-xl text-sm font-medium bg-gray-900 text-white hover:bg-gray-800 disabled:opacity-50 dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none">
                                            {adminSaveStatus === 'saving' ? <Loader2 className="w-4 h-4 animate-spin inline" /> : tCommon('save')}
                                        </button>
                                        {adminSaveStatus === 'ok' && (
                                            <button onClick={() => { setError(''); handleChooseProvider(provider); }}
                                                className="px-4 py-2 rounded-xl text-sm font-medium border border-gray-300 text-gray-700 hover:bg-gray-50">
                                                {t('retrySignIn')}
                                            </button>
                                        )}
                                        {adminSaveStatus === 'ok' && <span className="text-sm text-green-600">{t('saved')}</span>}
                                        {adminSaveStatus === 'fail' && <span className="text-sm text-red-600">{t('saveFailed')}</span>}
                                    </div>
                                </>
                            ) : (
                                <div className="flex flex-col gap-2 text-sm text-amber-700 bg-amber-50 border border-amber-200 rounded-xl p-4">
                                    <div className="flex items-center gap-2">
                                        <AlertCircle className="w-5 h-5 flex-shrink-0" />
                                        <span className="font-medium">{t('notConfiguredTitle')}</span>
                                    </div>
                                    <p>{t('askAdmin', { provider: providerOpt.name })}</p>
                                </div>
                            )}
                        </div>
                    )}

                    {currentStep === 1 && provider === 'nextcloud' && (
                        <div className="space-y-6">
                            <h3 className="text-lg font-semibold text-gray-900">{t('nextcloudHeading')}</h3>
                            <p className="text-sm text-gray-600 bg-gray-50 p-3 rounded-lg border border-gray-200">
                                {t.rich('nextcloudIntro', { strong: (chunks) => <strong>{chunks}</strong> })}
                            </p>
                            <a href="https://docs.nextcloud.com/server/stable/user_manual/en/user_2fa.html#device-tokens" target="_blank" rel="noopener noreferrer"
                                className="inline-flex items-center gap-2 text-sm text-blue-600 hover:text-blue-800">
                                <ExternalLink className="w-4 h-4" />
                                {t('appPasswordLink')}
                            </a>
                            <div className="space-y-3">
                                <div>
                                    <label className="block text-sm font-medium text-gray-700 mb-1">{t('serverUrl')}</label>
                                    <input type="url" value={webdavUrl} onChange={e => setWebdavUrl(e.target.value)}
                                        placeholder="https://cloud.example.com"
                                        className="w-full px-4 py-3 rounded-xl border border-gray-300 text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400" />
                                </div>
                                <div>
                                    <label className="block text-sm font-medium text-gray-700 mb-1">{t('username')}</label>
                                    <input type="text" value={webdavUser} onChange={e => setWebdavUser(e.target.value)}
                                        placeholder={t('usernamePlaceholder')}
                                        className="w-full px-4 py-3 rounded-xl border border-gray-300 text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400" />
                                </div>
                                <div>
                                    <label className="block text-sm font-medium text-gray-700 mb-1">{t('appPassword')}</label>
                                    <input type="password" value={webdavPass} onChange={e => setWebdavPass(e.target.value)}
                                        placeholder="••••••••"
                                        className="w-full px-4 py-3 rounded-xl border border-gray-300 text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400" />
                                </div>
                            </div>
                        </div>
                    )}

                    {currentStep === 1 && provider === 'icloud' && (
                        <div className="space-y-6">
                            <h3 className="text-lg font-semibold text-gray-900">{ICLOUD_DRIVE}</h3>
                            <p className="text-sm text-gray-600 bg-amber-50 p-4 rounded-xl border border-amber-200">
                                {t.rich('icloudBody', { strong: (chunks) => <strong>{chunks}</strong> })}
                            </p>
                            <p className="text-sm text-gray-500">{t('icloudFolder')}</p>
                        </div>
                    )}

                    {currentStep === 1 && !provider && (
                        <div className="space-y-4">
                            <p className="text-sm text-gray-600">{t('chooseProvider')}</p>
                            <div className="flex flex-wrap gap-2">
                                {PROVIDER_OPTIONS.map((p) => {
                                    const Icon = p.icon;
                                    return (
                                        <button
                                            key={p.id}
                                            onClick={() => handleChooseProvider(p.id)}
                                            disabled={loading}
                                            className={cn(
                                                "flex items-center gap-2 px-4 py-2 rounded-xl border text-sm font-medium transition-colors",
                                                "border-gray-200 hover:border-gray-300 hover:bg-gray-50",
                                                loading && "opacity-60 cursor-not-allowed"
                                            )}
                                        >
                                            <div className={cn("w-8 h-8 rounded-lg flex items-center justify-center text-white", p.iconColor)}>
                                                <Icon className="w-4 h-4" />
                                            </div>
                                            {p.name}
                                            {loading && provider === p.id && <Loader2 className="w-4 h-4 animate-spin" />}
                                        </button>
                                    );
                                })}
                            </div>
                        </div>
                    )}

                    {/* Step 2: Complete / Manage */}
                    {currentStep === 2 && (
                        <div className="space-y-6">
                            {accounts.length === 0 ? (
                                <p className="text-gray-500 text-sm">{t('noAccounts')}</p>
                            ) : (
                                <ul className="space-y-2">
                                    {accounts.map((a) => {
                                        const opt = PROVIDER_OPTIONS.find(p => p.id === a.provider);
                                        const Icon = opt?.icon || Cloud;
                                        return (
                                            <li key={a.account_id} className="p-4 rounded-xl border border-gray-200 bg-white shadow-sm">
                                                <div className="flex items-center justify-between">
                                                    <div className="flex items-center gap-3">
                                                        <div className={cn("w-10 h-10 rounded-lg flex items-center justify-center text-white", opt?.iconColor || "bg-gray-900 dark:bg-[#2e2e2e]")}>
                                                            <Icon className="w-5 h-5" />
                                                        </div>
                                                        <div>
                                                            <span className="font-medium text-gray-900">{a.display_name || a.account_id}</span>
                                                            <span className="ml-2 text-xs text-gray-500">{opt?.name || a.provider}</span>
                                                            <p className="text-xs text-gray-500">
                                                                {a.last_synced_at
                                                                    ? t('lastSync', { when: agoPhrase(a.last_synced_at, Date.now(), locale) })
                                                                    : t('neverSynced')}
                                                            </p>
                                                        </div>
                                                    </div>
                                                    <div className="flex items-center gap-2">
                                                        <button onClick={() => handleTriggerSync(a.account_id)}
                                                            disabled={syncLoading === a.account_id}
                                                            className="p-2 hover:bg-gray-100 rounded-lg transition-colors"
                                                            aria-label={t('syncNow')} title={t('syncNow')}>
                                                            {syncLoading === a.account_id
                                                                ? <Loader2 className="w-4 h-4 animate-spin text-gray-400" />
                                                                : <RefreshCw className="w-4 h-4 text-gray-500" />}
                                                        </button>
                                                        <button onClick={() => handleRemoveAccount(a.account_id)}
                                                            className="p-2 hover:bg-red-50 rounded-lg transition-colors group"
                                                            aria-label={t('disconnect')} title={t('disconnect')}>
                                                            <Trash2 className="w-4 h-4 text-gray-400 group-hover:text-red-500" />
                                                        </button>
                                                    </div>
                                                </div>
                                            </li>
                                        );
                                    })}
                                </ul>
                            )}
                            <button
                                onClick={() => { setCurrentStep(1); setError(''); setProvider(''); }}
                                className="w-full py-2 rounded-xl border border-gray-200 text-sm font-medium text-gray-700 hover:bg-gray-50">
                                {accounts.length ? t('addAnother') : t('addAccount')}
                            </button>
                        </div>
                    )}
                </div>

                {/* Footer */}
                <div className="flex items-center justify-between p-6 border-t border-gray-200 bg-gray-50 max-md:p-4 max-md:shrink-0">
                    <button
                        onClick={prevStep}
                        disabled={currentStep === 0}
                        className={cn(
                            "flex items-center gap-2 px-4 py-2 rounded-lg transition-colors",
                            currentStep === 0 ? "text-gray-300 cursor-not-allowed" : "text-gray-600 hover:bg-gray-200"
                        )}>
                        <ChevronLeft className="w-4 h-4" />
                        {tCommon('back')}
                    </button>

                    {currentStep < STEPS.length - 1 ? (
                        <button
                            onClick={handleNextClick}
                            disabled={isNextDisabled}
                            className={cn(
                                "flex items-center gap-2 px-6 py-2 rounded-lg font-medium transition-colors",
                                !isNextDisabled ? "bg-gray-900 hover:bg-gray-800 text-white dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none" : "bg-gray-200 text-gray-400 cursor-not-allowed"
                            )}>
                            {loading && <Loader2 className="w-4 h-4 animate-spin" />}
                            {currentStep === 1 && provider === 'nextcloud' ? t('connect') :
                             currentStep === 1 && provider === 'icloud' ? t('enable') : tCommon('next')}
                            <ChevronRight className="w-4 h-4" />
                        </button>
                    ) : (
                        <button
                            onClick={handleFinish}
                            className="flex items-center gap-2 px-6 py-2 rounded-lg font-medium bg-green-500 hover:bg-green-600 text-white transition-colors">
                            <CheckCircle2 className="w-4 h-4" />
                            {t('finish')}
                        </button>
                    )}
                </div>
            </div>
        </div>
    );
}
