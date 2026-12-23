# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
#
# Sourced by the launchers and the installers before they start Python: keeps only the absolute
# parts of PYTHONPATH, in order, and unsets it when none is left. VAF does the same for itself
# and its children (vaf/core/python_start.py), but Python reads the variable before a program's
# first line, so the shell has to come first. The one shell copy of the rule;
# tests/test_start_folder_imports.py holds the two readers to the same answer.
vaf_clean_pythonpath() {
    [ -n "${PYTHONPATH+set}" ] || return 0
    local part parts=() kept=()
    # NUL-terminated: a line break in the value does not end it.
    IFS=: read -r -d '' -a parts < <(printf '%s\0' "$PYTHONPATH") || true
    for part in ${parts[@]+"${parts[@]}"}; do
        case "$part" in /*) kept+=("$part") ;; esac
    done
    if [ ${#kept[@]} -eq 0 ]; then
        unset PYTHONPATH
    else
        local IFS=:
        export PYTHONPATH="${kept[*]}"
    fi
}
vaf_clean_pythonpath
