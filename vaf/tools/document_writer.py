# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Simple Document Writer Tool for Main Agent.

For quick, simple documents (short contracts, letters, messages, templates).
For complex/large documents, use document_agent instead.
"""

import os
from pathlib import Path

from vaf.core.path_jail import open_for_write
from vaf.tools.base import BaseTool
from vaf.core.document_formatting import (
    estimate_document_length,
    infer_document_model,
    render_markdown,
    render_text,
    save_document_model_as_docx,
)

class DocumentWriterTool(BaseTool):
    """
    Quick document creation tool for simple documents.
    
    Use for:
    - Short contracts/agreements
    - Letters
    - Messages (WhatsApp, Email templates)
    - Simple forms/templates
    
    For complex or large documents (>5000 chars), use document_agent instead.
    """
    
    name = "document_writer"
    category    = "documents"
    permission_level = "write"
    side_effect_class = "reversible"
    description = """Creates simple structured documents (contracts, letters, messages, templates).
Supports ONLY Text (.txt), Markdown (.md), Word (.docx) - other extensions are rejected.
The content is rendered as a document (headings, paragraphs), NOT written verbatim:
for raw files (html/svg/code) use write_file with the finished content instead.
For large/complex documents, use document_agent instead."""

    parameters = {
        "type": "object",
        "properties": {
            "document_type": {
                "type": "string",
                "description": "Type of document (e.g., 'contract', 'letter', 'message', 'template')"
            },
            "content": {
                "type": "string",
                "description": "Complete document content (structured text, can use {{PLACEHOLDERS}})"
            },
            "filename": {
                "type": "string",
                "description": "Filename with extension (.txt, .md, .docx). Other extensions are rejected - use write_file for raw files."
            },
            "format": {
                "type": "string",
                "enum": ["text", "markdown", "word"],
                "description": "Output format (default: text)"
            }
        },
        "required": ["document_type", "content", "filename"]
    }

    # The ONLY formats this tool can actually produce. Anything else silently
    # rendered as "text" in the past (a .svg happened to survive, a .html spec
    # came out as an rst-like text file - tool-friction audit): now rejected with
    # a redirect to the right tool.
    # The per-user boundary comes from the framework: declare the mode, BaseTool installs it
    # around run(). This tool is the first CONSUMER of that declaration rather than another
    # hand-built copy of it - which is the point of the primitive existing.
    # session_id: the chat whose workspace the document is saved in, assigned by the funnel
    # (the caller's own chat, or None for the legacy folder), never written by the model.
    identity_kwargs = ("user_scope_id", "user_role", "session_id")
    file_access = "write"

    _ALLOWED_SUFFIXES = (".txt", ".md", ".docx")

    def run(self, **kwargs) -> str:
        document_type = kwargs.get('document_type', 'document')
        content = kwargs.get('content', '')
        # Boundary coercion: workflow step JSON bypasses the main agent's schema
        # validation and may carry a non-string filename - coerce before Path().
        filename = str(kwargs.get('filename') or 'document.txt')
        format_type = str(kwargs.get('format') or 'text')

        if not content:
            # "Tool Error:" prefix so the agent's is_err and the workflow engine
            # score this as a FAILED step (the bare [ERROR] string counted as success).
            return "Tool Error: no content provided for document."

        from vaf.core.platform import Platform
        from vaf.core.session import resolve_agent_output_dir

        # Save into the chat's workspace folder when a session exists (visible
        # in the WebUI workspace browser); legacy VAF_Documents otherwise.
        # The chat is the declared session_id: the workspace must key on THIS chat -
        # the process-global fallback races under parallel workers and resolved another
        # chat's folder (Rule 4; live incident).
        _sid = kwargs.get('session_id') or None
        vaf_docs_dir = resolve_agent_output_dir(
            Platform.documents_dir() / "VAF_Documents", session_id=_sid
        )

        # `filename` is a NAME, and the schema says so ("Filename with extension"). It was
        # only cast to str and then joined, and in pathlib an absolute path SWALLOWS the base:
        # `base / "/etc/passwd"` is `/etc/passwd`, and `../` walks out. The suffix allowlist
        # below limits WHAT is written, never WHERE. A live incident already put a path-shaped
        # value in here - a variable extractor turned a video URL into
        # filename="//www.youtube.com" (see tests/test_workflow_tool_overlay.py).
        #
        # Two guards, because they answer different questions. This one keeps the parameter to
        # its meaning; the per-user boundary from `file_access` above is what stops a
        # well-formed name from being written into another tenant's tree.
        if Path(filename).is_absolute() or any(sep in filename for sep in ("/", "\\")):
            return ("Tool Error: filename must be a bare file name, not a path "
                    f"(got {filename!r}). Use write_file for a specific location.")

        file_path = vaf_docs_dir / Path(filename)
        suffix = file_path.suffix.lower()
        if not suffix:
            # No extension: derive it from an explicit format param instead of
            # blanket .txt (format="word" + bare name used to write DOCX bytes
            # into a .txt file).
            _by_format = {"word": ".docx", "markdown": ".md", "text": ".txt"}
            file_path = file_path.with_suffix(_by_format.get(format_type.lower(), ".txt"))
            suffix = file_path.suffix
        if suffix in (".xlsx", ".xlsm"):
            from vaf.core.tool_dispatch import advise_tools
            advise_tools("edit_spreadsheet")
            return (
                f"Tool Error: document_writer does not write Excel workbooks - "
                f"'{file_path.name}' is one. Create or change it with edit_spreadsheet "
                "(values, formulas, formats); it is saved in this chat's workspace."
            )
        if suffix not in self._ALLOWED_SUFFIXES:
            return (
                f"Tool Error: document_writer only writes .txt, .md and .docx documents - "
                f"'{file_path.name}' is not one. For a raw {suffix} file (html/svg/code/...) "
                "call write_file(path=\"...\", content=\"...\") with the FINISHED file content; "
                "for a multi-file code project call coding_agent; for large structured "
                "documents call document_agent."
            )
        # The extension is authoritative for the output format (a passed
        # format="word" with filename "report.txt" used to write DOCX bytes
        # into the .txt file).
        if suffix == '.docx':
            format_type = 'word'
        elif suffix == '.md':
            format_type = 'markdown'
        else:
            format_type = 'text'
        
        try:
            if format_type == 'word':
                result = self._create_word_document(file_path, content, document_type)
            elif format_type == 'markdown':
                result = self._create_markdown_document(file_path, content, document_type)
            else:
                result = self._create_text_document(file_path, content, document_type)
            # Open the saved document in the Web UI Document Editor
            if not result.startswith(("Tool Error:", "[ERROR]")):
                try:
                    from vaf.core.subagent_ipc import get_current_session_id
                    # One resolver: context first, process boundary second. Reading the
                    # environment first let a run that belongs to no web session address
                    # whichever session a chat turn had left behind.
                    session_id = _sid or get_current_session_id()
                    if session_id:
                        from vaf.core.agent_events import announce_document
                        announce_document(
                            session_id,
                            str(file_path.resolve()),
                            title=file_path.name,
                        )
                except Exception:
                    pass
            return result
        except Exception as e:
            return f"Tool Error: failed to create document: {e}"
    
    def _create_text_document(self, file_path: Path, content: str, doc_type: str) -> str:
        """Create plain text document."""
        model = infer_document_model(title="", document_type=doc_type, content=content)
        rendered_text = render_text(model)
        with open_for_write(file_path, 'w', encoding='utf-8') as f:
            f.write(rendered_text)
        
        return f"""### {doc_type.capitalize()} created!

