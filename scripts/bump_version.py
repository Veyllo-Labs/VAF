#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
Simple script to bump the version number in vaf/version.py
Usage: python scripts/bump_version.py [major|minor|patch|x.y.z|--check]

Every run also says when the model catalog (vaf/core/model_catalog.py) needs a look
before a release. `--check` does only that and leaves the version alone.
"""
import datetime
import sys
import re
from pathlib import Path

# Windows: stdout is the console code page whenever it is redirected, and the
# checkmarks below are not in cp1252. Without this the script dies mid-run
# on a piped or CI invocation.
from vaf.core.console import force_utf8_streams
force_utf8_streams()

CATALOG_MAX_AGE_DAYS = 30


def catalog_warnings(today):
    """What is stale in the model catalog on that day, one sentence each.

    A warning in this script, not a test: a test that turns red by the calendar breaks
    unrelated work, and nobody but the person preparing a release can act on it.
    """
    from vaf.core import model_catalog as mc
    found = []
    age = (today - datetime.date.fromisoformat(mc.CATALOG_AS_OF)).days
    if age > CATALOG_MAX_AGE_DAYS:
        found.append(f"The model prices were last checked on {mc.CATALOG_AS_OF}, {age} days ago.")
    for prov in mc.CATALOG.values():
        for entry in prov.models:
            if not entry.shutdown_on or not (entry.offered or entry.id == prov.default):
                continue
            left = (datetime.date.fromisoformat(entry.shutdown_on) - today).days
            if left <= CATALOG_MAX_AGE_DAYS:
                when = "was" if left < 0 else "is"
                found.append(f"{prov.label} model {entry.id} is offered, but its shutdown "
                             f"{when} on {entry.shutdown_on}.")
    return found


def print_catalog_warnings():
    found = catalog_warnings(datetime.date.today())
    for line in found:
        print(f"Warning: {line}")
    if found:
        print("Check vaf/core/model_catalog.py against the pages it names before the release.")
    return found


def bump_version(part, current_version):
    major, minor, patch = map(int, current_version.split('.'))
    if part == 'major':
        return f"{major + 1}.0.0"
    elif part == 'minor':
        return f"{major}.{minor + 1}.0"
    elif part == 'patch':
        return f"{major}.{minor}.{patch + 1}"
    return current_version

def main():
    found = print_catalog_warnings()
    if sys.argv[1:] == ["--check"]:
        if not found:
            print("The model catalog is up to date.")
        return

    root_dir = Path(__file__).parent.parent
    version_file = root_dir / "vaf" / "version.py"
    
    if not version_file.exists():
        print(f"Error: {version_file} not found")
        sys.exit(1)
        
    content = version_file.read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*"([^"]+)"', content)
    
    if not match:
        print("Error: Could not find version string in vaf/version.py")
        sys.exit(1)
        
    current_version = match.group(1)
    print(f"Current version: {current_version}")
    
    new_version = None
    
    if len(sys.argv) > 1:
        arg = sys.argv[1].lower()
        if arg in ['major', 'minor', 'patch']:
            new_version = bump_version(arg, current_version)
        elif re.match(r'^\d+\.\d+\.\d+$', arg):
            new_version = arg
        else:
            print(f"Invalid argument: {arg}")
            print("Usage: python scripts/bump_version.py [major|minor|patch|x.y.z|--check]")
            sys.exit(1)
    else:
        # Interactive mode
        print("\nSelect bump type:")
        print("1. Patch (x.y.Z+1)")
        print("2. Minor (x.Y+1.0)")
        print("3. Major (X+1.0.0)")
        print("4. Custom")
        
        choice = input("\nChoice [1]: ").strip()
        if not choice or choice == '1':
            new_version = bump_version('patch', current_version)
        elif choice == '2':
            new_version = bump_version('minor', current_version)
        elif choice == '3':
            new_version = bump_version('major', current_version)
        elif choice == '4':
            new_version = input("Enter version: ").strip()
            
    if not new_version:
        print("Cancelled.")
        return

    # Update file
    new_content = re.sub(
        r'__version__\s*=\s*"[^"]+"',
        f'__version__ = "{new_version}"',
        content
    )
    
    version_file.write_text(new_content, encoding="utf-8")
    print(f"\n✅ Updated version to: {new_version}")
    print(f"File updated: {version_file}")

if __name__ == "__main__":
    main()
