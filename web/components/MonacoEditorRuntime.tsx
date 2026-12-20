'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

// The only module that loads Monaco at run time. Import the editor through MonacoEditor.tsx,
// whose dynamic import keeps this module, and Monaco with it, out of every page's first load.
//
// loader.config({ monaco }) hands the installed monaco-editor to @monaco-editor/react, so the
// editor runs the version in web/package-lock.json from this build's own /_next/static and
// works without internet access. Without it the loader fetches its AMD build from a public CDN
// at run time. That CDN address is the loader's built-in default and stays in the bundle as
// unused data: with a configured instance the loader never builds a script element.
import * as monaco from 'monaco-editor';
import { loader } from '@monaco-editor/react';

// getWorker exists because the bundler cannot follow monaco's own reference to the editor
// worker: it emits editorWebWorkerMain.js as a raw file whose relative imports do not resolve,
// so the diff view and the other editor-worker services stay dead without this. Monaco asks
// getWorker first for every label and treats an undefined answer as a failure, so it has to
// return a worker for all five, the language workers included.
globalThis.MonacoEnvironment = {
  getWorker(_moduleId: string, label: string) {
    switch (label) {
      case 'json':
        return new Worker(new URL('monaco-editor/language/json/json.worker.js', import.meta.url), { type: 'module' });
      case 'css':
      case 'scss':
      case 'less':
        return new Worker(new URL('monaco-editor/language/css/css.worker.js', import.meta.url), { type: 'module' });
      case 'html':
      case 'handlebars':
      case 'razor':
        return new Worker(new URL('monaco-editor/language/html/html.worker.js', import.meta.url), { type: 'module' });
      case 'typescript':
      case 'javascript':
        return new Worker(new URL('monaco-editor/language/typescript/ts.worker.js', import.meta.url), { type: 'module' });
      default:
        return new Worker(new URL('monaco-editor/editor/editor.worker.js', import.meta.url), { type: 'module' });
    }
  },
};

loader.config({ monaco });

export { default } from '@monaco-editor/react';
