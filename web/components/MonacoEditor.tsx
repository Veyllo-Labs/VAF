'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

// The code editor every view renders. Monaco is several megabytes and touches the DOM, so it
// loads in the browser only and only when an editor first mounts: the dynamic boundary sits in
// front of MonacoEditorRuntime, the one module that imports monaco-editor.
import dynamic from 'next/dynamic';
import { useTranslations } from 'next-intl';

// Shown while the editor's chunks download, which on a slow link takes seconds on the first
// open. It fills the editor's box, so nothing moves when the editor replaces it, and it draws
// no surface of its own: every editor sits on the dark editor background in both themes.
function EditorLoading() {
  const tc = useTranslations('common');
  return (
    <div role="status" className="flex h-full w-full items-center justify-center text-sm text-[#9ca3af]">
      {tc('loading')}
    </div>
  );
}

// Shown in place of the editor when its chunks could not be downloaded (the link to VAF dropped
// during the first open). Without it the failed import reaches no error boundary and Next
// replaces the whole page with its own error screen. Next's dynamic import (React.lazy) keeps
// that answer for the life of the page, so the way back is a reload.
function EditorUnavailable() {
  const tc = useTranslations('common');
  return (
    <div role="alert" className="flex h-full w-full items-center justify-center px-6 text-center text-sm text-[#9ca3af]">
      {tc('editorLoadFailed')}
    </div>
  );
}

const MonacoEditor = dynamic(
  () => import('./MonacoEditorRuntime').catch((error: unknown) => {
    console.error('The code editor could not be loaded', error);
    return { default: EditorUnavailable };
  }),
  { ssr: false, loading: EditorLoading },
);

export default MonacoEditor;
