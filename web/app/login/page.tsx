'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

import React, { useState, useEffect } from 'react';
import { useRouter } from 'next/navigation';
import { forgetWorkflowState } from '@/components/workflows/stores/workflowStore';
import { motion, AnimatePresence } from 'framer-motion';
import {
    User, Lock, Eye, EyeOff, ArrowRight, ShieldCheck,
    Smartphone, CheckCircle, Check, Copy, Globe, KeyRound, ExternalLink,
    Zap, Cpu, HardDrive, Sun, Moon, SunMoon, Bot, Dices, Info
} from 'lucide-react';
import { useTranslations, useLocale } from 'next-intl';
import { copyText } from '@/lib/clipboard';
import SoulWizard from '@/components/SoulWizard';
import { cn } from '@/lib/utils';
import { getApiBase } from '@/lib/utils';
import { retryAfterSeconds, retryWhen } from '@/lib/retryAfter';
import { MIN_PASSWORD_LEN } from '@/lib/passwordPolicy';
import { codedText, knowsCode } from '@/lib/apiRefusal';
import { clearOwnSignOut } from '@/lib/ownSignOut';
import { resetCommand } from '@/lib/resetCommand';
import { AgentAvatar } from '@/components/AgentAvatar';
import BackupCodes from '@/components/BackupCodes';
import { useLocaleStore } from '@/lib/localeStore';
import { veylloDashboardUrl } from '@/lib/veyllo';
import { StepCircle, StepConnector } from '@/components/connections/SetupWizardShell';
import { useThemeStore } from '@/lib/themeStore';
import { languages } from '@/lib/languages';
import EngineChoice, { type EngineId } from '@/components/settings/EngineChoice';

// On the 2FA step, the agent "wakes up" (materialises + the eye opens) where the logo would be, then
// settles into the patient `waiting` loop. `lite` keeps it leak-safe (no border-radius morph).
function WakingAvatar() {
    const [mode, setMode] = useState<'waking' | 'waiting'>('waking');
    useEffect(() => {
        const t = setTimeout(() => setMode('waiting'), 1500);
        return () => clearTimeout(t);
    }, []);
    return (
        <div className="w-20 h-20 mx-auto mb-4 flex items-center justify-center">
            <div style={{ transform: 'scale(2)' }}><AgentAvatar mode={mode} lite /></div>
        </div>
    );
}

// Where users create a Veyllo API key (marketing site; the key is *validated* against veyllo_base_url).

// The progress bar alternates circle / connector / circle, so the circles sit in the ODD
// grid columns and a label belongs under column 2*idx+1. Tailwind only emits classes it
// finds as literals in the source, so the mapping is spelled out rather than computed -
// and it has one entry per step, which is what keeps it honest: adding a sixth step
// without widening this list (and the grid template below it) drops the label into the
// wrong column. The list and `grid-cols-[...]` must be grown together.
const STEP_LABEL_COLUMNS = ['col-start-1', 'col-start-3', 'col-start-5', 'col-start-7', 'col-start-9'];

