'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

// The code editor every view renders. Monaco is several megabytes and touches the DOM, so it
// loads in the browser only and only when an editor first mounts: the dynamic boundary sits in
// front of MonacoEditorRuntime, the one module that imports monaco-editor.
import dynamic from 'next/dynamic';

const MonacoEditor = dynamic(() => import('./MonacoEditorRuntime'), { ssr: false });

export default MonacoEditor;
