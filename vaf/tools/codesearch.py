# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
VAF Code Search Tool - Semantic code search
Search through codebase with intelligent pattern matching
"""
import io
import re
from pathlib import Path
from typing import Dict, List, Tuple

from vaf.core.path_jail import JudgedEntry, PathEscape
from vaf.core.work_folder import declared_work_folder
from vaf.tools.base import BaseTool

# Default file extensions
ALL_CODE_EXTENSIONS = {
    '.py', '.pyi', '.js', '.jsx', '.mjs', '.ts', '.tsx',
    '.rs', '.go', '.java', '.c', '.h', '.cpp', '.hpp',
    '.rb', '.php', '.swift', '.kt', '.scala',
    '.sh', '.bash', '.yaml', '.yml', '.json', '.md', '.html', '.css'
}

# Directories to skip
SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", 
    ".venv", "venv", "target", "build", "dist", "out",
    ".vaf", ".cache", ".tox", "vendor",
}

# Symbol patterns by extension
SYMBOL_PATTERNS = {
    # Indented too: a method and a nested class are definitions as much as a top-level def.
    ".py": [r"^\s*(?:async\s+)?def\s+(\w+)", r"^\s*class\s+(\w+)"],
    ".js": [r"function\s+(\w+)", r"class\s+(\w+)", r"const\s+(\w+)\s*="],
    ".ts": [r"function\s+(\w+)", r"class\s+(\w+)", r"interface\s+(\w+)",
            r"type\s+(\w+)\s*=", r"const\s+(\w+)\s*="],
    ".rs": [r"fn\s+(\w+)", r"struct\s+(\w+)", r"enum\s+(\w+)"],
    ".go": [r"func\s+(\w+)", r"type\s+(\w+)\s+struct"],
}
# React and module variants define symbols the same way; without these rows they fell back to
# def/class/function only, and an arrow component or hook (`export const useThing = () =>`)
# was never found as a symbol.
for _alias, _base in ((".tsx", ".ts"), (".mts", ".ts"), (".jsx", ".js"), (".mjs", ".js")):
    SYMBOL_PATTERNS[_alias] = SYMBOL_PATTERNS[_base]


class CodeSearchTool(BaseTool):
    """Search through the codebase for code patterns."""
    
    name = "codesearch"
    category    = "code"
    permission_level = "read"
    identity_kwargs = ("user_scope_id", "user_role")
    file_access = "read"
    side_effect_class = "none"
    coder_only = True  # Only available to Coder Sub-Agent
    description = """Search through the codebase for code patterns, function definitions, and text.

Use this tool to:
- Find function/class definitions
- Search for specific code patterns
- Locate usages of variables/imports
- Find files containing specific content

Search types:
- 'text': Simple text search (default)
- 'regex': Regular expression search
- 'symbol': Find function/class/variable definitions (query = the NAME only, e.g. "process_data")

