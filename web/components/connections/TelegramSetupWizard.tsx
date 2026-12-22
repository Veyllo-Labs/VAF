'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

import React, { useState, useEffect, useRef } from 'react';
import { useTranslations } from 'next-intl';
import { useDialogFocus } from '@/hooks/useDialogFocus';
import {
    X, ChevronRight, ChevronLeft, Check, Copy, ExternalLink,
    MessageCircle, Shield, Loader2, AlertCircle, CheckCircle2, UserPlus
} from 'lucide-react';
import { cn } from '@/lib/utils';
import { copyText } from '@/lib/clipboard';
import { SetupStepper } from '@/components/connections/SetupWizardShell';
import { looksLikePastedInstructions } from '@/lib/botTokenPaste';

/** Relative /api/: the backend that serves the page answers it on the same origin. */
const api = (path: string) => path.startsWith('/') ? path : `/${path}`;

interface TelegramSetupWizardProps {
    isOpen: boolean;
    onClose: () => void;
    onComplete: (config: TelegramConfig) => void;
    existingConfig?: TelegramConfig;
}

export interface TelegramConfig {
    bot_token: string;
    verified: boolean;
    enabled: boolean;
    whitelist?: Array<{ telegram_user_id: string; telegram_username?: string; user_scope_id?: string; vaf_username?: string }>;
}

// The header's words per step come from the catalogue (settings.telegramWizard).
const STEPS = [
    { id: 'intro' },
    { id: 'create' },
    { id: 'token' },
    { id: 'verify' },
    { id: 'whitelist' },
    { id: 'complete' },
] as const;

// A hint names the token step by the number the stepper draws, so moving a step cannot leave
// the copy pointing at the wrong circle.
const TOKEN_STEP = STEPS.findIndex(s => s.id === 'token') + 1;

