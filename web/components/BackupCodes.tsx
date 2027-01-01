// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
'use client';

import { useEffect, useRef, useState } from 'react';
import { useTranslations } from 'next-intl';
import { Check, Copy, Download } from 'lucide-react';
import { copyText } from '@/lib/clipboard';
import { downloadText } from '@/lib/download';

/**
 * New backup codes, the one time they are shown: the server keeps only keyed hashes of them
 * (vaf/auth/sign_in_state.py). Used by the sign-in page, the first setup and Settings. Nothing
 * here stores them: they are gone when the person goes on. The saved file says what they are and for
 * which account, `username`; in Settings (`inSettings`) the heading is the size of its card's.
 */
export default function BackupCodes({ codes, username, inSettings = false, onDone }: {
    codes: string[]; username?: string; inSettings?: boolean; onDone: () => void;
}) {
    const t = useTranslations('backupCodes');
    const tAccount = useTranslations('account');
    const [copied, setCopied] = useState(false);
    const [copyFailed, setCopyFailed] = useState(false);
    // The codes take the place of a form: the keyboard and a screen reader go to their heading.
    const heading = useRef<HTMLHeadingElement>(null);
    useEffect(() => { heading.current?.focus(); }, []);

    const copy = async () => {
        const done = await copyText(codes.join('\n'));
        setCopyFailed(!done);
        if (!done) return;
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
    };

    const name = (username || '').trim();
    const save = () => downloadText(
        [name ? t('fileFor', { username: name }) : t('title'), t('fileOnce'), '', ...codes, ''].join('\r\n'),
        `vaf-backup-codes${name ? `-${name}` : ''}.txt`, 'text/plain');

    const second = 'flex-1 min-h-[44px] flex items-center justify-center gap-2 px-4 py-2 text-sm font-medium rounded-lg border border-gray-300 bg-white text-gray-800 hover:bg-gray-50 transition-colors';
    return (
        <div>
            <h2 ref={heading} tabIndex={-1}
                className={`${inSettings ? 'text-sm' : 'text-lg'} font-semibold text-gray-900 mb-1 focus:outline-none`}>{t('title')}</h2>
            <p className="text-sm text-gray-600 mb-4">{t('intro')}</p>
            <ol className="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-2 p-4 mb-4 rounded-xl bg-gray-50 border border-gray-200 select-all">
                {codes.map(code => (
                    <li key={code} className="font-mono text-sm text-gray-900 text-center whitespace-nowrap">{code}</li>
                ))}
            </ol>
            <div className="flex gap-3 mb-3 max-sm:flex-col">
                <button type="button" onClick={() => { void copy(); }} className={second}>
                    {copied ? <Check size={16} aria-hidden="true" /> : <Copy size={16} aria-hidden="true" />}
                    <span aria-live="polite">{copied ? tAccount('copied') : tAccount('copy')}</span>
                </button>
                <button type="button" className={second} onClick={() => { void save(); }}>
                    <Download size={16} aria-hidden="true" />
                    {t('saveFile')}
                </button>
            </div>
            {copyFailed && <p role="alert" className="text-xs text-red-600 mb-3">{t('copyFailed')}</p>}
            <button type="button" onClick={onDone}
                className="w-full min-h-[44px] bg-gray-900 hover:bg-black text-white font-medium py-2.5 rounded-lg transition-colors dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5]">
                {t('saved')}
            </button>
        </div>
    );
}
