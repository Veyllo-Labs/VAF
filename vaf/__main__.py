# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`python <checkout>/vaf <command>`: how VAF is started (vaf/core/python_start.py says why).

Python put this package's folder first on sys.path for the start. The folder that holds the
package takes its place, so that `vaf` comes from here and from nowhere else; nothing outside
VAF is imported before leave_start_folder() has put the path right."""
import sys

if __name__ == "__main__":
    if not __package__:
        import os
        sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    from vaf.core.python_start import leave_start_folder
    leave_start_folder()
    from vaf.main import main
    main()
