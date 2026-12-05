# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Unit tests for vaf.core.user_time — the user-timezone single-source-of-truth helpers.

Network-free and user-store-free: identities are passed in as dicts, so no ~/.vaf access.
"""
import json
import random
from datetime import datetime, date
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from vaf.core import user_time as ut


def test_resolve_timezone_set_invalid_unset():
    assert ut.resolve_user_timezone(identity={"timezone": "Europe/Berlin"}) is not None
    assert ut.resolve_user_timezone(identity={"timezone": ""}) is None       # Server default
    assert ut.resolve_user_timezone(identity={}) is None                     # missing
    assert ut.resolve_user_timezone(identity={"timezone": "Not/AZone"}) is None  # invalid -> None
    padded = ut.resolve_user_timezone(identity={"timezone": "  Europe/Berlin  "})
    assert padded is not None and padded.key == "Europe/Berlin"
    assert ut.resolve_user_timezone_name(identity={"timezone": "  Europe/Berlin  "}) == "Europe/Berlin"


def test_user_now_aware_vs_naive():
    aware = ut.user_now(identity={"timezone": "Asia/Tokyo"})
    assert aware.tzinfo is not None, "tz set -> aware datetime in the user's zone"
    naive = ut.user_now(identity={})
    assert naive.tzinfo is None, "Server default -> naive server-local (byte-identical to datetime.now())"


def test_user_today_is_a_date():
    assert isinstance(ut.user_today(identity={"timezone": "America/New_York"}), date)


def test_date_time_format_defaults_and_overrides():
    assert ut.user_date_time_format({}, "de") == "%d.%m.%Y %H:%M:%S"
    assert ut.user_date_time_format({}, "en") == "%Y-%m-%d %H:%M:%S"
    assert ut.user_date_time_format({"date_format": "mm/dd/yyyy"}, "de").startswith("%m/%d/%Y")
    assert ut.user_date_time_format({"time_format": "12h"}, "en").endswith("%I:%M:%S {ampm}")


def test_format_user_datetime_fixed():
    dt = datetime(2026, 6, 29, 14, 5, 9)
    assert ut.format_user_datetime(dt, identity={}, language="de") == "29.06.2026 14:05:09"
    assert ut.format_user_datetime(dt, identity={}, language="en") == "2026-06-29 14:05:09"
    assert ut.format_user_datetime(dt, identity={"time_format": "12h"}, language="en") == "2026-06-29 02:05:09 PM"


def test_weekday_name_localized():
    dt = datetime(2026, 6, 29)  # a Monday
    assert ut.user_weekday_name(dt, "de") == "Montag"
    assert ut.user_weekday_name(dt, "en") == "Monday"


def test_parse_user_datetime_reads_every_notation_in_the_users_zone():
    from datetime import timezone, timedelta
    berlin = {"timezone": "Europe/Berlin"}
    dt, all_day = ut.parse_user_datetime("2026-03-01T14:00", identity=berlin)
    assert not all_day and dt.tzinfo is not None and dt.utcoffset() == timedelta(hours=1) and (dt.hour, dt.minute) == (14, 0)
    dt2, _ = ut.parse_user_datetime("2026-03-01 14:00:30", identity=berlin)
    assert dt2.second == 30 and dt2.tzinfo is not None
    dt3, _ = ut.parse_user_datetime("2026-03-01T13:00:00Z", identity=berlin)               # an offset is taken as given
    assert dt3.utcoffset() == timedelta(0) and dt3 == datetime(2026, 3, 1, 13, 0, tzinfo=timezone.utc)
    dt4, all_day4 = ut.parse_user_datetime("2026-03-05", identity=berlin)
    assert all_day4 and (dt4.hour, dt4.minute) == (0, 0) and dt4.tzinfo is not None
    now = datetime(2026, 3, 1, 8, 0, tzinfo=ut.ZoneInfo("Europe/Berlin"))
    dt5, all_day5 = ut.parse_user_datetime("09:30", identity=berlin, now=now)                # the reminder grammar: today
    assert not all_day5 and (dt5.year, dt5.month, dt5.day, dt5.hour, dt5.minute) == (2026, 3, 1, 9, 30)
    # Server default: naive results, the module's contract.
    dt6, _ = ut.parse_user_datetime("2026-03-01T14:00", identity={})
    assert dt6.tzinfo is None and dt6.hour == 14
    assert ut.parse_user_datetime("", identity=berlin) is None
    assert ut.parse_user_datetime("next tuesday", identity=berlin) is None


@pytest.mark.parametrize("value", [5, 3.5, True, ["Europe/Berlin"], {"a": 1}, None])
def test_non_text_settings_read_as_unset(value):
    """A stored setting that is not text (a hand-edited file, the legacy migration, a caller's
    dict) reads as unset instead of raising AttributeError on .strip(). MUTATION: put back
    `(ui.get("timezone") or "").strip()` in either resolver, or `(ui.get("date_format") or
    "").strip()` in user_date_time_format - red with AttributeError."""
    identity = {"timezone": value, "date_format": value, "time_format": value}
    assert ut.resolve_user_timezone(identity=identity) is None
    assert ut.resolve_user_timezone_name(identity=identity) is None
    assert ut.user_now(identity=identity).tzinfo is None
    assert isinstance(ut.user_today(identity=identity), date)
    assert ut.user_date_time_format(identity) == "%Y-%m-%d %H:%M:%S"
    assert ut.user_date_time_format(identity, language="de").startswith("%d.%m.%Y")
    dt = datetime(2026, 1, 2, 3, 4, 5)
    assert ut.format_user_datetime(dt, identity=identity) == "2026-01-02 03:04:05"
    assert ut.format_user_date(dt, identity=identity, language="de") == "02.01.2026"


@pytest.mark.parametrize("identity", [["x"], "Europe/Berlin", 5])
def test_an_identity_that_is_not_a_dict_reads_as_empty(identity):
    """MUTATION: return a caller's identity from _load_identity without the dict check - red
    (a list or str has no .get)."""
    assert ut.resolve_user_timezone(identity=identity) is None
    assert ut.resolve_user_timezone_name(identity=identity) is None
    assert ut.user_now(identity=identity).tzinfo is None
    assert ut.user_date_time_format(identity) == "%Y-%m-%d %H:%M:%S"
    assert isinstance(ut.format_user_datetime(datetime(2026, 1, 2), identity=identity), str)


@pytest.mark.parametrize("loaded", [{"timezone": 5}, ["Europe/Berlin"]])
def test_username_lane_with_unsanitised_identity_reads_as_unset(monkeypatch, loaded):
    """The legacy account migration hands back the old file's dict unnormalised, and the
    automation scheduler resolves every task's zone by username: a non-text timezone there
    took down list(), scheduler start and refresh. MUTATION: revert the timezone guard in
    resolve_user_timezone - red with AttributeError; drop the dict check on the loaded
    identity - red for the list."""
    import vaf.auth.user_workspace as uw
    monkeypatch.setattr(uw, "get_user_workspace",
                        lambda name: SimpleNamespace(get_user_identity=lambda: loaded))
    assert ut.resolve_user_timezone("alice") is None
    assert ut.resolve_user_timezone_name("alice") is None
    assert ut.user_now("alice").tzinfo is None
    assert ut.format_user_datetime(datetime(2026, 1, 2, 3, 4, 5), username="alice") == "2026-01-02 03:04:05"


_ZONES = ["Europe/Berlin", "Asia/Tokyo", "America/New_York", "UTC", "  Europe/Berlin  ",
          "", "   ", "Not/AZone", "../etc/passwd", "Europe/Berlin\x00", "dd.mm.yyyy", "12h", "24h"]


def _draw(rng, depth=0):
    kind = rng.randrange(9 if depth < 3 else 6)
    if kind == 0:
        return None
    if kind == 1:
        return rng.choice([True, False])
    if kind == 2:
        return rng.randint(-10**6, 10**6)
    if kind == 3:
        return rng.choice([rng.uniform(-1e6, 1e6), float("inf"), float("nan")])
    if kind in (4, 5):
        return rng.choice(_ZONES)
    if kind in (6, 7):
        return [_draw(rng, depth + 1) for _ in range(rng.randrange(3))]
    return {rng.choice(["timezone", "a", ""]): _draw(rng, depth + 1) for _ in range(rng.randrange(3))}


def _check_identity(identity):
    tz = ut.resolve_user_timezone(identity=identity)
    assert tz is None or isinstance(tz, ZoneInfo)
    name = ut.resolve_user_timezone_name(identity=identity)
    assert name is None or isinstance(ZoneInfo(name), ZoneInfo)
    fmt = ut.user_date_time_format(identity, language="de")
    assert isinstance(fmt, str) and "%" in fmt
    assert isinstance(ut.format_user_datetime(datetime(2026, 1, 2, 3, 4, 5), identity=identity), str)


def fuzz_identities(seed, draws):
    """Random JSON-shaped identities (and non-dict identities) for the time helpers."""
    rng = random.Random(seed)
    for _ in range(draws):
        if rng.random() < 0.1:
            yield _draw(rng)
        else:
            yield {key: _draw(rng) for key in ("timezone", "date_format", "time_format")
                   if rng.random() < 0.8}


def test_fuzz_identity_settings_never_raise():
    """Oracle: no helper raises, a zone is None or a ZoneInfo, a zone name is None or one
    ZoneInfo accepts, a format is a strftime pattern. Seeded, 300 draws."""
    for identity in fuzz_identities(472, 300):
        json.dumps(identity)  # every draw is a value a JSON file can hold
        _check_identity(identity)