**File:** {file_path.name}
**Path:** {file_path.absolute()}
**Format:** Text
**Size:** {estimate_document_length(model):,} characters

Document saved successfully."""
    
    def _create_markdown_document(self, file_path: Path, content: str, doc_type: str) -> str:
        """Create Markdown document."""
        model = infer_document_model(title="", document_type=doc_type, content=content)
        rendered_markdown = render_markdown(model)
        with open_for_write(file_path, 'w', encoding='utf-8') as f:
            f.write(rendered_markdown)
        
        return f"""### {doc_type.capitalize()} created!

**File:** {file_path.name}
**Path:** {file_path.absolute()}
**Format:** Markdown
**Size:** {estimate_document_length(model):,} characters

Markdown document saved successfully."""
    
    def _create_word_document(self, file_path: Path, content: str, doc_type: str) -> str:
        """Create Word document from the normalized document model."""
        try:
            model = infer_document_model(title="", document_type=doc_type, content=content)
            save_document_model_as_docx(model, file_path)

            return f"""### {doc_type.capitalize()} created!

**File:** {file_path.name}
**Path:** {file_path.absolute()}
**Format:** Microsoft Word (.docx)
**Size:** {estimate_document_length(model):,} characters

Word document saved successfully.
   Open with: Microsoft Word, LibreOffice, Google Docs"""

        except ImportError:
            return f"""Tool Error: python-docx not installed.

To create Word documents, run:
    pip install python-docx

Alternative: Save as text (.txt) or Markdown (.md) instead."""
        except Exception as e:
            return f"Tool Error: failed to create Word document: {e}"
