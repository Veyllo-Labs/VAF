# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What a stand-in for a sender was given to send."""
from vaf.core.outgoing_file import OutgoingFile


def sent_file(value):
    """``(name, bytes)`` of the open file a sender was handed, None for none. A path is an
    error: it would be opened again."""
    if value is None:
        return None
    assert isinstance(value, OutgoingFile), f"a sender was handed {value!r}, not an open file"
    return value.name, value.from_start().read()
