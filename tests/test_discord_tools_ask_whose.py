# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The Discord account is the machine owner's, so the Discord tools work for the owner and for
nobody else: the owner's scope, or no scope together with one of the owner's names, which is what
the Discord bridge's own turns carry. The question is `config.messenger_lane_identity`, the one
every messenger asks.

MUTATIONS: ask read_discord_chat for the scope only - its rows without a scope are red; take the
question out of `get_discord_user_id` - the rows of send_discord, `send_to_user` and the channel
list are red; refuse every caller without a scope - the Discord bridge's lane is red.
"""
import pytest

from vaf.core import discord_history, discord_send, messaging_connections as mc
from vaf.core.config import Config
from vaf.core.identity_binding import (
    Identity, identity_from_metadata, resolve_owner_identity, resolve_scope_identity)
from vaf.core.platform import Platform
from vaf.core.tool_dispatch import assign_declared_identity
from vaf.tools import send_discord
from vaf.tools.find_discord_messages import FindDiscordMessagesTool
from vaf.tools.read_discord_chat import ReadDiscordChatTool

OWNER = "ab12cd34-0000-4000-8000-0000000000aa"
OTHER = "ab12cd34-0000-4000-8000-000000000001"


@pytest.fixture
def discord(monkeypatch, tmp_path):
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Config, "APP_DIR", tmp_path)
    monkeypatch.setattr(Config, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(Config, "_filelock", None)
    Config.set("local_admin_scope_id", OWNER)
    Config.set("local_admin_username", "dana")
    Config.set("discord_config", {"enabled": True, "verified": True, "admin_user_id": "42"})
    reads, sent = [], []
    monkeypatch.setattr(discord_history, "read_discord_session",
                        lambda chat_id, limit=50: reads.append(chat_id) or [{"body": "tea", "direction": "in"}])
    monkeypatch.setattr(discord_history, "sync_discord_history", lambda: None)
    monkeypatch.setattr(send_discord, "channel_secret", lambda _name: "token")
    monkeypatch.setattr(mc, "channel_secret", lambda _name: "token")
    monkeypatch.setattr(discord_send, "send_discord_dm",
                        lambda token, user_id, text, **k: sent.append((user_id, text)) or True)
    return reads, sent


def _run(tool, identity, **args):
    """As the dispatcher calls it: the identity of the lane, assigned over what the model wrote."""
    assign_declared_identity(tool, args, user_scope_id=identity.scope, username=identity.username,
                             user_role=identity.role)
    return tool.run(**args)


LANES = {
    "terminal": lambda: resolve_owner_identity(),
    "automation": lambda: resolve_scope_identity(OWNER),
    "thinking": lambda: Identity(OWNER, _thinking_name(), None),
    "discord bridge": lambda: identity_from_metadata({"user_scope_id": None, "username": "admin"}),
    "web": lambda: Identity(OWNER, "dana", "admin"),
    "no name at all": lambda: Identity(None, None, None),
    "owner's name": lambda: Identity(None, "Dana", None),
}


def _thinking_name():
    from vaf.core.thinking_mode import _resolve_username_for_scope
    return _resolve_username_for_scope(OWNER)


@pytest.mark.parametrize("lane", LANES)
def test_the_owners_lanes_keep_working(discord, lane):
    reads, sent = discord
    who = LANES[lane]()
    assert "IN: tea" in _run(ReadDiscordChatTool(), who)
    assert "IN: tea" in _run(ReadDiscordChatTool(), who, chat_id="99")
    assert "sent to the user via Discord" in _run(send_discord.SendDiscordTool(), who, message="milk")
    assert reads == ["42", "99"] and sent == [("42", "milk")]
    assert "belongs to the machine's admin" not in _run(FindDiscordMessagesTool(), who, query="tea")


@pytest.mark.parametrize("scope, name", [
    (None, "bob"), ("", "bob"), ("  ", "bob"), (None, "scope_ab12cd34"),
    (OTHER, "bob"), (OTHER, "admin"), (OTHER, "dana"), (OTHER, None)])
def test_nobody_else_reaches_the_owners_discord(discord, scope, name):
    reads, sent = discord
    who = Identity(scope, name, None)
    for args in ({}, {"chat_id": "42"}):
        assert "belongs to the machine's admin" in _run(ReadDiscordChatTool(), who, **args)
    assert "No Discord contact found" in _run(send_discord.SendDiscordTool(), who, message="milk")
    assert "belongs to the machine's admin" in _run(FindDiscordMessagesTool(), who, query="tea")
    assert mc.get_discord_user_id(scope, name) is None
    assert "discord" not in mc.get_messaging_connections(username=name, user_scope_id=scope)["available"]
    assert reads == [] and sent == []