export default function TelegramSetupWizard({ isOpen, onClose, onComplete, existingConfig }: TelegramSetupWizardProps) {
    const t = useTranslations('settings.telegramWizard');
    const tBot = useTranslations('settings.botSetup');
    const tCommon = useTranslations('common');
    const stepWords: Record<typeof STEPS[number]['id'], readonly [string, string]> = {
        intro: [t('stepIntroTitle'), t('stepIntroSubtitle')],
        create: [t('stepCreateTitle'), t('stepCreateSubtitle')],
        token: [t('stepTokenTitle'), t('stepTokenSubtitle')],
        verify: [t('stepVerifyTitle'), t('stepVerifySubtitle')],
        whitelist: [t('stepWhitelistTitle'), t('stepWhitelistSubtitle')],
        complete: [t('stepCompleteTitle'), t('stepCompleteSubtitle')],
    };
    const [currentStep, setCurrentStep] = useState(0);
    // The stored token never comes back to the browser (vaf/core/channel_secrets.py): the
    // field starts empty, and a bot that is already verified says so instead.
    const [botToken, setBotToken] = useState('');
    const tokenStored = Boolean(existingConfig?.verified);
    const [verificationCode, setVerificationCode] = useState('');
    const [isVerifying, setIsVerifying] = useState(false);
    const [verificationStatus, setVerificationStatus] = useState<'pending' | 'waiting' | 'success' | 'error'>('pending');
    const [errorMessage, setErrorMessage] = useState('');
    const [telegramUser, setTelegramUser] = useState<{ id: string; username?: string } | null>(null);
    const [copied, setCopied] = useState(false);
    const [whitelistAdded, setWhitelistAdded] = useState(false);
    const [whitelistError, setWhitelistError] = useState('');
    const [isAddingWhitelist, setIsAddingWhitelist] = useState(false);

    useEffect(() => {
        if (currentStep === 3 && !verificationCode) {
            const code = Math.floor(100000 + Math.random() * 900000).toString();
            setVerificationCode(code);
        }
    }, [currentStep, verificationCode]);

    const handleCopyCode = async () => {
        await copyText(verificationCode);
        setCopied(true);
        setTimeout(() => setCopied(false), 2000);
    };

    const handleStartVerification = async () => {
        // The instruction lines the reader may copy from the verify step, as shown: the waiting
        // line, the line before the code, and the numbered "send the code" line without its code,
        // so a pasted line matches whatever code it carried.
        const shownPhrases = [
            tBot('waiting'),
            t('waitingSendCode'),
            t.markup('verifyStep2', { digits: '', code: (chunks) => chunks }),
        ];
        if (looksLikePastedInstructions(botToken, shownPhrases)) {
            setVerificationStatus('error');
            setErrorMessage(t('instructionsPasted', { step: TOKEN_STEP, name: t('stepTokenTitle') }));
            return;
        }

        setIsVerifying(true);
        setVerificationStatus('waiting');
        setErrorMessage('');

        try {
            const response = await fetch(api('api/telegram/start-verification'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({
                    bot_token: botToken,
                    verification_code: verificationCode
                }),
            });

            if (!response.ok) {
                const err = await response.json();
                throw new Error(err.detail || tBot('startFailed'));
            }

            const pollInterval = setInterval(async () => {
                try {
                    const statusRes = await fetch(api('api/telegram/verification-status'), { credentials: 'include' });
                    const status = await statusRes.json();

                    if (status.verified) {
                        clearInterval(pollInterval);
                        setVerificationStatus('success');
                        setTelegramUser({
                            id: status.telegram_user_id,
                            username: status.telegram_username
                        });
                        setIsVerifying(false);
                    } else if (status.error) {
                        clearInterval(pollInterval);
                        setVerificationStatus('error');
                        setErrorMessage(status.error);
                        setIsVerifying(false);
                    }
                } catch {
                    // continue polling
                }
            }, 2000);

            setTimeout(() => {
                clearInterval(pollInterval);
                if (verificationStatus === 'waiting') {
                    setVerificationStatus('error');
                    setErrorMessage(tBot('timedOut'));
                    setIsVerifying(false);
                }
            }, 300000);

        } catch (error: unknown) {
            setVerificationStatus('error');
            setErrorMessage(error instanceof Error ? error.message : t('connectFailed'));
            setIsVerifying(false);
        }
    };

    const handleAddToWhitelist = async () => {
        if (!telegramUser?.id) return;
        setIsAddingWhitelist(true);
        setWhitelistError('');
        try {
            const response = await fetch(api('api/telegram/whitelist-add'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({
                    telegram_user_id: telegramUser.id,
                    telegram_username: telegramUser.username || undefined
                }),
            });
            if (!response.ok) {
                const err = await response.json();
                throw new Error(err.detail || t('addFailed'));
            }
            setWhitelistAdded(true);
        } catch (error: unknown) {
            setWhitelistError(error instanceof Error ? error.message : t('addFailed'));
        } finally {
            setIsAddingWhitelist(false);
        }
    };

    const handleComplete = () => {
        onComplete({
            bot_token: botToken,
            verified: true,
            enabled: true,
        });
        onClose();
    };

    const canProceed = () => {
        switch (currentStep) {
            case 0: return true;
            case 1: return true;
            case 2: return botToken.length > 30;
            case 3: return verificationStatus === 'success';
            case 4: return whitelistAdded;
            case 5: return true;
            default: return false;
        }
    };

    const nextStep = () => {
        if (canProceed() && currentStep < STEPS.length - 1) setCurrentStep(currentStep + 1);
        else if (currentStep === 4 && !canProceed() && whitelistAdded) setCurrentStep(5);
        else if (currentStep < STEPS.length - 1) setCurrentStep(currentStep + 1);
    };

    const prevStep = () => {
        if (currentStep > 0) setCurrentStep(currentStep - 1);
    };

    const dialogRef = useRef<HTMLDivElement>(null);
    useDialogFocus(dialogRef, isOpen);

    if (!isOpen) return null;

    const account = telegramUser
        ? (telegramUser.username ? `@${telegramUser.username}` : t('accountId', { id: telegramUser.id }))
        : '';

    return (
        <div ref={dialogRef} role="dialog" aria-labelledby="telegram-setup-title" aria-modal="true" tabIndex={-1} className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 backdrop-blur-sm max-md:p-0 focus:outline-none">
            <div className="bg-white rounded-2xl shadow-2xl w-full max-w-2xl mx-4 overflow-hidden border border-gray-200 max-md:max-w-none max-md:mx-0 max-md:h-[100dvh] max-md:rounded-none max-md:border-0 max-md:flex max-md:flex-col">
                <div className="flex items-center justify-between p-6 border-b border-gray-200 bg-gray-50 max-md:p-4 max-md:shrink-0">
                    <div className="flex items-center gap-3">
                        <div className="w-10 h-10 rounded-xl bg-gray-900 dark:bg-[#2e2e2e] flex items-center justify-center">
                            <MessageCircle className="w-5 h-5 text-white" />
                        </div>
                        <div>
                            <h2 id="telegram-setup-title" className="text-xl font-bold text-gray-900">{stepWords[STEPS[currentStep].id][0]}</h2>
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

                <div className="p-6 min-h-[350px] max-md:min-h-0 max-md:flex-1 max-md:overflow-y-auto max-md:p-4">
                    {/* Step 0: Intro */}
                    {currentStep === 0 && (
                        <div className="space-y-6">
                            <div className="text-center py-8">
                                <div className="w-20 h-20 mx-auto rounded-2xl bg-gray-900 dark:bg-[#2e2e2e] flex items-center justify-center mb-4">
                                    <MessageCircle className="w-10 h-10 text-white" />
                                </div>
                                <h3 className="text-2xl font-bold text-gray-900 mb-2">{t('introHeading')}</h3>
                                <p className="text-gray-500 max-w-md mx-auto">
                                    {t('introBody')}
                                </p>
                            </div>
                            <div className="grid grid-cols-2 gap-4">
                                <div className="p-4 rounded-xl bg-gray-50 border border-gray-200">
                                    <Shield className="w-8 h-8 text-green-600 mb-2" />
                                    <h4 className="font-semibold text-gray-900">{tBot('secure')}</h4>
                                    <p className="text-sm text-gray-500">{t('secureDesc')}</p>
                                </div>
                                <div className="p-4 rounded-xl bg-gray-50 border border-gray-200">
                                    <MessageCircle className="w-8 h-8 text-gray-700 mb-2" />
                                    <h4 className="font-semibold text-gray-900">{tBot('realtime')}</h4>
                                    <p className="text-sm text-gray-500">{t('realtimeDesc')}</p>
                                </div>
                            </div>
                        </div>
                    )}

                    {/* Step 1: Create Bot */}
                    {currentStep === 1 && (
                        <div className="space-y-6">
                            <h3 className="text-lg font-semibold text-gray-900">{t('createHeading')}</h3>
                            <ol className="space-y-4">
                                <li className="flex gap-3">
                                    <span className="w-6 h-6 rounded-full bg-gray-900 dark:bg-[#2e2e2e] text-white text-sm flex items-center justify-center flex-shrink-0">1</span>
                                    <div>
                                        <p className="text-gray-900">{t('createStep1')}</p>
                                        <a href="https://t.me/BotFather" target="_blank" rel="noopener noreferrer" className="text-gray-600 hover:text-gray-900 flex items-center gap-1 text-sm underline">
                                            t.me/BotFather <ExternalLink className="w-3 h-3" />
                                        </a>
                                    </div>
                                </li>
                                <li className="flex gap-3">
                                    <span className="w-6 h-6 rounded-full bg-gray-900 dark:bg-[#2e2e2e] text-white text-sm flex items-center justify-center flex-shrink-0">2</span>
                                    <p className="text-gray-900">{t.rich('createStep2', { code: (chunks) => <code className="bg-gray-100 px-1 rounded">{chunks}</code> })}</p>
                                </li>
                                <li className="flex gap-3">
                                    <span className="w-6 h-6 rounded-full bg-gray-900 dark:bg-[#2e2e2e] text-white text-sm flex items-center justify-center flex-shrink-0">3</span>
                                    <p className="text-gray-900">{t('createStep3')}</p>
                                </li>
                            </ol>
                        </div>
                    )}

                    {/* Step 2: Enter Token */}
                    {currentStep === 2 && (
                        <div className="space-y-6">
                            <h3 className="text-lg font-semibold text-gray-900">{tBot('tokenHeading')}</h3>
                            <p className="text-gray-500">{t('tokenIntro')}</p>
                            <div className="space-y-2">
                                <label className="text-sm text-gray-600">{tBot('tokenLabel')}</label>
                                <input
                                    type="password"
                                    value={botToken}
                                    onChange={(e) => setBotToken(e.target.value)}
                                    placeholder={t('tokenPlaceholder')}
                                    className="w-full px-4 py-3 rounded-xl bg-white border border-gray-300 text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-transparent"
                                />
                                <p className="text-xs text-gray-400">{t('tokenHint')}</p>
                                {tokenStored && !botToken && (
                                    <p className="text-xs text-gray-500">{tBot('tokenStored')}</p>
                                )}
                            </div>
                            {botToken.length > 0 && botToken.length < 30 && (
                                <div className="flex items-center gap-2 text-amber-600 text-sm">
                                    <AlertCircle className="w-4 h-4" />
                                    {tBot('tokenTooShort')}
                                </div>
                            )}
                            {botToken.length >= 30 && (
                                <div className="flex items-center gap-2 text-green-600 text-sm">
                                    <CheckCircle2 className="w-4 h-4" />
                                    {tBot('tokenLooksRight')}
                                </div>
                            )}
                        </div>
                    )}

                    {/* Step 3: Verify Bot */}
                    {currentStep === 3 && (
                        <div className="space-y-6">
                            <h3 className="text-lg font-semibold text-gray-900">{t('verifyHeading')}</h3>
                            <p className="text-gray-500">{t('verifyIntro', { step: TOKEN_STEP })}</p>

                            {verificationStatus === 'pending' && (
                                <>
                                    <div className="p-6 rounded-xl bg-gray-50 border border-gray-200 text-center">
                                        <p className="text-sm text-gray-500 mb-2">{tBot('codeLabel')}</p>
                                        <div className="flex items-center justify-center gap-2">
                                            <span className="text-4xl font-mono font-bold text-gray-900 tracking-widest">{verificationCode}</span>
                                            <button onClick={handleCopyCode} title={tBot('copyCode')} aria-label={tBot('copyCode')} className="p-2 hover:bg-gray-200 rounded-lg transition-colors">
                                                {copied ? <Check className="w-5 h-5 text-green-600" /> : <Copy className="w-5 h-5 text-gray-500" />}
                                            </button>
                                        </div>
                                    </div>
                                    <ol className="space-y-2 text-sm text-gray-500">
                                        <li>1. {t('verifyStep1')}</li>
                                        <li>2. {t.rich('verifyStep2', { digits: verificationCode, code: (chunks) => <code className="text-gray-900 bg-gray-100 px-1 rounded">{chunks}</code> })}</li>
                                        <li>3. {t('verifyStep3', { button: tBot('startVerification') })}</li>
                                    </ol>
                                    <button
                                        onClick={handleStartVerification}
                                        className="w-full py-3 rounded-xl bg-gray-900 hover:bg-gray-800 text-white font-medium transition-colors dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                    >
                                        {tBot('startVerification')}
                                    </button>
                                </>
                            )}

                            {verificationStatus === 'waiting' && (
                                <div className="text-center space-y-6">
                                    <Loader2 className="w-12 h-12 text-gray-600 animate-spin mx-auto" />
                                    <p className="text-gray-900 font-medium">{tBot('waiting')}</p>
                                    <p className="text-sm text-gray-500">{t('waitingSendCode')}</p>
                                    <div className="p-6 rounded-xl bg-gray-50 border border-gray-200 text-center">
                                        <div className="flex items-center justify-center gap-2">
                                            <span className="text-4xl font-mono font-bold text-gray-900 tracking-widest">
                                                {verificationCode}
                                            </span>
                                            <button
                                                onClick={handleCopyCode}
                                                className="p-2 hover:bg-gray-200 rounded-lg transition-colors"
                                                title={tBot('copyCode')}
                                                aria-label={tBot('copyCode')}
                                            >
                                                {copied ? <Check className="w-5 h-5 text-green-600" /> : <Copy className="w-5 h-5 text-gray-500" />}
                                            </button>
                                        </div>
                                    </div>
                                </div>
                            )}

                            {verificationStatus === 'success' && telegramUser && (
                                <div className="text-center py-8">
                                    <div className="w-16 h-16 rounded-full bg-green-500 flex items-center justify-center mx-auto mb-4">
                                        <Check className="w-8 h-8 text-white" />
                                    </div>
                                    <p className="text-gray-900 font-medium text-lg">{tBot('verified')}</p>
                                    <p className="text-gray-500 mt-2">{t('verifiedAs', { account })}</p>
                                </div>
                            )}

                            {verificationStatus === 'error' && (
                                <div className="text-center py-8">
                                    <div className="w-16 h-16 rounded-full bg-red-500 flex items-center justify-center mx-auto mb-4">
                                        <X className="w-8 h-8 text-white" />
                                    </div>
                                    <p className="text-gray-900 font-medium text-lg">{tBot('failed')}</p>
                                    <p className="text-red-600 mt-2">{errorMessage}</p>
                                    <button onClick={() => setVerificationStatus('pending')} className="mt-4 px-4 py-2 rounded-lg bg-gray-100 hover:bg-gray-200 text-gray-900 transition-colors">
                                        {tBot('tryAgain')}
                                    </button>
                                </div>
                            )}
                        </div>
                    )}

                    {/* Step 4: Whitelist */}
                    {currentStep === 4 && (
                        <div className="space-y-6">
                            <h3 className="text-lg font-semibold text-gray-900">{t('whitelistHeading')}</h3>
                            <p className="text-gray-500">{t('whitelistIntro')}</p>

                            <div className="p-4 rounded-xl bg-amber-50 border border-amber-200">
                                <p className="text-sm font-medium text-amber-800">
                                    {t('whitelistWarning')}
                                </p>
                            </div>

                            {telegramUser && (
                                <div className="p-4 rounded-xl bg-gray-50 border border-gray-200">
                                    <p className="text-sm text-gray-500 mb-1">{t('verifiedAccount')}</p>
                                    <p className="text-gray-900 font-medium">{account}</p>
                                    {!whitelistAdded ? (
                                        <button
                                            onClick={handleAddToWhitelist}
                                            disabled={isAddingWhitelist}
                                            className="mt-3 flex items-center gap-2 px-4 py-2 rounded-lg bg-gray-900 hover:bg-gray-800 text-white font-medium disabled:opacity-50 dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                        >
                                            {isAddingWhitelist ? <Loader2 className="w-4 h-4 animate-spin" /> : <UserPlus className="w-4 h-4" />}
                                            <span>{t('addToWhitelist')}</span>
                                        </button>
                                    ) : (
                                        <div className="mt-3 flex items-center gap-2 text-green-600">
                                            <CheckCircle2 className="w-5 h-5" />
                                            {t('addedToWhitelist')}
                                        </div>
                                    )}
                                    {whitelistError && <p className="text-red-600 text-sm mt-2">{whitelistError}</p>}
                                </div>
                            )}
                        </div>
                    )}

                    {/* Step 5: Complete */}
                    {currentStep === 5 && (
                        <div className="text-center py-8">
                            <div className="w-20 h-20 mx-auto rounded-2xl bg-green-500 flex items-center justify-center mb-4">
                                <Check className="w-10 h-10 text-white" />
                            </div>
                            <h3 className="text-2xl font-bold text-gray-900 mb-2">{tBot('completeHeading')}</h3>
                            <p className="text-gray-500 max-w-md mx-auto mb-6">
                                {t('completeBody')}
                            </p>
                            {telegramUser && (
                                <div className="p-4 rounded-xl bg-gray-50 border border-gray-200 inline-block">
                                    <p className="text-sm text-gray-500">{t('whitelisted')}</p>
                                    <p className="text-lg text-gray-900 font-medium">{account}</p>
                                </div>
                            )}
                        </div>
                    )}
                </div>

                <div className="flex items-center justify-between p-6 border-t border-gray-200 bg-gray-50 max-md:p-4 max-md:shrink-0">
                    <button
                        onClick={prevStep}
                        disabled={currentStep === 0}
                        className={cn(
                            "flex items-center gap-2 px-4 py-2 rounded-lg transition-colors",
                            currentStep === 0 ? "text-gray-300 cursor-not-allowed" : "text-gray-600 hover:bg-gray-200"
                        )}
                    >
                        <ChevronLeft className="w-4 h-4" /> {tCommon('back')}
                    </button>

                    {currentStep < STEPS.length - 1 ? (
                        <button
                            onClick={nextStep}
                            disabled={currentStep === 4 ? !whitelistAdded : !canProceed()}
                            className={cn(
                                "flex items-center gap-2 px-6 py-2 rounded-lg font-medium transition-colors",
                                (currentStep === 4 ? whitelistAdded : canProceed())
                                    ? "bg-gray-900 hover:bg-gray-800 text-white dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                                    : "bg-gray-200 text-gray-400 cursor-not-allowed"
                            )}
                        >
                            {tCommon('next')} <ChevronRight className="w-4 h-4" />
                        </button>
                    ) : (
                        <button
                            onClick={handleComplete}
                            className="flex items-center gap-2 px-6 py-2 rounded-lg font-medium bg-green-500 hover:bg-green-600 text-white transition-colors"
                        >
                            <Check className="w-4 h-4" /> {tBot('finishSetup')}
                        </button>
                    )}
                </div>
            </div>
        </div>
    );
}