Examples:
- codesearch(query="process_data", search_type="symbol")
- codesearch(query="TODO|FIXME", search_type="regex")
- codesearch(query="import requests", search_type="text")
- codesearch(query="authenticate", path="src/")"""
    
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Search query (text, regex pattern, or symbol name)"
            },
            "search_type": {
                "type": "string",
                "description": "Type of search: text, regex, or symbol (default: text)"
            },
            "path": {
                "type": "string",
                "description": "Directory or file to search in (default: current directory)"
            },
            "max_results": {
                "type": "integer",
                "description": "Maximum number of results (default: 30)"
            }
        },
        "required": ["query"]
    }

    def __init__(self, base_dir: str = None):
        # Bound at registration (like run_tests / bash): search DEFAULTS TO and is JAILED WITHIN the
        # project workspace, never the backend process cwd (which is VAF's own repo).
        self.base_dir = base_dir

    def run(self, **kwargs) -> str:
        query = kwargs.get("query", "")
        search_type = kwargs.get("search_type", "text")
        max_results = kwargs.get("max_results", 30)
        context_lines = kwargs.get("context_lines", 2)

        if not query:
            return "Error: No search query provided"

        # TWO containments, and only one of them was ever here. The base_dir clamping below is
        # the coder's: a relative path is taken under base_dir and anything escaping it is
        # clamped back. It says "codesearch can never scan outside the project" and that was
        # measured to be true ONLY for the coder's instance - the main agent registers
        # CodeSearchTool() with no base_dir at all, so `root` is None, nothing clamps, and an
        # absolute path was read and its contents returned. The per-user boundary now comes from
        # the `file_access` declaration above, which holds on every lane and does not depend on
        # who constructed the tool.
        root = Path(self.base_dir).resolve() if getattr(self, "base_dir", None) else None
        raw_path = kwargs.get("path") or self.base_dir or "."
        # Refused before the resolve below, which on Windows would already contact a share.
        from vaf.core.path_jail import is_remote_path
        if is_remote_path(str(raw_path)):
            from vaf.tools.filesystem import REMOTE_PATH_REFUSAL
            return f"[ERROR] {REMOTE_PATH_REFUSAL}"
        # A relative path belongs to the project, without one to the folder this turn works in.
        search_path = Path(root or declared_work_folder(), raw_path).resolve()
        if root is not None:
            try:
                search_path.relative_to(root)
            except ValueError:
                search_path = root
        # Ask the shared rule on the RESOLVED path, before existence is probed: answering
        # "not found" for a blocked path still tells the caller what lives there.
        from vaf.tools.filesystem import is_safe_path
        _safe, _resolved = is_safe_path(str(search_path), read_only=True)
        if not _safe:
            return f"[ERROR] {_resolved}"
        search_path = Path(_resolved)
        if not search_path.exists():
            return f"Error: Path not found: {search_path}"
        
        # Get files
        files, left_out = self._get_files(search_path)
        from vaf.tools.filesystem import left_out_note
        note = left_out_note(left_out, "searched")
        if not files:
            return "No matching files found in the directory" + (f"\n{note}" if note else "")
        
        # Execute search
        if search_type == "regex":
            results = self._search_regex(query, files, context_lines, max_results)
        elif search_type == "symbol":
            results = self._search_symbol(query, files, context_lines, max_results)
        else:
            results = self._search_text(query, files, context_lines, max_results)
        
        # Format output
        if not results:
            return f"No results found for: {query}" + (f"\n{note}" if note else "")
        
        output = [f"Search: '{query}' ({search_type})"]
        output.append(f"Files searched: {len(files)}")
        output.append(f"Results: {len(results)}")
        if note:
            output.append(note)
        output.append("=" * 50)
        
        for i, match in enumerate(results, 1):
            filepath = match.get("file", "?")
            line_num = match.get("line", "?")
            matched = match.get("match", "")
            
            output.append(f"\n[{i}] {filepath}:{line_num}")
            output.append(f"    {matched}")
        
        return "\n".join(output)
    
    def _get_files(self, path: Path) -> Tuple[List[JudgedEntry], int]:
        """The code files `path` names or holds, each judged like a direct read of it, and how
        many entries that left out."""
        from vaf.tools.filesystem import walk_allowed
        below, inside = {}, {}
        try:
            walk = walk_allowed(
                str(path),
                # Above the start nothing is skipped: whoever names a folder wants it searched.
                skip=lambda name: name in SKIP_DIRS or name.startswith("."),
                wanted=lambda name: Path(name).suffix in ALL_CODE_EXTENSIONS)
            for here, dirs, found in walk:
                below[here] = [d.path for d in dirs]
                inside[here] = [entry for entry in found if entry.is_file]
        except PathEscape:              # refused since run() asked
            return [], 0
        # A search stops at max_results, so the order decides what it shows. This is the one of
        # Path.rglob: a folder's subfolders one after the other, then into the last of them.
        todo = list(below)[:1]
        files = [entry for here in todo for entry in inside[here]]
        while todo:
            for folder in below.get(todo.pop(), ()):
                files.extend(inside.get(folder, ()))
                todo.append(folder)
        return files, walk.left_out

    @staticmethod
    def _lines(entry: JudgedEntry) -> List[str]:
        with io.TextIOWrapper(entry.open(), encoding='utf-8', errors='ignore') as f:
            return f.readlines()
    
    def _search_text(self, query: str, files: List[JudgedEntry], context_lines: int, max_results: int) -> List[Dict]:
        """Simple text search."""
        results = []
        query_lower = query.lower()
        
        for entry in files:
            if len(results) >= max_results:
                break
            
            try:
                lines = self._lines(entry)
                
                for i, line in enumerate(lines):
                    if query_lower in line.lower():
                        results.append({
                            "file": entry.path,
                            "line": i + 1,
                            "match": line.strip(),
                        })
                        
                        if len(results) >= max_results:
                            break
            except Exception:
                continue
        
        return results
    
    def _search_regex(self, pattern: str, files: List[JudgedEntry], context_lines: int, max_results: int) -> List[Dict]:
        """Regex search."""
        results = []
        
        try:
            regex = re.compile(pattern, re.IGNORECASE)
        except re.error as e:
            return [{"file": "error", "line": 0, "match": f"Invalid regex: {e}"}]
        
        for entry in files:
            if len(results) >= max_results:
                break
            
            try:
                lines = self._lines(entry)
                
                for i, line in enumerate(lines):
                    if regex.search(line):
                        results.append({
                            "file": entry.path,
                            "line": i + 1,
                            "match": line.strip(),
                        })
                        
                        if len(results) >= max_results:
                            break
            except Exception:
                continue
        
        return results
    
    def _search_symbol(self, query: str, files: List[JudgedEntry], context_lines: int, max_results: int) -> List[Dict]:
        """Search for symbol definitions."""
        results = []
        query_lower = query.lower()
        
        for entry in files:
            if len(results) >= max_results:
                break
            
            suffix = Path(entry.name).suffix
            patterns = SYMBOL_PATTERNS.get(suffix, [
                rf"def\s+{re.escape(query)}",
                rf"class\s+{re.escape(query)}",
                rf"function\s+{re.escape(query)}",
            ])
            
            try:
                lines = self._lines(entry)
                
                for i, line in enumerate(lines):
                    for pattern in patterns:
                        match = re.search(pattern, line)
                        if match:
                            symbol = match.group(1) if match.groups() else match.group(0)
                            if query_lower in symbol.lower():
                                results.append({
                                    "file": entry.path,
                                    "line": i + 1,
                                    "symbol": symbol,
                                    "match": line.strip(),
                                })
                                
                                if len(results) >= max_results:
                                    break
                    
                    if len(results) >= max_results:
                        break
            except Exception:
                continue
        
        return results