export default function LoginPage() {
    const router = useRouter();
    // Default to login; only show wizard when API explicitly says needs_setup: true (no admin yet)
    const [step, setStep] = useState<'login' | '2fa' | 'new_password' | 'backup_codes' | 'language' | 'theme' | 'phone_notice' | 'create_admin' | 'agent_name' | 'soul_wizard' | 'veyllo_api' | 'setup_2fa'>('login');
    const [username, setUsername] = useState('');
    const [password, setPassword] = useState('');
    const [confirmPassword, setConfirmPassword] = useState('');
    const [showPassword, setShowPassword] = useState(false);
    const [rememberMe, setRememberMe] = useState(false);
    const [isLoading, setIsLoading] = useState(false);
    const [checkingSetup, setCheckingSetup] = useState(true);
    const [dbStarting, setDbStarting] = useState(false);
    const [tempToken, setTempToken] = useState<string | null>(null);
    const [twoFACode, setTwoFACode] = useState('');
    // The code field takes one of the saved backup codes instead of the app's six digits.
    const [withBackupCode, setWithBackupCode] = useState(false);
    const [backupCodes, setBackupCodes] = useState<string[]>([]);
    // The codes came at the end of the first setup: its progress and subtitle stay.
    const [codesInSetup, setCodesInSetup] = useState(false);
    const [newPasswordError, setNewPasswordError] = useState<string | null>(null);
    const [qrCodeBase64, setQrCodeBase64] = useState<string | null>(null);
    const [twoFASecret, setTwoFASecret] = useState<string | null>(null);
    const [secretCopied, setSecretCopied] = useState(false);
    const [loginError, setLoginError] = useState<string | null>(null);
    const [twoFAError, setTwoFAError] = useState<string | null>(null);
    const [bootstrapError, setBootstrapError] = useState<string | null>(null);
    const [createAdminSubStep, setCreateAdminSubStep] = useState<'setup_code' | 'username' | 'password'>('username');
    // A browser that is not on the machine VAF runs on must bring the first-run setup code
    // (`vaf setup code` in a terminal there); the server says so in /needs-setup. The code
    // is checked at /api/auth/setup-code before the rest is typed, and travels with the
    // bootstrap, which checks it again.
    const [setupCodeRequired, setSetupCodeRequired] = useState(false);
    const [setupCode, setSetupCode] = useState('');
    const [setupCodeError, setSetupCodeError] = useState<string | null>(null);
    // The agent's name, asked the way the terminal setup asks it: an empty field
    // takes the suggestion, and the suggestion comes from the SERVER (needs-setup: the
    // name the agent has already, else a made-up one), so its shape is never duplicated
    // in JavaScript.
    const [agentName, setAgentName] = useState('');
    const [agentNameSuggestion, setAgentNameSuggestion] = useState('');
    // inference_profile from /needs-setup: "api" means skipping the key leaves no local
    // model to fall back on (vaf/core/inference_profile.py).
    const [setupProfile, setSetupProfile] = useState<string>('local');
    // The vLLM verdict's class from /needs-setup (level and code, no GPU name) and the engine
    // the person picked on the Veyllo step. Kept in sessionStorage for a resumed onboarding:
    // /needs-setup stops answering once the admin exists.
    const [setupVllm, setSetupVllm] = useState<{ level: string; code: string } | null>(null);
    const [engineChoice, setEngineChoiceState] = useState<EngineId>('llama');
    const setEngineChoice = (engine: EngineId) => {
        setEngineChoiceState(engine);
        try { sessionStorage.setItem('vaf_onboarding_engine', engine); } catch { /* private mode */ }
    };
    // After the first render (sessionStorage is the browser's): a resumed onboarding keeps them.
    useEffect(() => {
        try {
            const kept = JSON.parse(sessionStorage.getItem('vaf_onboarding_vllm') || 'null');
            if (kept && typeof kept.level === 'string') setSetupVllm(kept);
            if (sessionStorage.getItem('vaf_onboarding_engine') === 'vllm') setEngineChoiceState('vllm');
        } catch { /* nothing kept */ }
    }, []);
    const [pendingSoul, setPendingSoul] = useState<string | null>(null);
    const [onboardingConfig, setOnboardingConfig] = useState<Record<string, unknown>>({});
    const [backendUnreachable, setBackendUnreachable] = useState(false);
    const [veylloKey, setVeylloKey] = useState('');
    const [veylloTesting, setVeylloTesting] = useState(false);
    const [veylloError, setVeylloError] = useState<string | null>(null);
    const t = useTranslations('onboarding');
    const tEngine = useTranslations('localEngine');
    // The login and boot surfaces are their own namespace: they render before a
    // language has been chosen and long after onboarding is over.
    const tAuth = useTranslations('auth');
    const tAccount = useTranslations('account');
    const tNames = useTranslations('accountNames');
    const tCommon = useTranslations('common');
    const locale = useLocale();
    // A held sign-in (429) in the reader's language, with the wait the server sent.
    const heldText = (res: Response) =>
        tCommon('tooManyAttempts', { when: retryWhen(retryAfterSeconds(res), locale) });
    // What a refused second-factor answer means: held, the step ran out, a code used once
    // already, or simply a wrong code.
    const codeErrorText = (res: Response, data: { code?: string; detail?: string }) => {
        if (res.status === 429) return heldText(res);
        if (data?.code === 'keys_unavailable') return tCommon('keysUnavailable');
        if (data?.code === 'sign_in_expired') return tAuth('signInExpired');
        if (data?.code === 'code_spent') return tAuth('codeSpent');
        if (data?.code === 'backup_code_spent') return tAuth('backupCodeSpent');
        if (res.status === 401) return tAuth('invalidCode');
        return (data?.detail as string) || tAuth('invalidCode');
    };
    // The sign-in is complete and the cookie is set. Backup codes come once, in that answer, so
    // they are shown before the page leaves. A full load, not the client router: `/` may be an
    // interface of someone else's (vaf server ui set).
    const enter = (data: { backup_codes?: unknown }) => {
        clearOwnSignOut();
        const codes = Array.isArray(data?.backup_codes) ? data.backup_codes.map(String) : [];
        if (codes.length === 0) {
            window.location.replace(`${window.location.origin}/`);
            return;
        }
        setBackupCodes(codes);
        setStep('backup_codes');
        setIsLoading(false);
    };
    // The password is one an administrator set: the sign-in goes on only after a new one, and the
    // refusal carries the token for that step. False for every other refusal.
    const askedForNewPassword = (data: { code?: string; temp_token?: string }) => {
        if (data?.code !== 'password_change_required' || !data.temp_token) return false;
        setTempToken(data.temp_token);
        setPassword('');
        setConfirmPassword('');
        setShowPassword(false);
        setNewPasswordError(null);
        setStep('new_password');
        setIsLoading(false);
        return true;
    };
    const backToLogin = () => {
        setStep('login');
        setTwoFACode('');
        setTwoFAError(null);
        setWithBackupCode(false);
        setPassword('');
        setConfirmPassword('');
    };
    // Set when another window sent us here because the session ended (?reason=ended).
    const [endedNotice, setEndedNotice] = useState(false);
    useEffect(() => {
        if (typeof window === 'undefined') return;
        if (new URLSearchParams(window.location.search).get('reason') === 'ended') setEndedNotice(true);
    }, []);
    const setLocale = useLocaleStore((s) => s.setLocale);
    const currentLocale = useLocaleStore((s) => s.locale);
    const theme = useThemeStore((s) => s.theme);
    const setTheme = useThemeStore((s) => s.setTheme);
    const initTheme = useThemeStore((s) => s.init);
    useEffect(() => { initTheme(); }, [initTheme]);
    // The workflow panel the tab kept (sessionStorage) belongs to whoever signed in before: a
    // session that ran out reaches this page through the page gate, past the app's own clearing.
    useEffect(() => { forgetWorkflowState(); }, []);

    useEffect(() => {
        // Empty string = same-origin /api: the backend itself, or the HTTPS proxy (e.g. https://localhost:8443).
        const apiPrefix = getApiBase() || '';
        setBackendUnreachable(false);
        let cancelled = false; // effect cleanup: stops the needs-setup polling below

        // Poll /needs-setup until the backend gives a definitive answer. While the database
        // is still booting the endpoint returns 503 (a first Docker/WSL2 start can take
        // minutes); treating that like an error would hide the first-run setup wizard and
        // render the login form on a fresh install.
        const checkSetup = (attempt: number) => {
            if (cancelled) return;
            const retry = () => {
                if (attempt < 200) {
                    window.setTimeout(() => checkSetup(attempt + 1), 3000);
                } else {
                    // ~10 min without a definitive answer: show login, but keep polling
                    // quietly so an unusually slow first provision still lands in the wizard.
                    setDbStarting(false);
                    setCheckingSetup(false);
                    window.setTimeout(() => checkSetup(attempt + 1), 10000);
                }
            };
            fetch(`${apiPrefix}/api/auth/needs-setup?present_name=true`, { credentials: 'include', cache: 'no-store' })
                .then((res) => {
                    if (cancelled) return;
                    // 503 = DB still booting; other 5xx = backend/proxy not fully up yet
                    // (the backend can bind its port seconds after the frontend serves).
                    // Both are transient during startup - never settle on the login form here.
                    if (res.status === 503 || res.status >= 500) {
                        if (attempt < 200) setDbStarting(res.status === 503);
                        retry();
                        return;
                    }
                    const done = () => {
                        setDbStarting(false);
                        setCheckingSetup(false);
                    };
                    if (!res.ok) { done(); return; } // 404 (legacy backend) or client error -> login
                    res.json()
                        .then((data) => {
                            if (!cancelled && data?.needs_setup === true) {
                                // Clear anything typed into the login form meanwhile: the same
                                // state fields feed the wizard's admin-creation step.
                                setUsername('');
                                setPassword('');
                                setConfirmPassword('');
                                setLoginError(null);
                                if (typeof data?.agent_name_suggestion === 'string') {
                                    setAgentNameSuggestion(data.agent_name_suggestion);
                                }
                                const codeRequired = data?.setup_code_required === true;
                                setSetupCodeRequired(codeRequired);
                                setCreateAdminSubStep(codeRequired ? 'setup_code' : 'username');
                                if (typeof data?.inference_profile === 'string') {
                                    setSetupProfile(data.inference_profile);
                                    // Kept for a resumed onboarding whose profile request fails.
                                    sessionStorage.setItem('vaf_onboarding_profile', data.inference_profile);
                                }
                                if (data?.vllm_support && typeof data.vllm_support.level === 'string') {
                                    const verdict = { level: String(data.vllm_support.level), code: String(data.vllm_support.code || '') };
                                    setSetupVllm(verdict);
                                    sessionStorage.setItem('vaf_onboarding_vllm', JSON.stringify(verdict));
                                }
                                sessionStorage.setItem('vaf_onboarding', 'true');
                                setStep('language');
                            }
                            done();
                        })
                        .catch(done);
                })
                .catch(() => {
                    // Network error (backend not listening yet): transient during startup,
                    // retry instead of settling on the login form.
                    if (cancelled) return;
                    retry();
                });
        };
        // The HttpOnly cookie is the browser's only credential, the same authority the
        // server-side page gate (vaf/harness/ui_bundle.py) routes pages on. When this bounce decision used a
        // different one (a token copy in the page's storage while the cookie had expired),
        // /login and / disagreed forever and the window navigation-looped until Chromium
        // throttled it (live incident 2026-07-22).
        fetch(`${apiPrefix}/api/auth/me`, {
            credentials: 'include',
            cache: 'no-store',
            headers: { 'Cache-Control': 'no-cache' },
        })
            .then((res) => {
                if (res.ok) {
                    // If we're in the middle of onboarding (e.g. refresh after 2FA), stay and show Soul/Connections
                    if (typeof window !== 'undefined' && sessionStorage.getItem('vaf_onboarding') === 'true') {
                        const savedStep = sessionStorage.getItem('vaf_onboarding_step') as 'soul_wizard' | 'veyllo_api' | null;
                        // The resumed steps need the profile as the first visit had it, but
                        // /needs-setup stops answering it once the admin exists; the admin's own
                        // endpoint does. The step waits for it, so a Lean installation never
                        // flashes the local texts.
                        // Bounded: a request that never answers would hold the step back for good.
                        const profileAbort = new AbortController();
                        const profileTimer = window.setTimeout(() => profileAbort.abort(), 5000);
                        fetch(`${apiPrefix}/api/system/inference-profile`, {
                            credentials: 'include', cache: 'no-store', signal: profileAbort.signal,
                        })
                            .then((r) => (r.ok ? r.json() : null))
                            .then((d) => {
                                if (cancelled) return;
                                if (typeof d?.profile === 'string') {
                                    setSetupProfile(d.profile);
                                    return;
                                }
                                throw new Error('no profile');
                            })
                            .catch(() => {
                                // The request failed: the profile the first visit was told
                                // decides, not the 'local' default.
                                const kept = sessionStorage.getItem('vaf_onboarding_profile');
                                if (!cancelled && kept) setSetupProfile(kept);
                            })
                            .finally(() => {
                                window.clearTimeout(profileTimer);
                                if (cancelled) return;
                                setStep(savedStep === 'veyllo_api' ? 'veyllo_api' : 'soul_wizard');
                                setCheckingSetup(false);
                            });
                        return;
                    }
                    // Circuit breaker: if we land on /login and bounce to / repeatedly within a
                    // short window, the server gate and this check disagree (split auth state).
                    // A third bounce stays on the form instead of looping - never trap the user.
                    if (typeof window !== 'undefined') {
                        let bounce = { n: 0, t: 0 };
                        try { bounce = JSON.parse(sessionStorage.getItem('vaf_login_bounce') || '{"n":0,"t":0}'); } catch { /* corrupt = reset */ }
                        const now = Date.now();
                        if (now - bounce.t > 15000) bounce = { n: 0, t: now };
                        if (bounce.n >= 2) {
                            sessionStorage.removeItem('vaf_login_bounce');
                            setCheckingSetup(false);
                            return;
                        }
                        sessionStorage.setItem('vaf_login_bounce', JSON.stringify({ n: bounce.n + 1, t: bounce.t || now }));
                    }
                    // Full navigation so the dashboard mounts with the cookie exactly as on a refresh (avoids client-only transition loops).
                    if (typeof window !== 'undefined') {
                        window.location.replace(`${window.location.origin}/`);
                    } else {
                        router.replace('/');
                    }
                    return; // Stop further checks
                }

                // Not signed in: is this a first run?
                checkSetup(0);
            })
            .catch(() => {
                setCheckingSetup(false);
                setBackendUnreachable(true);
            });
        return () => { cancelled = true; };
    }, []);

    // During onboarding, onboardingConfig is built up in state (no API call without auth).

    // The first-run setup code, checked before anything else is typed: a wrong one is said
    // under the field, a held address (429) in the server's own words.
    const handleSetupCodeStep = async (e: React.FormEvent) => {
        e.preventDefault();
        if (!setupCode.trim()) return;
        setIsLoading(true);
        setSetupCodeError(null);
        try {
            const res = await fetch(`${getApiBase()}/api/auth/setup-code`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({ code: setupCode.trim() }),
            });
            const data = await res.json().catch(() => ({}));
            if (res.ok) {
                // The name the agent has already is told to a browser with the code only.
                if (typeof data?.agent_name_suggestion === 'string' && data.agent_name_suggestion) {
                    setAgentNameSuggestion(data.agent_name_suggestion);
                }
                setCreateAdminSubStep('username');
            } else if (res.status === 401) {
                setSetupCodeError(t('errSetupCode'));
            } else {
                setSetupCodeError(res.status === 429 ? heldText(res) : ((data?.detail as string) || t('connectionFailed')));
            }
        } catch {
            setSetupCodeError(t('connectionFailed'));
        }
        setIsLoading(false);
    };

    const handleBootstrapPasswordStep = (e: React.FormEvent) => {
        e.preventDefault();
        if (!password || password !== confirmPassword) {
            setBootstrapError(password !== confirmPassword ? t('errPwMismatch') : t('errPwEnter'));
            return;
        }
        if (password.length < MIN_PASSWORD_LEN) {
            setBootstrapError(t('errPwShort', { n: MIN_PASSWORD_LEN }));
            return;
        }
        // No API call yet — collect credentials locally and continue: first the
        // agent gets its NAME, then its character (the soul).
        setBootstrapError(null);
        setStep('agent_name');
    };

    // The dice on the name step: ask the server for a fresh suggestion. The same
    // endpoint that announced setup mode mints them, so the shape stays the
    // terminal setup's shape and is never rebuilt in JavaScript.
    const rerollAgentName = async () => {
        try {
            const res = await fetch(`${getApiBase()}/api/auth/needs-setup`, { cache: 'no-store' });
            const data = await res.json().catch(() => ({}));
            if (typeof data?.agent_name_suggestion === 'string' && data.agent_name_suggestion) {
                setAgentNameSuggestion(data.agent_name_suggestion);
            }
        } catch { /* keep the current suggestion */ }
    };

    // "Cancel" on the phone-notice resets the wizard back to the first (Language) step.
    const resetOnboarding = () => {
        setUsername(''); setPassword(''); setConfirmPassword('');
        setAgentName('');
        setPendingSoul(null); setOnboardingConfig({});
        setVeylloKey(''); setVeylloError(null);
        setCreateAdminSubStep(setupCodeRequired ? 'setup_code' : 'username'); setBootstrapError(null);
        setSetupCode(''); setSetupCodeError(null);
        if (typeof window !== 'undefined') sessionStorage.removeItem('vaf_onboarding_step');
        setStep('language');
    };

    // Veyllo-API step: live-test the key (first-run-gated endpoint), then defer the save into
    // onboardingConfig (PATCHed to /api/config after bootstrap, same path as connections used).
    const handleSaveVeylloKey = async () => {
        const key = veylloKey.trim();
        if (!key) return;
        setVeylloTesting(true); setVeylloError(null);
        try {
            const res = await fetch(`${getApiBase()}/api/auth/test-veyllo-key`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ api_key: key, ...(setupCodeRequired ? { setup_code: setupCode.trim() } : {}) }),
            });
            const data = await res.json().catch(() => ({}));
            if (res.status === 401 && data?.code === 'setup_code') {
                // Back to the step that asks for the code; everything typed after it stays.
                setSetupCodeError(t('errSetupCode'));
                setCreateAdminSubStep('setup_code');
                setStep('create_admin');
                setVeylloTesting(false);
                return;
            }
            if (res.ok && data.ok === true) {
                // Use the Veyllo key as the default for chat AND vision: veyllo-chat is multimodal, so
                // image analysis routes to the hosted API even if the user later switches chat to a local
                // model on a weak machine (vision_model stays empty = the provider's default).
                // Speech-to-text is NOT set here: the backend (Config.apply_veyllo_stt_default, called by
                // the /api/config PATCH below) defaults speech_stt_provider to 'veyllo' the first time a
                // Veyllo key is added while no STT provider was chosen - one code path that covers BOTH
                // this onboarding entry and a key added later in Settings. TTS is not hosted yet (local).
                const veylloCfg = {
                    api_key_veyllo: key,
                    provider: 'veyllo',
                    vision_provider: 'veyllo',
                };
                setOnboardingConfig((prev) => ({ ...prev, ...veylloCfg }));
                setStep('setup_2fa');
                // Pass the config explicitly: setOnboardingConfig above is async, so the PATCH inside
                // handleStartSetup2FA would otherwise read a stale (empty) onboardingConfig this tick
                // and silently drop the just-entered key + provider.
                handleStartSetup2FA(veylloCfg);
            } else {
                setVeylloError(t('veylloInvalidKey'));
            }
        } catch {
            setVeylloError(t('veylloNetworkError'));
        }
        setVeylloTesting(false);
    };

    // Called from the 2FA step (step 4): bootstrap + setup-2fa + verify, then save pending data.
    const handleStartSetup2FA = async (extraConfig?: Record<string, unknown>) => {
        setIsLoading(true);
        setBootstrapError(null);
        try {
            // 1. Create the admin account now (first API call of the wizard).
            const bootstrapRes = await fetch(`${getApiBase()}/api/auth/bootstrap`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({
                    username: username.trim(), password,
                    // An empty field takes the suggestion, exactly what the input's
                    // placeholder promised the whole time.
                    agent_name: (agentName.trim() || agentNameSuggestion || undefined),
                    ...(setupCodeRequired ? { setup_code: setupCode.trim() } : {}),
                }),
            });
            const bootstrapData = await bootstrapRes.json().catch(() => ({}));
            if (bootstrapRes.status === 401 && bootstrapData?.code === 'setup_code') {
                // Back to the step that asks for the code; everything typed after it stays.
                setSetupCodeError(t('errSetupCode'));
                setCreateAdminSubStep('setup_code');
                setStep('create_admin');
                setIsLoading(false);
                return;
            }
            const passwordRefusal: Record<string, string> = {
                password_too_short: t('errPwShort', { n: MIN_PASSWORD_LEN }),
                password_common: t('errCommonPassword'),
            };
            if (passwordRefusal[String(bootstrapData?.code || '')]) {
                // Back to the step that asks for the password; everything typed after it stays.
                setBootstrapError(passwordRefusal[String(bootstrapData.code)]);
                setCreateAdminSubStep('password');
                setStep('create_admin');
                setIsLoading(false);
                return;
            }
            if (knowsCode(tNames, bootstrapData?.code)) {
                // Back to the step that asks for the user name; everything typed after it stays.
                setBootstrapError(codedText(tNames, bootstrapData, t('accountCreationFailed')));
                setCreateAdminSubStep('username');
                setStep('create_admin');
                setIsLoading(false);
                return;
            }
            if (!bootstrapRes.ok) {
                setBootstrapError(bootstrapRes.status === 429 ? heldText(bootstrapRes)
                    : ((bootstrapData?.detail as string) || t('accountCreationFailed')));
                setIsLoading(false);
                return;
            }
            // The step token for the second factor, held in memory for this step only. The
            // wizard's own session for the next two saves is the HttpOnly cookie the answer set.
            const stepToken: string = bootstrapData.temp_token || '';
            setTempToken(stepToken);

            // 2. Save the pending soul through the cookie.
            if (pendingSoul) {
                await fetch(`${getApiBase()}/api/user/soul`, {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    credentials: 'include',
                    body: JSON.stringify({ content: pendingSoul }),
                }).catch(() => {});
            }

            // 3. Save pending connection configs through the cookie. Merge any config passed in
            //    explicitly (e.g. the Veyllo key from the previous step): React state
            //    (onboardingConfig) is not yet updated when this runs in the same tick, so relying
            //    on it alone would silently drop the just-entered key + provider.
            const cfgToSave = { ...onboardingConfig, ...(extraConfig || {}) };
            if (Object.keys(cfgToSave).length > 0) {
                await fetch(`${getApiBase()}/api/config`, {
                    method: 'PATCH',
                    headers: { 'Content-Type': 'application/json' },
                    credentials: 'include',
                    body: JSON.stringify(cfgToSave),
                }).catch(() => {});
            }

            // 3b. vLLM chosen on the Veyllo step: start the engine switch (install and model) as
            //     the admin this session now is. It runs as a job on the server; its progress
            //     shows in the main page's banners, and llama.cpp answers until it is done.
            if (engineChoice === 'vllm' && setupProfile !== 'api' && setupVllm?.level === 'supported') {
                await fetch(`${getApiBase()}/api/system/local-engine`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    credentials: 'include',
                    body: JSON.stringify({ engine: 'vllm', install: true }),
                }).catch(() => {});
            }

            // 4. Fetch the 2FA QR code with the step token, as the sign-in does.
            if (stepToken) {
                try {
                    const setupRes = await fetch(`${getApiBase()}/api/auth/setup-2fa`, {
                        method: 'POST',
                        headers: { Authorization: `Bearer ${stepToken}` },
                        credentials: 'include',
                    });
                    if (setupRes.ok) {
                        const setupData = await setupRes.json();
                        setQrCodeBase64(setupData.qr_code_base64 || null);
                        setTwoFASecret(setupData.secret || null);
                    }
                } catch { /* optional QR */ }
            }
        } catch (err) {
            const msg = typeof err === 'object' && err && 'message' in err ? String((err as Error).message) : '';
            setBootstrapError(`${t('connectionFailed')}${msg ? ` (${msg})` : ''}`);
        }
        setIsLoading(false);
    };

    const handleWizard2FAVerify = async () => {
        if (!tempToken || !twoFACode.trim()) return;
        setIsLoading(true);
        setTwoFAError(null);
        try {
            const res = await fetch(`${getApiBase()}/api/auth/verify-2fa`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({ code: twoFACode.trim().replace(/\s/g, ''), temp_token: tempToken, backup_codes: true }),
            });
            const data = await res.json().catch(() => ({}));
            if (!res.ok) {
                setTwoFAError(codeErrorText(res, data));
                setIsLoading(false);
                return;
            }
            if (typeof window !== 'undefined') {
                sessionStorage.removeItem('vaf_onboarding');
                sessionStorage.removeItem('vaf_onboarding_step');
                sessionStorage.removeItem('vaf_onboarding_profile');
                sessionStorage.removeItem('vaf_onboarding_vllm');
                sessionStorage.removeItem('vaf_onboarding_engine');
            }
            setCodesInSetup(true);
            enter(data);
            return;
        } catch {
            setTwoFAError(tAuth('networkError'));
        }
        setIsLoading(false);
    };

    const handleLogin = async (e: React.FormEvent) => {
        e.preventDefault();
        if (!username || !password) return;
        setIsLoading(true);
        setLoginError(null);
        try {
            const res = await fetch(`${getApiBase()}/api/auth/login`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({ username: username.trim(), password, remember_me: rememberMe }),
            });
            const data = await res.json().catch(() => ({}));
            if (askedForNewPassword(data)) return;
            if (!res.ok) {
                setLoginError(res.status === 429 ? heldText(res)
                    : data?.code === 'keys_unavailable' ? tCommon('keysUnavailable')
                    : data?.code === 'sign_in_expired' ? tAuth('accountChanged') : ((data?.detail as string) || tAuth('loginFailed')));
                setIsLoading(false);
                return;
            }
            if (data.requires_2fa) {
                setTempToken(data.temp_token || null);
                setQrCodeBase64(null); // Clear any previous QR code first
                setWithBackupCode(false);
                setStep('2fa');
                // Only fetch QR code if user needs to SET UP 2FA (first time)
                // If 2FA is already configured, just show code input field
                if (data.needs_2fa_setup === true) {
                    try {
                        const setupRes = await fetch(`${getApiBase()}/api/auth/setup-2fa`, {
                            method: 'POST',
                            headers: { Authorization: `Bearer ${data.temp_token}` },
                            credentials: 'include',
                        });
                        if (setupRes.ok) {
                            const setupData = await setupRes.json();
                            setQrCodeBase64(setupData.qr_code_base64 || null);
                            setTwoFASecret(setupData.secret || null);
                        } else if ((await setupRes.json().catch(() => ({})))?.code === 'keys_unavailable') {
                            // Without the QR code there is nothing to type a code from.
                            setStep('login');
                            setLoginError(tCommon('keysUnavailable'));
                        }
                    } catch {
                        // optional QR
                    }
                } else {
                    // 2FA already configured - clear any old QR code
                    setQrCodeBase64(null);
                }
            } else {
                enter(data);
                return;
            }
        } catch {
            setLoginError(tAuth('networkError'));
            setBackendUnreachable(true);
        }
        setIsLoading(false);
    };

    const handle2FAComplete = async (e: React.FormEvent) => {
        e.preventDefault();
        if (!twoFACode.trim()) {
            setTwoFAError(tAuth('enterCode'));
            return;
        }
        setIsLoading(true);
        setTwoFAError(null);
        try {
            const res = await fetch(`${getApiBase()}/api/auth/verify-2fa`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({ code: twoFACode.trim().replace(/\s/g, ''), temp_token: tempToken, backup_codes: true }),
            });
            const data = await res.json().catch(() => ({}));
            if (askedForNewPassword(data)) return;
            if (!res.ok) {
                setTwoFAError(codeErrorText(res, data));
                setIsLoading(false);
                return;
            }
            enter(data);
            return;
        } catch {
            setTwoFAError(tAuth('networkError'));
            setBackendUnreachable(true);
        }
        setIsLoading(false);
    };

    // POST /api/auth/choose-password: the step between a password an administrator set and the
    // first session. The answer is the one of a completed sign-in.
    const handleChoosePassword = async (e: React.FormEvent) => {
        e.preventDefault();
        if (password.length < MIN_PASSWORD_LEN) {
            setNewPasswordError(tAccount('tooShort', { n: MIN_PASSWORD_LEN }));
            return;
        }
        if (password !== confirmPassword) {
            setNewPasswordError(tAccount('mismatch'));
            return;
        }
        setIsLoading(true);
        setNewPasswordError(null);
        try {
            const res = await fetch(`${getApiBase()}/api/auth/choose-password`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({ temp_token: tempToken, new_password: password, backup_codes: true }),
            });
            const data = await res.json().catch(() => ({}));
            if (res.ok) {
                enter(data);
                return;
            }
            const known: Record<string, string> = {
                sign_in_expired: tAuth('signInExpired'),
                keys_unavailable: tCommon('keysUnavailable'),
                same_password: tAccount('errSamePassword'),
                password_too_short: tAccount('tooShort', { n: MIN_PASSWORD_LEN }),
                password_common: tAccount('errCommonPassword'),
            };
            setNewPasswordError(res.status === 429 ? heldText(res)
                : known[String(data?.code || '')] || (data?.detail as string) || tAccount('failed'));
        } catch {
            setNewPasswordError(tAuth('networkError'));
            setBackendUnreachable(true);
        }
        setIsLoading(false);
    };

    const onboardingSteps = [
        { id: 1, label: t('stepAdmin') },
        { id: 2, label: t('stepAgentName') },
        { id: 3, label: t('stepSoul') },
        { id: 4, label: t('stepVeyllo') },
        { id: 5, label: t('step2fa') },
    ];
    const onboardingCurrentStep =
        step === 'create_admin' ? 1 : step === 'agent_name' ? 2 : step === 'soul_wizard' ? 3 : step === 'veyllo_api' ? 4 : step === 'setup_2fa' || (step === 'backup_codes' && codesInSetup) ? 5 : 0;
    const showOnboardingProgress = onboardingCurrentStep >= 1;
    // First-run setup borrows this page's header, so the subtitle has to name which of the
    // two the visitor is actually in: 'login', '2fa', 'new_password' and 'backup_codes' (not at the
    // end of the setup) are the sign-in lane, every other step belongs to the wizard. Only the wizard half is translated, because the sign-in
    // card below it is English throughout - a lone German subtitle over an English form
    // reads worse than the honest mismatch.
    const isSetupStep = codesInSetup || !['login', '2fa', 'new_password', 'backup_codes'].includes(step);

    // WebKit/WKWebView (the macOS desktop window) fix for the "double-play" step
    // animation. framer-motion v10 runs opacity/transform via the WAAPI
    // (compositor) path; on WebKit a reflow/re-render mid-transition makes it
    // re-read the already-committed end value as the new start (the card jumps
    // up, snaps back, then slides up again). Passing an onUpdate handler makes
    // framer skip the accelerated path and animate on the main thread (see
    // framer-motion animation/interfaces/motion-value.mjs:
    // `!value.owner.getProps().onUpdate`). Fixed upstream in framer-motion
    // 11.0.11 -> drop this shim once we upgrade.
    const stepAnim = {
        initial: { opacity: 0, y: 20 },
        animate: { opacity: 1, y: 0 },
        exit: { opacity: 0, y: -20 },
        onUpdate: () => {},
    };

    const codeTooShort = withBackupCode
        ? twoFACode.replace(/[^0-9a-z]/gi, '').length < 12 : twoFACode.length < 6;
    // The sentence around the command, which is shown as code.
    const command = resetCommand(username);
    const noCodeHelp = tAuth('noCodeHelp', { command }).split(command);

    return (
        <div className="min-h-screen bg-gray-50 flex flex-col items-center justify-center p-4">
            {step !== 'setup_2fa' && (
                <div className="mb-8 text-center">
                    {step === '2fa' ? <WakingAvatar /> : <img src="/logo.png" alt={tAuth('logoAlt')} className="w-20 h-20 mx-auto mb-4 object-contain" />}
                    <h1 className="text-2xl font-bold text-gray-900">Veyllo Agentic Framework</h1>
                    <p className="text-sm text-gray-500 mt-1">{isSetupStep ? t('headerSetup') : tAuth('appSubtitle')}</p>
                </div>
            )}
            {showOnboardingProgress && (
                <div className="w-full max-w-md mb-6 grid grid-cols-[2rem_1fr_2rem_1fr_2rem_1fr_2rem_1fr_2rem] gap-y-2 gap-x-0 items-center">
                    {onboardingSteps.map((s, idx) => (
                        <React.Fragment key={s.id}>
                            {/* The setup windows' own circles (SetupStepper's parts); the row sits
                                on the page, not on a panel, so the ring's gap takes the page's colour. */}
                            <StepCircle
                                state={idx < onboardingCurrentStep - 1 ? 'done' : idx === onboardingCurrentStep - 1 ? 'current' : 'future'}
                                number={idx + 1} gap="ring-offset-[rgb(var(--sfc-gray-50))]" className="justify-self-center" />
                            {idx < onboardingSteps.length - 1 && (
                                <StepConnector done={idx < onboardingCurrentStep - 1} className="w-full" />
                            )}
                        </React.Fragment>
                    ))}
                    {onboardingSteps.map((s, idx) => (
                        <div
                            key={`label-${s.id}`}
                            className={cn('text-xs text-center col-span-1', STEP_LABEL_COLUMNS[idx])}
                        >
                            {/* The label is wider than the 2rem circle column it is centred on and
                                is meant to spill into the connectors on either side. Without the
                                nowrap a two-word label ("Veyllo API") breaks over two lines and
                                pushes the row out of alignment with its neighbours. */}
                            <span className={cn('whitespace-nowrap', idx === onboardingCurrentStep - 1 ? 'text-gray-900 font-medium' : 'text-gray-500')}>
                                {s.label}
                            </span>
                        </div>
                    ))}
                </div>
            )}

            {backendUnreachable && (
                <div className="w-full max-w-md mb-4 p-4 bg-amber-50 border border-amber-200 rounded-xl text-sm text-amber-800">
                    <p className="font-medium mb-1">{tAuth('backendUnreachable')}</p>
                    <p className="mb-2">
                        {tAuth.rich('backendUnreachableBody', {
                            url: 'http://localhost:8001',
                            b: (chunks) => <strong>{chunks}</strong>,
                        })}
                    </p>
                    <p className="mb-3 text-amber-700">{tAuth('backendUnreachableRestart')}</p>
                    <button
                        type="button"
                        title={tAuth('reloadPageTitle')}
                        onClick={() => window.location.reload()}
                        className="px-3 py-1.5 bg-amber-600 text-white rounded-lg hover:bg-amber-700 text-sm font-medium"
                    >
                        {tAuth('reloadPage')}
                    </button>
                </div>
            )}

            <AnimatePresence mode="wait">
                {checkingSetup && (
                    <motion.div
                        key="checking"
                        initial={{ opacity: 0 }}
                        animate={{ opacity: 1 }}
                        exit={{ opacity: 0 }}
                        className="w-full max-w-md flex flex-col items-center justify-center py-12"
                    >
                        <div className="w-10 h-10 border-2 border-gray-300 border-t-gray-900 rounded-full animate-spin mb-4" />
                        <p className="text-sm text-gray-500">{dbStarting ? tAuth('startingDatabase') : tAuth('checkingSetup')}</p>
                    </motion.div>
                )}

                {!checkingSetup && step === 'login' && (
                    <motion.div
                        key="login"
                        {...stepAnim}
                        className="w-full max-w-md"
                    >
                        <div className="bg-white rounded-2xl shadow-xl border border-gray-200 overflow-hidden">
                            <div className="p-8">
                                <h2 className="text-lg font-semibold text-gray-900 mb-6">{tAuth('signInTitle')}</h2>
                                {endedNotice && (
                                    <p className="flex items-start gap-2 text-sm text-gray-700 bg-gray-50 border border-gray-200 px-3 py-2 rounded-lg mb-5">
                                        <Info size={16} className="mt-0.5 shrink-0 text-gray-500" aria-hidden="true" />
                                        <span>{tAuth('sessionEnded')}</span>
                                    </p>
                                )}
                                <form onSubmit={handleLogin} className="space-y-5">
                                    <div className="space-y-1.5">
                                        <label className="text-sm font-medium text-gray-700 ml-1">{tAuth('username')}</label>
                                        <div className="relative">
                                            <User className="absolute left-3.5 top-1/2 -translate-y-1/2 text-gray-400 w-5 h-5" />
                                            <input
                                                type="text"
                                                value={username}
                                                onChange={(e) => setUsername(e.target.value)}
                                                className="w-full pl-11 pr-4 py-3 bg-white border border-gray-200 rounded-xl text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-gray-500 transition-all"
                                                placeholder={tAuth('usernamePlaceholder')}
                                            />
                                        </div>
                                    </div>
                                    <div className="space-y-1.5">
                                        <label className="text-sm font-medium text-gray-700 ml-1">{tAuth('password')}</label>
                                        <div className="relative">
                                            <Lock className="absolute left-3.5 top-1/2 -translate-y-1/2 text-gray-400 w-5 h-5" />
                                            <input
                                                type={showPassword ? 'text' : 'password'}
                                                value={password}
                                                onChange={(e) => setPassword(e.target.value)}
                                                className="w-full pl-11 pr-11 py-3 bg-white border border-gray-200 rounded-xl text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-gray-500 transition-all"
                                                placeholder="••••••••"
                                            />
                                            <button
                                                type="button"
                                                aria-label={showPassword ? tAuth('hidePassword') : tAuth('showPassword')}
                                                onClick={() => setShowPassword(!showPassword)}
                                                className="absolute right-3.5 top-1/2 -translate-y-1/2 text-gray-400 hover:text-gray-600"
                                            >
                                                {showPassword ? <EyeOff size={20} /> : <Eye size={20} />}
                                            </button>
                                        </div>
                                    </div>
                                    <label className="flex items-center gap-2 cursor-pointer">
                                        <input
                                            type="checkbox"
                                            checked={rememberMe}
                                            onChange={(e) => setRememberMe(e.target.checked)}
                                            className="rounded border-gray-300 text-gray-900 focus:ring-gray-400 w-4 h-4 accent-gray-900"
                                        />
                                        <span className="text-sm text-gray-700">{tAuth('rememberMe')}</span>
                                    </label>
                                    {loginError && (
                                        <p className="text-sm text-red-600 bg-red-50 px-3 py-2 rounded-lg">{loginError}</p>
                                    )}
                                    <button
                                        type="submit"
                                        disabled={!username || !password || isLoading}
                                        className="w-full bg-gray-900 hover:bg-black text-white font-medium py-3 rounded-xl shadow-lg transition-all flex items-center justify-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                    >
                                        {isLoading ? (
                                            <div className="w-5 h-5 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                                        ) : (
                                            <>{tAuth('signIn')} <ArrowRight size={18} /></>
                                        )}
                                    </button>
                                </form>
                            </div>
                            <div className="bg-gray-50 px-8 py-4 border-t border-gray-100 flex items-center justify-center">
                                <span className="text-sm text-gray-500">{tAuth('needAccount')}</span>
                            </div>
                        </div>
                    </motion.div>
                )}

                {!checkingSetup && step === 'language' && (
                    <motion.div
                        key="language"
                        {...stepAnim}
                        className="w-full max-w-md"
                    >
                        <div className="bg-white rounded-2xl shadow-xl border border-gray-200 overflow-hidden">
                            <div className="bg-gray-50 px-8 py-3 flex items-center gap-2 border-b border-gray-100">
                                <Globe size={18} className="text-gray-700" />
                                <span className="text-sm font-medium text-gray-700">{t('languageTitle')}</span>
                            </div>
                            <div className="p-8">
                                <p className="text-sm text-gray-500 mb-5">{t('languageSubtitle')}</p>
                                <div className="space-y-2">
                                    {languages.map((lang) => (
                                        <button
                                            key={lang.code}
                                            type="button"
                                            onClick={() => {
                                                // Apply the locale first, then advance on the next frame so the
                                                // locale re-render + <html lang> change finish BEFORE the screen
                                                // transition starts instead of mid-flight. On WebKit/WKWebView
                                                // (macOS desktop window) a re-render/reflow during the in-flight
                                                // AnimatePresence transition restarted it, double-playing the
                                                // animation. Chromium (Windows/Linux) is unaffected by the 1-frame
                                                // difference.
                                                setLocale(lang.code);
                                                requestAnimationFrame(() => setStep('theme'));
                                            }}
                                            className={cn(
                                                'w-full flex items-center gap-3 px-4 py-3 rounded-xl border text-left transition-all',
                                                currentLocale === lang.code ? 'border-gray-900 bg-gray-50' : 'border-gray-200 hover:bg-gray-50'
                                            )}
                                        >
                                            <span className="text-2xl">{lang.flag}</span>
                                            <span className="font-medium text-gray-900">{lang.name}</span>
                                            {currentLocale === lang.code && <Check className="w-4 h-4 text-gray-900 ml-auto" />}
                                        </button>
                                    ))}
                                </div>
                            </div>
                        </div>
                    </motion.div>
                )}

                {!checkingSetup && step === 'theme' && (
                    <motion.div
                        key="theme"
                        {...stepAnim}
                        className="w-full max-w-md"
                    >
                        <div className="bg-white rounded-2xl shadow-xl border border-gray-200 overflow-hidden">
                            <div className="bg-gray-50 px-8 py-3 flex items-center gap-2 border-b border-gray-100">
                                <SunMoon size={18} className="text-gray-700" />
                                <span className="text-sm font-medium text-gray-700">{t('themeTitle')}</span>
                            </div>
                            <div className="p-8">
                                <p className="text-sm text-gray-500 mb-5">{t('themeSubtitle')}</p>
                                <div className="grid grid-cols-2 gap-3">
                                    {([
                                        { id: 'light' as const, icon: Sun, label: t('themeLight'), swatch: 'bg-[#f3f4f6] text-[#4b5563]' },
                                        { id: 'dark' as const, icon: Moon, label: t('themeDark'), swatch: 'bg-[#181818] text-[#ececec]' },
                                    ]).map((opt) => {
                                        const OptIcon = opt.icon;
                                        const selected = theme === opt.id;
                                        return (
                                            <button
                                                key={opt.id}
                                                type="button"
                                                onClick={() => setTheme(opt.id)}
                                                aria-pressed={selected}
                                                className={cn(
                                                    'relative flex flex-col items-center gap-3 px-4 py-6 rounded-xl border-2 transition-all',
                                                    selected
                                                        ? 'border-gray-900 bg-gray-50 dark:border-[#e6e6e6]'
                                                        : 'border-gray-200 hover:bg-gray-50'
                                                )}
                                            >
                                                {selected && <Check className="w-4 h-4 text-gray-900 absolute top-2 right-2" />}
                                                <span className={cn('w-12 h-12 rounded-xl flex items-center justify-center', opt.swatch)}>
                                                    <OptIcon size={22} />
                                                </span>
                                                <span className="font-medium text-gray-900">{opt.label}</span>
                                            </button>
                                        );
                                    })}
                                </div>
                                <button
                                    type="button"
                                    onClick={() => requestAnimationFrame(() => setStep('phone_notice'))}
                                    className="w-full mt-6 bg-gray-900 hover:bg-gray-800 text-white font-medium py-3 rounded-xl shadow-sm transition-all flex items-center justify-center gap-2 dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                >
                                    {t('themeContinue')} <ArrowRight size={18} />
                                </button>
                            </div>
                        </div>
                    </motion.div>
                )}

                {!checkingSetup && step === 'phone_notice' && (
                    <motion.div
                        key="phone_notice"
                        {...stepAnim}
                        className="w-full max-w-md"
                    >
                        <div className="bg-white rounded-2xl shadow-xl border border-gray-200 overflow-hidden">
                            <div className="bg-gray-50 px-8 py-3 flex items-center gap-2 border-b border-gray-100">
                                <Smartphone size={18} className="text-gray-700" />
                                <span className="text-sm font-medium text-gray-700">{t('phoneTitle')}</span>
                            </div>
                            <div className="p-8">
                                <div className="flex justify-center mb-5">
                                    <div className="w-14 h-14 rounded-2xl bg-gray-900 dark:bg-[#2e2e2e] text-white flex items-center justify-center">
                                        <Smartphone size={26} />
                                    </div>
                                </div>
                                <p className="text-sm text-gray-600 leading-relaxed text-center mb-6">{t('phoneBody')}</p>
                                <button
                                    type="button"
                                    onClick={() => setStep('create_admin')}
                                    className="w-full bg-gray-900 hover:bg-gray-800 text-white font-medium py-3 rounded-xl shadow-sm transition-all flex items-center justify-center gap-2 dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                >
                                    {t('phoneYes')} <ArrowRight size={18} />
                                </button>
                                <button
                                    type="button"
                                    onClick={resetOnboarding}
                                    className="w-full mt-3 px-4 py-3 text-gray-600 hover:text-gray-900 border border-gray-200 rounded-xl transition-colors"
                                >
                                    {t('phoneCancel')}
                                </button>
                            </div>
                        </div>
                    </motion.div>
                )}

                {!checkingSetup && step === 'create_admin' && (
                    <motion.div
                        key="create_admin"
                        {...stepAnim}
                        className="w-full max-w-md"
                    >
                        <div className="bg-white rounded-2xl shadow-xl border border-gray-200 overflow-hidden">
                            <div className="bg-gray-50 px-8 py-3 flex items-center gap-2 border-b border-gray-100">
                                <ShieldCheck size={18} className="text-gray-700" />
                                <span className="text-sm font-medium text-gray-700">{t('adminHeader')}</span>
                            </div>
                            <div className="p-8">
                                {createAdminSubStep === 'setup_code' && (
                                    <form onSubmit={handleSetupCodeStep} className="space-y-5">
                                        <h2 className="text-lg font-semibold text-gray-900 mb-1">{t('setupCodeTitle')}</h2>
                                        <p className="text-sm text-gray-500 mb-6">
                                            {t.rich('setupCodeSubtitle', {
                                                code: (chunks) => <code className="font-mono text-gray-900 bg-gray-100 px-1 rounded whitespace-nowrap">{chunks}</code>,
                                            })}
                                        </p>
                                        <div className="space-y-5">
                                            <div className="space-y-1.5">
                                                <label className="text-sm font-medium text-gray-700 ml-1">{t('setupCodeLabel')}</label>
                                                <div className="relative">
                                                    <KeyRound className="absolute left-3.5 top-1/2 -translate-y-1/2 text-gray-400 w-5 h-5" />
                                                    <input
                                                        type="text"
                                                        value={setupCode}
                                                        onChange={(e) => { setSetupCode(e.target.value); setSetupCodeError(null); }}
                                                        className="w-full pl-11 pr-4 py-3 bg-white border border-gray-200 rounded-xl text-gray-900 font-mono tracking-wider placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-gray-500 transition-all"
                                                        placeholder="XXXX-XXXX-XXXX-XXXX"
                                                        autoComplete="off"
                                                        autoCapitalize="characters"
                                                        spellCheck={false}
                                                        autoFocus
                                                    />
                                                </div>
                                                {setupCodeError && (
                                                    <p className="text-sm text-red-600 bg-red-50 px-3 py-2 rounded-lg">{setupCodeError}</p>
                                                )}
                                            </div>
                                            <button
                                                type="submit"
                                                disabled={!setupCode.trim() || isLoading}
                                                className="w-full bg-gray-900 hover:bg-gray-800 text-white font-medium py-3 rounded-xl shadow-sm transition-all flex items-center justify-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                            >
                                                {isLoading ? (
                                                    <div className="w-5 h-5 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                                                ) : (
                                                    <>{t('continue')} <ArrowRight size={18} /></>
                                                )}
                                            </button>
                                        </div>
                                    </form>
                                )}

                                {createAdminSubStep === 'username' && (
                                    <form
                                        onSubmit={(e) => {
                                            e.preventDefault();
                                            if (username.trim().length < 2) {
                                                setBootstrapError(t('errUsernameShort'));
                                                return;
                                            }
                                            setBootstrapError(null);
                                            setCreateAdminSubStep('password');
                                        }}
                                        className="space-y-5"
                                    >
                                        <h2 className="text-lg font-semibold text-gray-900 mb-1">{t('adminAccountTitle')}</h2>
                                        <p className="text-sm text-gray-500 mb-6">{t('adminAccountSubtitle')}</p>
                                        <div className="space-y-5">
                                            <div className="space-y-1.5">
                                                <label className="text-sm font-medium text-gray-700 ml-1">{t('usernameLabel')}</label>
                                                <div className="relative">
                                                    <User className="absolute left-3.5 top-1/2 -translate-y-1/2 text-gray-400 w-5 h-5" />
                                                    <input
                                                        type="text"
                                                        value={username}
                                                        onChange={(e) => { setUsername(e.target.value); setBootstrapError(null); }}
                                                        className="w-full pl-11 pr-4 py-3 bg-white border border-gray-200 rounded-xl text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-gray-500 transition-all"
                                                        placeholder={t('usernamePlaceholder')}
                                                        minLength={2}
                                                        autoFocus
                                                    />
                                                </div>
                                            </div>
                                            {bootstrapError && (
                                                <p className="text-sm text-red-600 bg-red-50 px-3 py-2 rounded-lg">{bootstrapError}</p>
                                            )}
                                            <button
                                                type="submit"
                                                disabled={username.trim().length < 2}
                                                className="w-full bg-gray-900 hover:bg-gray-800 text-white font-medium py-3 rounded-xl shadow-sm transition-all flex items-center justify-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                            >
                                                {t('continue')} <ArrowRight size={18} />
                                            </button>
                                        </div>
                                    </form>
                                )}

                                {createAdminSubStep === 'password' && (
                                    <>
                                        <h2 className="text-lg font-semibold text-gray-900 mb-1">{t('passwordTitle')}</h2>
                                        <p className="text-sm text-gray-500 mb-6">{t('passwordSubtitle', { username: username || 'admin', n: MIN_PASSWORD_LEN })}</p>
                                        <form onSubmit={handleBootstrapPasswordStep} className="space-y-5">
                                            <div className="space-y-1.5">
                                                <label className="text-sm font-medium text-gray-700 ml-1">{t('passwordLabel')}</label>
                                                <div className="relative">
                                                    <Lock className="absolute left-3.5 top-1/2 -translate-y-1/2 text-gray-400 w-5 h-5" />
                                                    <input
                                                        type={showPassword ? 'text' : 'password'}
                                                        value={password}
                                                        onChange={(e) => setPassword(e.target.value)}
                                                        className="w-full pl-11 pr-11 py-3 bg-white border border-gray-200 rounded-xl text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-gray-500 transition-all"
                                                        placeholder="••••••••"
                                                        minLength={MIN_PASSWORD_LEN}
                                                    />
                                                    <button type="button" aria-label={showPassword ? tAuth('hidePassword') : tAuth('showPassword')} onClick={() => setShowPassword(!showPassword)} className="absolute right-3.5 top-1/2 -translate-y-1/2 text-gray-400">
                                                        {showPassword ? <EyeOff size={20} /> : <Eye size={20} />}
                                                    </button>
                                                </div>
                                            </div>
                                            <div className="space-y-1.5">
                                                <label className="text-sm font-medium text-gray-700 ml-1">{t('confirmPasswordLabel')}</label>
                                                <div className="relative">
                                                    <Lock className="absolute left-3.5 top-1/2 -translate-y-1/2 text-gray-400 w-5 h-5" />
                                                    <input
                                                        type={showPassword ? 'text' : 'password'}
                                                        value={confirmPassword}
                                                        onChange={(e) => setConfirmPassword(e.target.value)}
                                                        className="w-full pl-11 pr-4 py-3 bg-white border border-gray-200 rounded-xl text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-gray-500 transition-all"
                                                        placeholder="••••••••"
                                                    />
                                                </div>
                                            </div>
                                            {bootstrapError && (
                                                <p className="text-sm text-red-600 bg-red-50 px-3 py-2 rounded-lg">{bootstrapError}</p>
                                            )}
                                            <div className="flex gap-3">
                                                <button
                                                    type="button"
                                                    onClick={() => setCreateAdminSubStep('username')}
                                                    className="px-4 py-3 text-gray-600 hover:text-gray-900 border border-gray-200 rounded-xl"
                                                >
                                                    {t('back')}
                                                </button>
                                                <button
                                                    type="submit"
                                                    disabled={!password || password !== confirmPassword || password.length < MIN_PASSWORD_LEN || isLoading}
                                                    className="flex-1 bg-gray-900 hover:bg-gray-800 text-white font-medium py-3 rounded-xl shadow-sm transition-all flex items-center justify-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                                >
                                                    {isLoading ? (
                                                        <div className="w-5 h-5 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                                                    ) : (
                                                        <>{t('continue')} <ArrowRight size={18} /></>
                                                    )}
                                                </button>
                                            </div>
                                        </form>
                                    </>
                                )}

                            </div>
                        </div>
                    </motion.div>
                )}

                {!checkingSetup && step === '2fa' && (
                    <motion.div
                        key="2fa"
                        initial={{ opacity: 0, scale: 0.95 }}
                        animate={{ opacity: 1, scale: 1 }}
                        exit={{ opacity: 0, scale: 1.05 }}
                        onUpdate={() => {}}
                        className="w-full max-w-md"
                    >
                        <div className="bg-white rounded-2xl shadow-xl border border-gray-200 overflow-hidden">
                            <div className="bg-gray-50 px-8 py-3 flex items-center gap-2 border-b border-gray-100">
                                <Smartphone size={18} className="text-gray-600" />
                                <span className="text-sm font-medium text-gray-700">{tAuth('twoFactorTitle')}</span>
                            </div>
                            <div className="p-8">
                                {qrCodeBase64 && (
                                    <div className="flex justify-center mb-6">
                                        <img src={`data:image/png;base64,${qrCodeBase64}`} alt={tAuth('qrAlt')} className="w-40 h-40" />
                                    </div>
                                )}
                                <form onSubmit={handle2FAComplete} className="space-y-5">
                                    <div className="space-y-1.5">
                                        <label htmlFor="sign-in-code" className="text-sm font-medium text-gray-700 ml-1">{withBackupCode ? tAuth('backupCode') : tAuth('authenticatorCode')}</label>
                                        {withBackupCode ? (
                                            <>
                                                <input
                                                    key="backup"
                                                    id="sign-in-code"
                                                    type="text"
                                                    value={twoFACode}
                                                    onChange={(e) => { setTwoFACode(e.target.value.toUpperCase().slice(0, 40)); setTwoFAError(null); }}
                                                    className="w-full px-4 py-3 bg-white border border-gray-200 rounded-xl text-gray-900 font-mono text-center text-lg tracking-wide focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-gray-500"
                                                    placeholder="XXXX-XXXX-XXXX"
                                                    autoComplete="off"
                                                    autoCapitalize="characters"
                                                    spellCheck={false}
                                                    aria-describedby="sign-in-code-hint"
                                                    autoFocus
                                                />
                                                <p id="sign-in-code-hint" className="text-xs text-gray-500 ml-1">{tAuth('backupCodeHint')}</p>
                                            </>
                                        ) : (
                                            <input
                                                key="app"
                                                id="sign-in-code"
                                                type="text"
                                                value={twoFACode}
                                                onChange={(e) => { setTwoFACode(e.target.value.replace(/\D/g, '').slice(0, 6)); setTwoFAError(null); }}
                                                className="w-full px-4 py-3 bg-white border border-gray-200 rounded-xl text-gray-900 font-mono text-center text-lg tracking-widest focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-gray-500"
                                                placeholder="000000"
                                                maxLength={6}
                                                autoComplete="one-time-code"
                                                inputMode="numeric"
                                            />
                                        )}
                                    </div>
                                    {twoFAError && (
                                        <p className="text-sm text-red-600 bg-red-50 px-3 py-2 rounded-lg">{twoFAError}</p>
                                    )}
                                    <button
                                        type="submit"
                                        disabled={codeTooShort || isLoading}
                                        className="w-full bg-gray-900 hover:bg-black text-white font-medium py-3 rounded-xl shadow-lg transition-all flex items-center justify-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                    >
                                        {isLoading ? (
                                            <div className="w-5 h-5 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                                        ) : (
                                            <>{tAuth('verifyAndContinue')} <ArrowRight size={18} /></>
                                        )}
                                    </button>
                                </form>
                                {/* No backup codes while the app is being set up: there are none yet. */}
                                {!qrCodeBase64 && (
                                    <button
                                        type="button"
                                        onClick={() => { setWithBackupCode(!withBackupCode); setTwoFACode(''); setTwoFAError(null); }}
                                        className="mt-4 w-full min-h-[44px] text-sm font-medium text-gray-700 hover:text-gray-900 hover:underline"
                                    >
                                        {withBackupCode ? tAuth('useAppCode') : tAuth('useBackupCode')}
                                    </button>
                                )}
                                {withBackupCode && (
                                    <p className="mt-2 text-xs text-gray-500">
                                        {noCodeHelp[0]}<code className="inline-block max-w-full font-mono text-gray-700 break-words">{command}</code>{noCodeHelp[1]}
                                    </p>
                                )}
                                <button
                                    type="button"
                                    onClick={backToLogin}
                                    className="mt-1 w-full min-h-[44px] text-sm text-gray-500 hover:text-gray-900"
                                >
                                    {tAuth('backToLogin')}
                                </button>
                            </div>
                        </div>
                    </motion.div>
                )}

                {!checkingSetup && step === 'new_password' && (
                    <motion.div key="new_password" {...stepAnim} className="w-full max-w-md">
                        <div className="bg-white rounded-2xl shadow-xl border border-gray-200 overflow-hidden">
                            <div className="p-8">
                                <h2 className="text-lg font-semibold text-gray-900 mb-1">{tAuth('choosePasswordTitle')}</h2>
                                <p className="text-sm text-gray-500 mb-6">{tAuth('choosePasswordIntro')}</p>
                                <form onSubmit={handleChoosePassword} className="space-y-5">
                                    {/* Tells a password manager whose new password this is. */}
                                    <input type="text" name="username" autoComplete="username" value={username} readOnly hidden />
                                    <div className="space-y-1.5">
                                        <label htmlFor="choose-new" className="text-sm font-medium text-gray-700 ml-1">{tAccount('new')}</label>
                                        <div className="relative">
                                            <Lock className="absolute left-3.5 top-1/2 -translate-y-1/2 text-gray-400 w-5 h-5" />
                                            <input
                                                id="choose-new"
                                                type={showPassword ? 'text' : 'password'}
                                                value={password}
                                                onChange={(e) => { setPassword(e.target.value); setNewPasswordError(null); }}
                                                className="w-full pl-11 pr-11 py-3 bg-white border border-gray-200 rounded-xl text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-gray-500 transition-all"
                                                autoComplete="new-password"
                                                aria-describedby="choose-rule"
                                                autoFocus
                                            />
                                            <button
                                                type="button"
                                                aria-label={showPassword ? tAuth('hidePassword') : tAuth('showPassword')}
                                                onClick={() => setShowPassword(!showPassword)}
                                                className="absolute right-3.5 top-1/2 -translate-y-1/2 text-gray-400 hover:text-gray-600"
                                            >
                                                {showPassword ? <EyeOff size={20} /> : <Eye size={20} />}
                                            </button>
                                        </div>
                                    </div>
                                    <p id="choose-rule" className="!mt-1.5 text-xs text-gray-500 ml-1">{tAuth('choosePasswordRule', { n: MIN_PASSWORD_LEN })}</p>
                                    <div className="space-y-1.5">
                                        <label htmlFor="choose-repeat" className="text-sm font-medium text-gray-700 ml-1">{tAccount('repeat')}</label>
                                        <div className="relative">
                                            <Lock className="absolute left-3.5 top-1/2 -translate-y-1/2 text-gray-400 w-5 h-5" />
                                            <input
                                                id="choose-repeat"
                                                type={showPassword ? 'text' : 'password'}
                                                value={confirmPassword}
                                                onChange={(e) => { setConfirmPassword(e.target.value); setNewPasswordError(null); }}
                                                className="w-full pl-11 pr-4 py-3 bg-white border border-gray-200 rounded-xl text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-gray-500 transition-all"
                                                autoComplete="new-password"
                                            />
                                        </div>
                                    </div>
                                    {newPasswordError && (
                                        <p role="alert" className="text-sm text-red-600 bg-red-50 px-3 py-2 rounded-lg">{newPasswordError}</p>
                                    )}
                                    <button
                                        type="submit"
                                        disabled={!password || !confirmPassword || isLoading}
                                        className="w-full min-h-[44px] bg-gray-900 hover:bg-black text-white font-medium py-3 rounded-xl shadow-lg transition-all flex items-center justify-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                    >
                                        {isLoading ? (
                                            <div className="w-5 h-5 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                                        ) : (
                                            <>{tAuth('savePassword')} <ArrowRight size={18} /></>
                                        )}
                                    </button>
                                </form>
                                <button
                                    type="button"
                                    onClick={backToLogin}
                                    className="mt-3 w-full min-h-[44px] text-sm text-gray-500 hover:text-gray-900"
                                >
                                    {tAuth('backToLogin')}
                                </button>
                            </div>
                        </div>
                    </motion.div>
                )}

                {!checkingSetup && step === 'backup_codes' && (
                    <motion.div key="backup_codes" {...stepAnim} className="w-full max-w-md">
                        <div className="bg-white rounded-2xl shadow-xl border border-gray-200 overflow-hidden p-8 max-sm:p-5">
                            <BackupCodes codes={backupCodes} username={username} onDone={() => enter({})} />
                        </div>
                    </motion.div>
                )}

                {!checkingSetup && step === 'agent_name' && (
                    <motion.div
                        key="agent_name"
                        {...stepAnim}
                        className="w-full max-w-md"
                    >
                        <div className="bg-white rounded-2xl shadow-xl border border-gray-200 overflow-hidden">
                            <div className="bg-gray-50 px-8 py-3 flex items-center gap-2 border-b border-gray-100">
                                <Bot size={18} className="text-gray-700" />
                                <span className="text-sm font-medium text-gray-700">{t('agentNameHeader')}</span>
                            </div>
                            <div className="p-8">
                                {/* The agent itself, in its real resting state - the same living
                                    avatar the whole product knows it by, not a picture of one. */}
                                <div className="flex justify-center mb-6 h-14 items-center">
                                    <div style={{ transform: 'scale(1.6)' }}><AgentAvatar mode="idle" /></div>
                                </div>
                                <form
                                    onSubmit={(e) => {
                                        e.preventDefault();
                                        setStep('soul_wizard');
                                    }}
                                    className="space-y-5"
                                >
                                    <h2 className="text-lg font-semibold text-gray-900 mb-1">{t('agentNameTitle')}</h2>
                                    <p className="text-sm text-gray-500 mb-6">{t('agentNameSubtitle')}</p>
                                    <div className="space-y-1.5">
                                        <label className="text-sm font-medium text-gray-700 ml-1">{t('agentNameLabel')}</label>
                                        <div className="relative">
                                            <Bot className="absolute left-3.5 top-1/2 -translate-y-1/2 text-gray-400 w-5 h-5" />
                                            <input
                                                type="text"
                                                value={agentName}
                                                onChange={(e) => setAgentName(e.target.value)}
                                                className="w-full pl-11 pr-11 py-3 bg-white border border-gray-200 rounded-xl text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-gray-500 transition-all"
                                                placeholder={agentNameSuggestion || 'Nobel'}
                                                maxLength={60}
                                                autoFocus
                                            />
                                            <button
                                                type="button"
                                                onClick={rerollAgentName}
                                                title={t('agentNameDice')}
                                                className="absolute right-2.5 top-1/2 -translate-y-1/2 p-1.5 rounded-lg text-gray-400 hover:text-gray-700 hover:bg-gray-100 transition-all"
                                            >
                                                <Dices size={18} />
                                            </button>
                                        </div>
                                        <p className="text-xs text-gray-400 ml-1">{t('agentNameHint')}</p>
                                    </div>
                                    <button
                                        type="submit"
                                        className="w-full bg-gray-900 hover:bg-gray-800 text-white font-medium py-3 rounded-xl shadow-sm transition-all flex items-center justify-center gap-2 dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                    >
                                        {t('continue')} <ArrowRight size={18} />
                                    </button>
                                </form>
                            </div>
                        </div>
                    </motion.div>
                )}

                {!checkingSetup && step === 'soul_wizard' && (
                    <motion.div key="soul_wizard" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} className="w-full">
                        <SoulWizard
                            isOpen={true}
                            onClose={() => {
                                if (typeof window !== 'undefined') sessionStorage.setItem('vaf_onboarding_step', 'veyllo_api');
                                setStep('veyllo_api');
                            }}
                            username={username || 'Admin'}
                            onComplete={(content) => {
                                setPendingSoul(content);
                                if (typeof window !== 'undefined') sessionStorage.setItem('vaf_onboarding_step', 'veyllo_api');
                                setStep('veyllo_api');
                            }}
                        />
                    </motion.div>
                )}

                {!checkingSetup && step === 'veyllo_api' && (
                    <motion.div
                        key="veyllo_api"
                        {...stepAnim}
                        className="w-full max-w-3xl"
                    >
                        <div className="bg-white rounded-2xl shadow-xl border border-gray-200 overflow-hidden">
                            <div className="bg-gray-50 px-8 py-3 flex items-center gap-2 border-b border-gray-100">
                                <KeyRound size={18} className="text-gray-700" />
                                <span className="text-sm font-medium text-gray-700">{t('veylloTitle')}</span>
                            </div>
                            <div className="flex max-md:flex-col">
                                {/* Left: brand mascot + value props. Tasteful, not pushy — the third point
                                    reassures local/offline users. The avatar animation is compositor-only (lite). */}
                                <div className="md:w-2/5 bg-gradient-to-br from-gray-900 via-gray-800 to-gray-700 px-7 pt-20 pb-8 flex flex-col items-center justify-start gap-12 text-white relative overflow-hidden">
                                    {/* White starfield + an occasional shooting star above the agent. Leak-safe:
                                        opacity/transform only (keyframes vafStarTwinkle / vafStarShoot in globals.css). */}
                                    <div className="pointer-events-none absolute inset-x-0 top-0 h-40">
                                        <span className="vaf-star vaf-star--big" style={{ left: '18%', top: 26, animationDelay: '0s' }} />
                                        <span className="vaf-star" style={{ left: '34%', top: 14, animationDelay: '.6s' }} />
                                        <span className="vaf-star" style={{ left: '52%', top: 30, animationDelay: '1.2s' }} />
                                        <span className="vaf-star vaf-star--big" style={{ left: '70%', top: 18, animationDelay: '1.8s' }} />
                                        <span className="vaf-star" style={{ left: '26%', top: 52, animationDelay: '.9s' }} />
                                        <span className="vaf-star" style={{ left: '60%', top: 56, animationDelay: '1.5s' }} />
                                        <span className="vaf-star" style={{ left: '82%', top: 44, animationDelay: '.3s' }} />
                                        <span className="vaf-star" style={{ left: '44%', top: 66, animationDelay: '2.1s' }} />
                                        <span className="vaf-shoot" style={{ left: '12%', top: 12 }} />
                                    </div>
                                    <div className="relative z-[1]" style={{ transform: 'translateY(11px) scale(1.5)' }}><AgentAvatar mode="thinking" lite /></div>
                                    <ul className="space-y-3 w-full text-[13px] text-gray-200 relative z-[1]">
                                        <li className="flex items-start gap-2.5"><Zap size={16} className="mt-0.5 shrink-0 text-yellow-300" /><span>{t('veylloValueSpeed')}</span></li>
                                        <li className="flex items-start gap-2.5"><Cpu size={16} className="mt-0.5 shrink-0 text-sky-300" /><span>{t('veylloValueNoGpu')}</span></li>
                                        {setupProfile !== 'api' && (
                                            <li className="flex items-start gap-2.5"><HardDrive size={16} className="mt-0.5 shrink-0 text-emerald-300" /><span>{t('veylloValueLocalOk')}</span></li>
                                        )}
                                    </ul>
                                </div>
                                {/* Right: the actual form */}
                                <div className="md:w-3/5 p-8">
                                    <p className="text-sm text-gray-600 leading-relaxed mb-4">{t(setupProfile === 'api' ? 'veylloBodyApi' : 'veylloBody')}</p>
                                    {setupProfile === 'api' && (
                                        <p className="text-sm text-amber-700 leading-relaxed mb-4">{t('veylloApiProfileNote')}</p>
                                    )}
                                    <a
                                        href={veylloDashboardUrl(currentLocale)}
                                        target="_blank"
                                        rel="noopener noreferrer"
                                        className="w-full mb-5 flex items-center justify-center gap-2 px-4 py-2.5 border border-gray-200 rounded-xl text-gray-700 hover:bg-gray-50 transition-colors text-sm font-medium"
                                    >
                                        {t('veylloCreate')} <ExternalLink size={15} />
                                    </a>
                                    <label className="text-sm font-medium text-gray-700 ml-1">{t('veylloKeyLabel')}</label>
                                    <div className="relative mt-1.5 mb-3">
                                        <KeyRound className="absolute left-3.5 top-1/2 -translate-y-1/2 text-gray-400 w-5 h-5" />
                                        <input
                                            type="text"
                                            value={veylloKey}
                                            onChange={(e) => { setVeylloKey(e.target.value); setVeylloError(null); }}
                                            className="w-full pl-11 pr-4 py-3 bg-white border border-gray-200 rounded-xl text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-gray-500 transition-all"
                                            placeholder={t('veylloKeyPlaceholder')}
                                        />
                                    </div>
                                    {veylloError && (
                                        <p className="text-sm text-red-600 bg-red-50 px-3 py-2 rounded-lg mb-3">{veylloError}</p>
                                    )}
                                    <button
                                        type="button"
                                        onClick={handleSaveVeylloKey}
                                        disabled={!veylloKey.trim() || veylloTesting}
                                        className="w-full bg-gray-900 hover:bg-gray-800 text-white font-medium py-3 rounded-xl shadow-sm transition-all flex items-center justify-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                    >
                                        {veylloTesting ? (
                                            <div className="w-5 h-5 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                                        ) : (
                                            <>{t('veylloSave')} <ArrowRight size={18} /></>
                                        )}
                                    </button>
                                    {/* The local step's whole engine choice, above the button that takes the local path
                                        (below it, it read as part of a finished form): the wizard has no model list,
                                        so the engine is all it asks. vLLM only on a supported verdict;
                                        otherwise its reason stays visible. Not under the api profile. */}
                                    {setupProfile !== 'api' && setupVllm && (
                                        <div className="mt-5 pt-4 border-t border-gray-100 text-left" data-wizard-engine>
                                            <div className="text-sm font-medium text-gray-700 ml-1 mb-1.5">{tEngine('label')}</div>
                                            <EngineChoice
                                                label={tEngine('label')}
                                                idPrefix="wizard-engine"
                                                value={engineChoice}
                                                onChange={setEngineChoice}
                                                options={[
                                                    { id: 'llama', name: tEngine('llamaName'), recommended: tEngine('llamaFor'), line: tEngine('llamaLine'), note: tEngine('llamaNote') },
                                                    {
                                                        id: 'vllm', name: tEngine('vllmName'), recommended: tEngine('vllmFor'), line: tEngine('vllmLine'),
                                                        disabled: setupVllm.level !== 'supported',
                                                        note: setupVllm.level === 'supported' ? tEngine('wizardSupported')
                                                            : (tEngine.has(`support.${setupVllm.code}`) && setupVllm.code !== 'supported'
                                                                ? tEngine(`support.${setupVllm.code}`) : ''),
                                                        noteTone: setupVllm.level === 'supported' ? 'muted' : 'amber',
                                                        noteWord: setupVllm.level === 'later' ? tEngine('levelLater') : tEngine('levelUnsupported'),
                                                    },
                                                ]}
                                            />
                                            {engineChoice === 'vllm' && (
                                                <p className="text-xs text-gray-500 mt-2 ml-1">{tEngine('wizardAfterSetup')}</p>
                                            )}
                                        </div>
                                    )}
                                    <button
                                        type="button"
                                        onClick={() => { setStep('setup_2fa'); handleStartSetup2FA(); }}
                                        disabled={veylloTesting}
                                        className="w-full mt-3 py-2 text-sm text-gray-500 hover:text-gray-800 transition-colors disabled:opacity-50"
                                    >
                                        {setupProfile === 'api' ? t('veylloSkipApi') : t('veylloSkip')}
                                    </button>
                                    <p className="text-xs text-gray-400 text-center mt-4 leading-relaxed">{t(setupProfile === 'api' ? 'veylloOtherProvidersApi' : 'veylloOtherProviders')}</p>
                                </div>
                            </div>
                        </div>
                    </motion.div>
                )}
                {!checkingSetup && step === 'setup_2fa' && (
                    <motion.div
                        key="setup_2fa"
                        {...stepAnim}
                        className="w-full max-w-md"
                    >
                        <div className="bg-white rounded-2xl shadow-xl border border-gray-200 overflow-hidden">
                            <div className="bg-gray-50 px-8 py-3 flex items-center gap-2 border-b border-gray-100">
                                <Smartphone size={18} className="text-gray-600" />
                                <span className="text-sm font-medium text-gray-700">{t('twoFAHeader')}</span>
                            </div>
                            <div className="p-8">
                                {bootstrapError && (
                                    <div className="mb-4 p-3 bg-red-50 border border-red-200 rounded-xl text-sm text-red-700">
                                        {bootstrapError}
                                    </div>
                                )}
                                {isLoading && !qrCodeBase64 && (
                                    <div className="flex flex-col items-center justify-center py-8">
                                        <div className="w-10 h-10 border-2 border-gray-300 border-t-gray-900 rounded-full animate-spin mb-4" />
                                        <p className="text-sm text-gray-500">{t('creatingAccount')}</p>
                                    </div>
                                )}
                                {!isLoading && !bootstrapError && (
                                    <>
                                        <h2 className="text-lg font-semibold text-gray-900 mb-1">{t('scanTitle')}</h2>
                                        <p className="text-sm text-gray-500 mb-6">{t('scanSubtitle')}</p>
                                        {qrCodeBase64 && (
                                            <div className="flex justify-center mb-6">
                                                <img src={`data:image/png;base64,${qrCodeBase64}`} alt={tAuth('qrAlt')} className="w-44 h-44 border border-gray-200 rounded-xl p-2" />
                                            </div>
                                        )}
                                        {twoFASecret && (
                                            <div className="mb-6">
                                                <p className="text-xs text-gray-500 text-center mb-1.5">{t('manualKeyHint')}</p>
                                                <button
                                                    type="button"
                                                    onClick={() => { copyText(twoFASecret); setSecretCopied(true); setTimeout(() => setSecretCopied(false), 1500); }}
                                                    className="w-full flex items-center justify-center gap-2 px-3 py-2.5 rounded-xl bg-gray-50 border border-gray-200 hover:bg-gray-100 active:bg-gray-200 transition-colors font-mono text-sm tracking-wider text-gray-800"
                                                    title={t('copyToClipboard')}
                                                >
                                                    <span className="break-all">{twoFASecret}</span>
                                                    {secretCopied ? <Check size={15} className="shrink-0 text-green-600" /> : <Copy size={15} className="shrink-0 text-gray-400" />}
                                                </button>
                                            </div>
                                        )}
                                        <div className="space-y-1.5 mb-5">
                                            <label className="text-sm font-medium text-gray-700 ml-1">{t('authCodeLabel')}</label>
                                            <input
                                                type="text"
                                                value={twoFACode}
                                                onChange={(e) => { setTwoFACode(e.target.value.replace(/\D/g, '').slice(0, 6)); setTwoFAError(null); }}
                                                className="w-full px-4 py-3 bg-white border border-gray-200 rounded-xl text-gray-900 font-mono text-center text-lg tracking-widest focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-gray-500"
                                                placeholder="000000"
                                                maxLength={6}
                                                autoFocus
                                            />
                                        </div>
                                        {twoFAError && (
                                            <p className="text-sm text-red-600 bg-red-50 px-3 py-2 rounded-lg mb-4">{twoFAError}</p>
                                        )}
                                        <button
                                            type="button"
                                            onClick={handleWizard2FAVerify}
                                            disabled={twoFACode.length < 6 || isLoading}
                                            className="w-full bg-gray-900 hover:bg-gray-800 text-white font-medium py-3 rounded-xl shadow-sm transition-all flex items-center justify-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                        >
                                            {isLoading ? (
                                                <div className="w-5 h-5 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                                            ) : (
                                                <><CheckCircle size={18} /> {t('finishSetup')}</>
                                            )}
                                        </button>
                                    </>
                                )}
                                {!isLoading && bootstrapError && (
                                    <button
                                        type="button"
                                        onClick={() => { setBootstrapError(null); handleStartSetup2FA(); }}
                                        className="w-full mt-4 bg-gray-900 hover:bg-gray-800 text-white font-medium py-3 rounded-xl shadow-sm transition-all dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                    >
                                        {t('retry')}
                                    </button>
                                )}
                            </div>
                        </div>
                    </motion.div>
                )}
            </AnimatePresence>
        </div>
    );
}
