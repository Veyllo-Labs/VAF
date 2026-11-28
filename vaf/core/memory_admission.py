# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""How many more memory-hungry things may start now: the one rule behind every pool that
sizes itself by free memory.

Two pools read it: the per-user browser pool (vaf/core/browser_pool.py: a container of up
to 2 GB each, at least two) and the workbook reader pool (vaf/core/workbook_pool.py: a
worker process of up to its memory cap each, at least one). Both size themselves the same
way, so the rule, the reader of its settings and the parser of a count live here once.

- `setting(env_var, config_key)`: the environment override first, then the config key,
  None when neither answers. An explicit 0 is a real value, never folded into a default.
- `parse_count(raw, auto_ceiling)`: "auto" (any case), unset or unreadable is
  ``("auto", auto_ceiling)``; an integer N > 0 is ``("fixed", N)``; 0 or less is
  ``("off", 0)``.
- `admission_room(mode, ceiling, running, free_mb, floor_mb, *, reserve_mb, baseline)`:
  how many more may start. fixed: up to the ceiling while free memory is above the floor
  (or cannot be read). auto: the larger of the baseline under the same condition and the
  reservation, ``(free - floor) // reserve - running``, clamped to the ceiling.
- `host_mem_available_mb()`: free memory of this host in MB. On Linux the reading the
  container code takes (``MemAvailable``); elsewhere psutil's, because a worker process is
  a host process, not a container in Docker's VM.

Stdlib at import time; psutil is imported only off Linux, when memory is read.
"""
from __future__ import annotations

import os
import sys
from typing import Callable, Optional

__all__ = ["admission_room", "config_get", "host_mem_available_mb", "parse_count", "setting"]


def config_get(key: str):
    """One config value, or None where there is no readable config (an embedder without a
    config file, a test with no home)."""
    try:
        from vaf.core.config import Config
        return Config.get(key)
    except Exception:
        return None


def setting(env_var: str, config_key: str, *,
            config_get: Optional[Callable[[str], object]] = None):
    """One knob: the environment override first, then the config key (through
    ``config_get``, `config_get` by default). None when neither answers. An explicit 0 is a
    REAL value ("pool off", "no memory floor"), so this never folds a value away with
    ``or <default>``."""
    raw = os.environ.get(env_var)
    if raw is not None and str(raw).strip() != "":
        return raw
    reader = config_get if config_get is not None else globals()["config_get"]
    return reader(config_key)


def parse_count(raw, auto_ceiling: int) -> tuple:
    """(mode, ceiling) from a count setting: "auto" (any case, any surrounding white space),
    unset or unreadable is auto up to ``auto_ceiling``; an integer (or an integer string)
    N > 0 is fixed at N; 0 or a negative number is off. A bool is read as the integer it is."""
    if raw is None:
        return "auto", auto_ceiling
    try:
        if isinstance(raw, (int, float)):
            n = int(raw)
        else:
            text = str(raw).strip()
            if text.lower() == "auto":
                return "auto", auto_ceiling
            n = int(text)
    except Exception:
        return "auto", auto_ceiling
    if n <= 0:
        return "off", 0
    return "fixed", n


def admission_room(mode: str, ceiling: int, running: int, free_mb: Optional[int],
                   floor_mb: int, *, reserve_mb: int, baseline: int) -> int:
    """Pure: how many more may start now; ``running`` includes the ones still starting.

    fixed: up to the ceiling, while free memory is above the floor (or cannot be read).
    auto: whichever admits more of two rules, clamped to the ceiling: the baseline under the
    same floor-only condition, or the reservation (``free - floor`` holds ``reserve_mb`` for
    every running one and for each new one). Without a memory reading the reservation admits
    nothing, so auto is exactly the baseline there."""
    running = max(0, int(running))
    if mode not in ("fixed", "auto") or ceiling <= 0:
        return 0
    above_floor = free_mb is None or free_mb >= floor_mb
    if mode == "fixed":
        return max(0, ceiling - running) if above_floor else 0
    least = max(0, min(baseline, ceiling) - running) if above_floor else 0
    reserved = 0
    if free_mb is not None and reserve_mb > 0:
        reserved = max(0, (free_mb - floor_mb) // reserve_mb - running)
    return max(0, min(max(least, reserved), ceiling - running))


def host_mem_available_mb() -> Optional[int]:
    """Free-ish memory of this host in MB, or None when it cannot be read."""
    if sys.platform.startswith("linux"):
        from vaf.core import containers
        return containers.mem_available_mb()
    try:
        import psutil
        return int(psutil.virtual_memory().available) // (1024 * 1024)
    except Exception:
        return None
