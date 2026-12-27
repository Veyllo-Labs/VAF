'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

import { useEffect, useState } from 'react';

// Data URIs are text. A 1024px screenshot arrives as ~800 KB of base64 sitting
// in the DOM, and the engine re-reads it on every layout pass instead of
// holding a decoded resource. Measured in the tray window (WKWebView): such an
// image reports complete=false and the view jumped onto that very message on
// every keystroke - 1689 to 969, straight onto the image, with no layout change
// and no scroll call of our own. Chrome hides the cost because a data URI is
// complete immediately there; cheap it is not.
//
// A blob URL is a real resource: fetched once, kept decoded, referenced by a
// short string. The data URI itself is untouched because it is what gets SENT
// to the model; only the on-screen source changes. One path for every engine,
// deliberately: a WebKit-only branch would be code that no other platform ever
// executes, which is exactly how the hardcoded mmproj name and the grep -P in
// vaf.sh survived for so long.
//
// Its own file and not a component inside the page: that one was a new component on every render
// of the page, so each picture was taken down, set up and turned into a blob again.
export function ChatImage({ src, alt }: { src: string; alt: string }) {
    const [shown, setShown] = useState(src);
    useEffect(() => {
        // First: the picture before this one is gone, so its blob address must not stay when the
        // conversion below fails.
        setShown(src);
        if (!src.startsWith('data:')) return;
        let url = '';
        let cancelled = false;
        (async () => {
            try {
                const blob = await (await fetch(src)).blob();
                if (cancelled) return;
                url = URL.createObjectURL(blob);
                setShown(url);
            } catch { /* keep the data URI: showing the image matters more */ }
        })();
        return () => { cancelled = true; if (url) URL.revokeObjectURL(url); };
    }, [src]);
    return (
        // eslint-disable-next-line @next/next/no-img-element
        <img
            src={shown}
            alt={alt}
            width={180}
            height={96}
            decoding="sync"
            className="h-24 max-w-[180px] object-cover rounded-xl border border-gray-200 shadow-sm"
            title={alt}
        />
    );
}
