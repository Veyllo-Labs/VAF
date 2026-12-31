'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

import React, { useState, useEffect, useCallback, useRef } from 'react';
import { useDialogFocus } from '@/hooks/useDialogFocus';
import { accountLines, codedText, knowsCode } from '@/lib/apiRefusal';
import { latestGate } from '@/lib/latestOnly';
import { refusalCode, setupProblem, startRefusalIsExpected, type SetupProblem, type SetupStage } from '@/lib/whatsappSetup';
import { useTranslations } from 'next-intl';
import { X, Loader2, CheckCircle2, AlertCircle, Phone, Bot, AlertTriangle } from 'lucide-react';

const api = (path: string) => path.startsWith('/') ? path : `/${path}`;

const MAIN_BTN = 'w-full px-3 py-2 bg-gray-900 text-white rounded-lg hover:bg-gray-800 dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none';
const SECOND_BTN = 'w-full px-3 py-2 border border-gray-300 text-gray-700 rounded-lg hover:bg-gray-50';

/** One red (or, for a link that worked, amber) line; a list of accounts keeps its line breaks. */
function Alert({ text, linked = false }: { text: string; linked?: boolean }) {
    return (
        <div role="alert" className={`flex items-start gap-2 p-3 rounded-lg text-sm ${linked ? 'bg-amber-50 text-amber-800' : 'bg-red-50 text-red-700'}`}>
            {linked ? <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" /> : <AlertCircle className="w-4 h-4 mt-0.5 shrink-0" />}
            <span className="min-w-0 max-h-[40vh] overflow-y-auto whitespace-pre-line break-words [overflow-wrap:anywhere]">{text}</span>
        </div>
    );
}

interface WhatsAppSetupWizardProps {
    isOpen: boolean;
    onClose: () => void;
    onComplete: () => void;
}

// The account scanned in step one is the AGENT's own WhatsApp number: the agent writes to
// contacts and other people from it, and nobody chats with the agent from that phone.
// Step two optionally registers the number the user chats FROM (their main-user number),
// which is what makes the owner reachable on WhatsApp. Nothing is added automatically.
export default function WhatsAppSetupWizard({ isOpen, onClose, onComplete }: WhatsAppSetupWizardProps) {
    const t = useTranslations('settings.whatsappWizard');
    const ta = useTranslations('settings.whatsappAnswers');
    const tc = useTranslations('common');
    const [step, setStep] = useState<'qr' | 'linked' | 'done' | 'error'>('qr');
    // The code as the server's own PNG (base64): the image is a data URL, nothing is fetched elsewhere.
    const [qrPng, setQrPng] = useState<string | null>(null);
    const [linkedPhone, setLinkedPhone] = useState<string | null>(null);
    const [ownerNumber, setOwnerNumber] = useState<string | null>(null);
    const [phoneNumber, setPhoneNumber] = useState('');
    const [error, setError] = useState('');
    // What the error screen offers for the answer in `error` (lib/whatsappSetup.ts).
    const [problem, setProblem] = useState<SetupProblem | null>(null);
    // Why WhatsApp did not start after the link; apart from `error`, which the number field clears.
    const [startError, setStartError] = useState('');
    // Set once `/qr/start` has answered: before that the poll would read the flow the reset or
    // the start is still ending.
    const [polling, setPolling] = useState(false);
    // Each run of the flow takes a token; an answer of an earlier run, or one that arrives after
    // the window closed, is dropped.
    const runs = useRef(latestGate());
    const [waitingMsg, setWaitingMsg] = useState('');
    const [isAddingOwner, setIsAddingOwner] = useState(false);

    const finish = useCallback(() => {
        setStep('done');
        setTimeout(() => { onComplete(); onClose(); }, 1500);
    }, [onComplete, onClose]);

    const showProblem = useCallback((text: string, code: unknown, stage: SetupStage, known: boolean) => {
        // A new run: a poll still under way must not clear this answer.
        runs.current.begin();
        setPolling(false);
        setQrPng(null);
        setWaitingMsg('');
        setError(text);
        setProblem(setupProblem(code, stage, known));
        setStep('error');
    }, []);

    // The link is live: start WhatsApp so the agent number is reachable. The first time this is
    // refused because the switch is still off, which the last step says to turn on.
    const startLinked = useCallback(async (run: number) => {
        let text = '';
        try {
            const res = await fetch(api('api/whatsapp/start'), { method: 'POST', credentials: 'include' });
            const body = await res.json().catch(() => null);
            if (res.ok) text = accountLines(ta, body?.refused_accounts, ta('start_failed')).join('\n');
            else if (!startRefusalIsExpected(body?.code)) text = codedText(ta, body, ta('start_failed'));
        } catch {
            text = t('backendUnreachable');
        }
        if (runs.current.isLatest(run)) setStartError(text);
    }, [t, ta]);

    const pollQr = useCallback(async () => {
        const run = runs.current.peek();
        try {
            const res = await fetch(api('api/whatsapp/qr'), { credentials: 'include' });
            const data = res.ok ? await res.json() : await res.json().catch(() => null);
            if (!runs.current.isLatest(run)) return;
            if (!res.ok) {
                const code = refusalCode(res.status, data);
                if (knowsCode(ta, code) || res.status === 403) {
                    showProblem(codedText(ta, { ...data, code }, t('serverError', { status: res.status })), code, 'flow', knowsCode(ta, code));
                    return;
                }
                setError(res.status >= 500 ? t('backendUnreachable') : t('serverError', { status: res.status }));
                return;
            }
            if (data.status === 'connected') {
                // A new run, so a second poll still under way does not start WhatsApp again.
                const linked = runs.current.begin();
                setPolling(false);
                setQrPng(null);
                setWaitingMsg('');
                setError('');
                setLinkedPhone(data.phone || null);
                setStep('linked');
                startLinked(linked);
                return;
            }
            if (data.status === 'qr' && data.qr_png) {
                setQrPng(String(data.qr_png || ''));
                setError('');
                setWaitingMsg('');
                return;
            }
            if (data.status === 'error' && data.error) {
                showProblem(codedText(ta, data, t('backendUnreachable')), data.code, 'flow', knowsCode(ta, data.code));
                return;
            }
            if (data.status === 'waiting') {
                setError('');
                setWaitingMsg(codedText(ta, data, ta('waiting')));
            }
        } catch {
            if (runs.current.isLatest(run)) setError(t('backendUnreachable'));
        }
    }, [t, ta, showProblem, startLinked]);

    const startQrFlow = async (resetFirst = false) => {
        const run = runs.current.begin();
        setStep('qr');
        setError('');
        setStartError('');
        setProblem(null);
        setPolling(false);
        setQrPng(null);
        setWaitingMsg(ta('waiting'));
        setLinkedPhone(null);
        // One call of the flow; false when it was refused, failed or belongs to an earlier run.
        const went = async (stage: 'reset' | 'start') => {
            try {
                const res = await fetch(api(`api/whatsapp/qr/${stage}`), { method: 'POST', credentials: 'include' });
                const body = await res.json().catch(() => null);
                if (!runs.current.isLatest(run)) return false;
                if (res.ok) return true;
                const code = refusalCode(res.status, body);
                showProblem(codedText(ta, { ...body, code }, t('serverError', { status: res.status })), code, stage, knowsCode(ta, code));
            } catch {
                if (runs.current.isLatest(run)) showProblem(t('backendUnreachable'), null, stage, true);
            }
            return false;
        };
        if (resetFirst && !(await went('reset'))) return;
        if (!(await went('start'))) return;
        setPolling(true);
        pollQr();
    };

    useEffect(() => {
        if (!isOpen) return;
        let cancelled = false;
        const gate = runs.current;
        // What an earlier opening left on the screen is not this one's.
        setStep('qr');
        setPolling(false);
        setError('');
        setStartError('');
        setQrPng(null);
        (async () => {
            try {
                const statusRes = await fetch(api('api/whatsapp/status'), { credentials: 'include' });
                const status = await statusRes.json();
                if (cancelled) return;
                if (status.linked) {
                    // Already linked: show the agent number and the owner-number step.
                    setLinkedPhone(status.linked_phone || null);
                    setOwnerNumber(status.owner_number || null);
                    setStep('linked');
                    setQrPng(null);
                    setError('');
                    setWaitingMsg('');
                    return;
                }
            } catch (_) {}
            if (!cancelled) startQrFlow();
        })();
        return () => { cancelled = true; gate.begin(); };
    }, [isOpen]);

    useEffect(() => {
        // Only poll while the wizard is actually open. The wizard is always mounted
        // inside SettingsModal (hidden via `if (!isOpen) return null`), and `step`
        // defaults to 'qr', so without the isOpen guard the hidden component would
        // poll /api/whatsapp/qr every ~1.5s for the whole time Settings is open,
        // even when the user never opened WhatsApp setup.
        if (!isOpen || step !== 'qr' || !polling) return;
        const timer = setInterval(pollQr, qrPng ? 2500 : 1500);
        return () => clearInterval(timer);
    }, [isOpen, step, polling, qrPng, pollQr]);

    const handleAddOwnerNumber = async () => {
        const phone = phoneNumber.trim().replace(/\s/g, '');
        if (!phone || phone.length < 10) {
            setError(t('invalidPhone'));
            return;
        }
        setIsAddingOwner(true);
        setError('');
        try {
            const res = await fetch(api('api/whatsapp/whitelist/add'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({ phone_number: phone.startsWith('+') ? phone : `+${phone}` }),
            });
            if (!res.ok) {
                setError(codedText(ta, await res.json().catch(() => null), t('registerFailed')));
                return;
            }
            finish();
        } catch {
            setError(t('backendUnreachable'));
        } finally {
            setIsAddingOwner(false);
        }
    };

    // Linked all the same: the page behind reads the connection again.
    const close = step === 'error' && problem?.linked ? onComplete : onClose;

    const dialogRef = useRef<HTMLDivElement>(null);
    useDialogFocus(dialogRef, isOpen);

    if (!isOpen) return null;

    return (
        <div ref={dialogRef} role="dialog" aria-labelledby="whatsapp-setup-title" aria-modal="true" tabIndex={-1} className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 max-md:p-0 focus:outline-none">
            <div className="bg-white rounded-2xl shadow-xl max-w-md w-full p-6 max-md:max-w-none max-md:mx-0 max-md:h-[100dvh] max-md:rounded-none max-md:border-0 max-md:flex max-md:flex-col max-md:overflow-y-auto max-md:p-4">
                <div className="flex items-center justify-between mb-6">
                    <h3 id="whatsapp-setup-title" className="text-lg font-semibold text-gray-900">{t('title')}</h3>
                    <button type="button" onClick={close} aria-label={tc('close')} className="p-1 hover:bg-gray-100 rounded-lg">
                        <X className="w-5 h-5 text-gray-500" />
                    </button>
                </div>

                {step === 'qr' && (
                    <div className="space-y-4">
                        <div className="flex items-start gap-2 p-3 bg-gray-50 rounded-lg text-sm text-gray-700">
                            <Bot className="w-5 h-5 text-gray-500 shrink-0 mt-0.5" />
                            <p>{t('agentNumberIntro')}</p>
                        </div>
                        <div className="flex items-start gap-2 p-3 bg-amber-50 border border-amber-200 rounded-lg text-sm text-amber-800">
                            <AlertTriangle className="w-5 h-5 text-amber-600 shrink-0 mt-0.5" />
                            <p>{t('tosWarning')}</p>
                        </div>
                        <p className="text-sm text-gray-600">{t('scanInstructions')}</p>
                        <p className="text-xs text-gray-500">{t('loggingInHint')}</p>
                        {qrPng ? (
                            <div className="flex justify-center p-4 bg-white border rounded-xl">
                                <img
                                    src={'data:image/png;base64,' + qrPng}
                                    alt={t('qrAlt')}
                                    className="w-64 h-64 rounded-xl border border-gray-200 bg-white [image-rendering:pixelated]"
                                />
                            </div>
                        ) : (
                            <div className="flex flex-col items-center justify-center p-8 gap-3">
                                <Loader2 className="w-12 h-12 text-gray-400 animate-spin" />
                                {waitingMsg && <p className="text-sm text-gray-500 text-center">{waitingMsg}</p>}
                            </div>
                        )}
                        {error && <Alert text={error} />}
                    </div>
                )}

                {step === 'linked' && (
                    <div className="space-y-4">
                        <div className="flex items-center gap-2 p-3 bg-green-50 text-green-700 rounded-lg">
                            <CheckCircle2 className="w-5 h-5 shrink-0" />
                            <span>
                                {linkedPhone
                                    ? t('linkedWithNumber', { phone: linkedPhone })
                                    : t('linkedNoNumber')}
                            </span>
                        </div>
                        <p className="text-sm text-gray-600">{t('agentRole')}</p>
                        <p className="text-xs text-gray-500">
                            {t('wrongAccount')}{' '}
                            <button
                                type="button"
                                onClick={() => startQrFlow(true)}
                                className="text-blue-600 hover:underline"
                            >
                                {t('relink')}
                            </button>
                        </p>
                        <div className="pt-2 border-t border-gray-200">
                            <p className="text-sm font-medium text-gray-800">{t('ownNumberTitle')}</p>
                            <p className="text-sm text-gray-600 mt-1">{t('ownNumberDesc')}</p>
                            <div className="flex gap-2 mt-3">
                                <input
                                    type="tel"
                                    placeholder={ownerNumber || '+49 123 456789'}
                                    title={ownerNumber ? t('registeredHint', { phone: ownerNumber }) : undefined}
                                    value={phoneNumber}
                                    onChange={(e) => setPhoneNumber(e.target.value)}
                                    className="flex-1 min-w-0 px-3 py-2 border border-gray-200 rounded-lg focus:ring-2 focus:ring-green-500 focus:border-transparent"
                                />
                                <button
                                    onClick={handleAddOwnerNumber}
                                    disabled={isAddingOwner || !phoneNumber.trim()}
                                    className="px-4 py-2 bg-green-600 text-white rounded-lg hover:bg-green-700 disabled:opacity-50 flex items-center gap-2"
                                >
                                    {isAddingOwner ? <Loader2 className="w-4 h-4 animate-spin" /> : <Phone className="w-4 h-4" />}<span>{t('register')}</span>
                                </button>
                            </div>
                        </div>
                        {startError && <Alert text={startError} />}
                        {error && <Alert text={error} />}
                        <button
                            type="button"
                            onClick={finish}
                            className="w-full py-2 border border-gray-300 text-gray-700 rounded-lg hover:bg-gray-50"
                        >
                            {ownerNumber ? t('done') : t('skipOutboundOnly')}
                        </button>
                    </div>
                )}

                {step === 'done' && (
                    <div className="flex flex-col items-center gap-4 py-6">
                        <CheckCircle2 className="w-16 h-16 text-green-600" />
                        <p className="text-center text-gray-700">{t('setupComplete')}</p>
                    </div>
                )}

                {step === 'error' && problem && (
                    <div className="space-y-4">
                        <Alert text={error} linked={problem.linked} />
                        {problem.log && (
                            <p className="text-xs text-gray-500 break-words [overflow-wrap:anywhere]">
                                {t('debugLog')} <code className="bg-gray-100 px-1 rounded">{'logs/whatsapp_qr_<date>.log'}</code>
                            </p>
                        )}
                        {problem.loggedOutHint && <p className="text-sm text-gray-600">{t('loggedOutHint')}</p>}
                        <div className="space-y-2">
                            {problem.retry && (
                                <button type="button" onClick={() => startQrFlow(problem.retry === 'reset')} className={MAIN_BTN}>{t('tryAgain')}</button>
                            )}
                            {problem.reset && (
                                <button type="button" onClick={() => startQrFlow(true)} className={problem.retry ? SECOND_BTN : MAIN_BTN}>{problem.retry ? t('removeLoginNewQr') : t('resetNewQr')}</button>
                            )}
                            <button type="button" onClick={close} className={SECOND_BTN}>{tc('close')}</button>
                        </div>
                    </div>
                )}
            </div>
        </div>
    );
}
