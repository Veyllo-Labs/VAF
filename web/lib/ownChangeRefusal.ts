// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

import { useLocale, useTranslations } from 'next-intl';
import { retryAfterSeconds, retryWhen } from '@/lib/retryAfter';
import { MIN_PASSWORD_LEN } from '@/lib/passwordPolicy';

/**
 * What a refused change of the own sign-in shows (Settings, Account: the password, the backup
 * codes, the move to a new authenticator app): a known refusal (vaf/auth/user_admin.py) in the
 * reader's language, anything else as sent. A hold (429) names its wait: the second factor's, or
 * the address window's. `own` are the sentences that differ from section to section.
 */
export function useOwnChangeRefusal(fallback: string, own: Record<string, string> = {}) {
    const t = useTranslations('account');
    const tCommon = useTranslations('common');
    const tAuth = useTranslations('auth');
    const locale = useLocale();
    return (res: Response, data: { code?: string; detail?: string }): string => {
        const when = retryWhen(retryAfterSeconds(res), locale);
        const known: Record<string, string> = {
            wrong_password: t('errWrongPassword'), wrong_code: t('errWrongCode'),
            same_password: t('errSamePassword'), record_changed: t('errRecordChanged'),
            twofa_unreadable: t('errTwofaUnreadable'),
            keys_unavailable: tCommon('keysUnavailable'),
            throttled: t('errThrottled', { when }),
            code_spent: t('errCodeSpent'),
            backup_code_spent: tAuth('backupCodeSpent'),
            password_too_short: t('tooShort', { n: MIN_PASSWORD_LEN }),
            password_common: t('errCommonPassword'),
            ...own,
        };
        const held = res.status === 429 && !data.code ? tCommon('tooManyAttempts', { when }) : '';
        return known[String(data.code || '')] || held || String(data.detail || fallback);
    };
}
