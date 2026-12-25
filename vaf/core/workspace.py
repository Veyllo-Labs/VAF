# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
import os
from pathlib import Path
from typing import Optional, List, Dict

class WorkspaceManager:
    """
    One folder and the project it belongs to: `start_dir`, else the folder the process runs in.
    The prompt describes the folder a turn works in with it (vaf/core/work_folder.py).
    """
    
    # Files that indicate a project root
    PROJECT_MARKERS = [
        ".git",
        ".vaf",
        "package.json",
        "pyproject.toml",
        "requirements.txt",
        "pom.xml",
        "go.mod",
        "Cargo.toml",
        "composer.json",
        "Gemfile",
        "mix.exs"
    ]
    
    def __init__(self, start_dir: Optional[str] = None):
        self.cwd = Path(start_dir or os.getcwd()).resolve()
        self.project_root = self.find_project_root(self.cwd)
        
    def find_project_root(self, path: Path) -> Optional[Path]:
        """Find the root of the project by looking for markers."""
        current = path.resolve()
        
        # Traverse up to root
        for _ in range(10): # Max depth 10
            if self._has_marker(current):
                return current
            
            if current.parent == current: # Hit filesystem root
                break
            current = current.parent
            
        return None

    def is_project_root(self, path: str) -> bool:
        """Check if a specific path is a project root."""
        return self._has_marker(Path(path).resolve())

    @classmethod
    def _has_marker(cls, folder: Path) -> bool:
        """Whether a project marker lies in `folder`. VAF's own ``~/.vaf`` is none: it would
        make the home folder the project of every plain folder below it."""
        from vaf.core.data_stores import in_state_roots
        return any((folder / marker).exists()
                   and not (marker == ".vaf" and in_state_roots(folder / marker))
                   for marker in cls.PROJECT_MARKERS)

    def get_context_info(self) -> Dict[str, str]:
        """Get summary of workspace context for LLM injection."""
        return {
            "cwd": str(self.cwd),
            "project_root": str(self.project_root) if self.project_root else "None",
            "is_in_project": bool(self.project_root),
            "rel_path": str(self.cwd.relative_to(self.project_root)) if self.project_root else "."
        }
