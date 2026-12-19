'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/**
 * Client-only wrapper that provides next-intl messages based on the
 * locale stored in the Zustand locale store.
 *
 * Wraps children with NextIntlClientProvider so that any component
 * inside can call `useTranslations('namespace')`.
 */

import React, { useEffect } from 'react';
import { NextIntlClientProvider } from 'next-intl';
import { useLocaleStore } from '@/lib/localeStore';

// Static imports – keeps bundle simple (one JSON per locale).
import deMessages from '@/messages/de.json';
import enMessages from '@/messages/en.json';
import trMessages from '@/messages/tr.json';
import zhMessages from '@/messages/zh.json';
import jaMessages from '@/messages/ja.json';
import koMessages from '@/messages/ko.json';
import thMessages from '@/messages/th.json';

const messageMap: Record<string, typeof deMessages> = {
  de: deMessages,
  en: enMessages,
  tr: trMessages,
  zh: zhMessages,
  ja: jaMessages,
  ko: koMessages,
  th: thMessages,
};

// The time zone the dates are formatted in: the browser's own, which is what next-intl falls
// back to anyway. Named explicitly so the static export's prerender (which runs in Node with the
// build machine's zone) does not warn ENVIRONMENT_FALLBACK for every page.
const TIME_ZONE = Intl.DateTimeFormat().resolvedOptions().timeZone;

export default function IntlProviderWrapper({
  children,
}: {
  children: React.ReactNode;
}) {
  const locale = useLocaleStore((s) => s.locale);
  const init = useLocaleStore((s) => s.init);

  // Initialise once on mount (reads localStorage / browser lang).
  useEffect(() => {
    init();
  }, [init]);

  // Keep <html lang="…"> in sync.
  useEffect(() => {
    if (typeof document !== 'undefined') {
      document.documentElement.lang = locale;
    }
  }, [locale]);

  const messages = messageMap[locale] ?? messageMap.de;

  return (
    <NextIntlClientProvider locale={locale} messages={messages} timeZone={TIME_ZONE}>
      {children}
    </NextIntlClientProvider>
  );
}
