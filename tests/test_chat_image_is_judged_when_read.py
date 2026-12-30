# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""An image kept with a chat is judged when it is read, for the account whose chat it is.

A chat keeps an image's path. Everything that looks at the picture later goes through
`vaf.core.vision_infer.load_image`: `analyze_image` (from the live history, from the stored chat
and for a path the model names), the one-time description of a new image, and both ways of the
setting `inline_multimodal`. Pinned here, for each of them: only a file the account may read
reaches the vision model, it is the file that was judged, and every image VAF stored itself
reads on, whoever's it is and wherever the home folder lies.

The real tool, the real dispatch and the real message building; only the provider is a stand-in
that keeps what it was sent. Every test names the mutation that turns it red."""
import base64
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.core.vision_infer as vision
import vaf.tools.filesystem as fs
from conftest import bind_chat_stages
from test_checked_file_is_opened import _link, handles  # noqa: F401 - handles is a fixture
from test_runner_turn_binding import BOB_SCOPE, BOB_SESSION, _Provider, _use, world  # noqa: F401
from vaf import ScriptedBackend  # noqa: F401 - before `provider` replaces the class it extends
from vaf.core.agent import Agent
from vaf.core.config import Config
from vaf.core.path_jail import JudgedWalk, PathEscape
from vaf.core.platform import Platform

OWNER = "0a0a0a0a-0000-0000-0000-000000000000"
SECOND_ADMIN = "ab12cd34-1111-0000-0000-000000000000"
TENANT = "cafe1234-0000-0000-0000-000000000000"
OTHER = "ffff0000-0000-0000-0000-000000000000"
MINE, FOREIGN = b"MY OWN PICTURE", b"SOMEBODY ELSE'S PICTURE"
CHAT = "green123456"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home of its own, and settings that hold only what the test puts there."""
    place = (tmp_path / "home").resolve()
    place.mkdir()
    _move_home(monkeypatch, str(place))
    settings = {"provider": "deepseek", "vision_provider": "google", "vision_model": "gemini",
                "vision_mode": "description_tool", "local_admin_scope_id": OWNER,
                "api_model_deepseek": "deepseek-v4-pro"}
    monkeypatch.setattr(Config, "get", staticmethod(lambda k, d=None: settings.get(k, d)))
    monkeypatch.setattr(Config, "load", staticmethod(lambda: dict(settings)))
    monkeypatch.setattr("vaf.core.config.get_local_admin_scope_id", lambda: OWNER)
    monkeypatch.setattr(fs, "_shared_room_roots", lambda scope: [])
    vision._DESC_CACHE.clear()
    yield SimpleNamespace(path=place, settings=settings)
    vision._DESC_CACHE.clear()


def _move_home(monkeypatch, place: str) -> None:
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, place)
    for var in ("XDG_DATA_HOME", "LOCALAPPDATA"):
        monkeypatch.setenv(var, place + "/data")
    for var in ("XDG_CONFIG_HOME", "APPDATA"):
        monkeypatch.setenv(var, place + "/conf")


@pytest.fixture
def provider(monkeypatch):
    """Every picture the vision model was sent, in order, decoded; ``calls`` counts the requests."""
    import vaf.core.api_backend as api

    class _Sent(list):
        calls = 0
    sent = _Sent()

    class _Backend(api.APIBackendManager):
        def __init__(self, *_a, **_k):
            pass

        def chat_completion(self, messages, **_k):
            sent.calls += 1
            sent.extend(_pictures(messages))
            yield "I SEE IT"

    monkeypatch.setattr(api, "APIBackendManager", _Backend)
    return sent


def _pictures(messages) -> list:
    return [base64.b64decode(block["image_url"]["url"].split(",", 1)[1])
            for m in messages if isinstance(m.get("content"), list)
            for block in m["content"] if block.get("type") == "image_url"]


def _stored(scope, data=MINE, chat=CHAT, name="shot.png") -> dict:
    """An image as the web page, Telegram and Discord store it: the one function all three use."""
    from vaf.harness.web_server import _persist_attached_images_to_files
    image = _persist_attached_images_to_files(
        [{"data": base64.b64encode(data).decode(), "mime_type": "image/png", "name": name}],
        chat, scope)[0]
    assert "data" not in image and Path(image["path"]).is_file()
    return image


def _agent(scope, role, history=()):
    """The real stages of a chat turn on an agent without a model."""
    from vaf.tools.vision import AnalyzeImageTool
    agent = bind_chat_stages(SimpleNamespace(
        tools={"analyze_image": AnalyzeImageTool()}, history=list(history), config=None,
        _event_sink=None, _noninteractive=True, _current_turn_thinking_mode=False,
        _current_chat_source="web", current_session_id=CHAT, _current_user_scope_id=scope,
        _current_user_role=role, _current_username="alice", _record_tool_used=lambda n: None,
        _plan_gate_decision=lambda *a, **k: None, _ask_first_gate_decision=lambda *a: None,
        _proactive_reply_gate_decision=lambda *a: None,
        _room_mode_gate_decision=lambda *a: None, _thinking_reply_context=None,
        _consolidate_system_messages=lambda m: m, provider="deepseek", filename="",
        model_display_name=""))
    agent.config = {"api_model_deepseek": "deepseek-v4-pro"}
    return agent


def _ask(agent, **args) -> str:
    return str(Agent.execute_tool(agent, "analyze_image", {"prompt": "what is it?", **args}))


def _turn(images):
    return [{"role": "user", "content": "look", "images": images}]


def _from_history(home, monkeypatch, image, who):
    return _ask(_agent(*who, _turn([image])))


def _from_stored_chat(home, monkeypatch, image, who):
    from vaf.core.session import Message
    chat = SimpleNamespace(messages=[Message(role="user", content="look",
                                             metadata={"images": [image]})])
    monkeypatch.setattr("vaf.core.session.SessionManager",
                        lambda *a, **k: SimpleNamespace(load=lambda sid: chat))
    return _ask(_agent(*who))


def _named(home, monkeypatch, image, who):
    return _ask(_agent(*who), image_path=image["path"])


def _described(home, monkeypatch, image, who):
    images = [dict(image)]
    Agent._ensure_image_base_descriptions(_agent(*who), images)
    return images[0].get("base_description", "")


def _inline(home, monkeypatch, image, who):
    """The main model sees pictures itself: what it is sent counts as sent."""
    home.settings.update(vision_mode="inline_multimodal")
    agent = _agent(*who)
    agent.provider, agent.config = "google", {"api_model_google": "gemini"}
    messages = Agent._prepare_messages(agent, _turn([image]))
    home.sent.extend(_pictures(messages))
    return str([b for m in messages for b in m["content"]
                if isinstance(b, dict) and b.get("type") == "text"])


def _inline_fallback(home, monkeypatch, image, who):
    home.settings.update(vision_mode="inline_multimodal")
    return str(Agent._prepare_messages(_agent(*who), _turn([image])))


READERS = {"history": _from_history, "stored chat": _from_stored_chat, "named path": _named,
           "description": _described, "inline": _inline, "inline fallback": _inline_fallback}


@pytest.fixture(params=READERS)
def look(request, home, provider, monkeypatch):
    """``look(image, scope, role)``: (the pictures the model got, what came back)."""
    home.sent = provider

    def _look(image, scope, role=None):
        provider.clear()
        answer = READERS[request.param](home, monkeypatch, image, (scope, role))
        return list(provider), answer
    _look.reader = request.param
    return _look


# -- what may not be read ------------------------------------------------------------------

def _replace(path: Path, target: Path) -> None:
    path.rename(path.with_name(path.name + ".old"))
    _link(path, target)


@pytest.mark.parametrize("place", ["the image", "its folder", "the chat's folder"])
def test_what_stands_at_the_images_place_is_judged(look, home, handles, place):
    """MUTATION: read `path` with `Path.read_bytes` in `load_image` - red for every reader. Drop
    the account in `image_to_b64`'s call for either inline way, or in `_ensure_image_base_descriptions`
    - red for that one."""
    image, other = _stored(TENANT), _stored(OTHER, FOREIGN)
    assert look(image, TENANT, "user")[0] == [MINE]
    vision._DESC_CACHE.clear()
    mine, theirs = Path(image["path"]), Path(other["path"])
    if place != "the image":
        theirs = theirs.rename(theirs.with_name(mine.name))
        up = 1 if place == "its folder" else 2
        mine, theirs = mine.parents[up - 1], theirs.parents[up - 1]
    _replace(mine, theirs)
    sent, answer = look(image, TENANT, "user")
    assert sent == [] and "I SEE IT" not in answer
    assert "ffff0000" not in answer and "SOMEBODY" not in answer


def test_a_path_of_another_account_in_the_history_is_refused(look, home):
    """MUTATION: enter no jail in `load_image` - red for the description and the inline ways."""
    sent, answer = look(_stored(OTHER, FOREIGN), TENANT, "user")
    assert sent == [] and "I SEE IT" not in answer


@pytest.mark.parametrize("place", ["the image", "its folder"])
def test_the_file_that_was_judged_is_the_one_that_is_sent(look, home, handles, monkeypatch, place):
    """The exchange happens once, right after the judgement. MUTATION: open the path again
    instead of the entry in `open_stored` - red."""
    image, other = _stored(TENANT), _stored(OTHER, FOREIGN)
    mine, theirs = Path(image["path"]), Path(other["path"])
    if place == "its folder":
        theirs = theirs.rename(theirs.with_name(mine.name)).parent
        mine = mine.parent
    judged, done = JudgedWalk.start, []

    def start(walk):
        entry = judged(walk)
        if not done:
            done.append(1)
            _replace(mine, theirs)
        return entry
    monkeypatch.setattr(JudgedWalk, "start", start)
    sent, answer = look(image, TENANT, "user")
    assert done and FOREIGN not in sent and "ffff0000" not in answer


def test_the_refusal_is_an_answer_without_the_place(home, provider):
    """MUTATION: let `_look` pass on the reason it caught - red (it names the link's target or the
    folder); let it go on to the vision call - red."""
    from vaf.core.context import tool_result_is_error
    image, other = _stored(TENANT), _stored(OTHER, FOREIGN)
    _replace(Path(image["path"]), Path(other["path"]))
    answer = _ask(_agent(TENANT, "user", _turn([image])))
    assert answer.startswith("Error: the image `shot.png` was not looked at")
    assert "may read" in answer and "attach the image again" in answer
    assert "VAF_Projects" not in answer and "attachments" not in answer
    assert tool_result_is_error(answer) and provider == []


def test_a_description_is_only_given_for_the_image_that_was_read(home, provider):
    """Another account's picture was described before. MUTATION: ask the memo before
    `load_image` in `describe_image_cached`, with the path as its key - red."""
    image, other = _stored(TENANT), _stored(OTHER, FOREIGN)
    assert vision.describe_image_cached(other, user_scope_id=OTHER) == "I SEE IT"
    _replace(Path(image["path"]), Path(other["path"]))
    assert vision.describe_image_cached(image, user_scope_id=TENANT) is None
    assert provider == [FOREIGN]


def test_another_image_at_the_same_place_gets_its_own_description(home, provider):
    """MUTATION: key the memo by the path for an image that was read - red."""
    image, new = _stored(TENANT), b"A NEWER PICTURE"
    for _ in range(2):
        assert vision.describe_image_cached(image, user_scope_id=TENANT) == "I SEE IT"
    Path(image["path"]).write_bytes(new)
    vision.describe_image_cached(image, user_scope_id=TENANT)
    assert provider == [MINE, new]


def test_a_file_that_could_not_be_read_is_not_tried_again_without_the_account(
        home, provider, monkeypatch):
    """It is gone for the first look and leads to another account's picture for a second.
    MUTATION: go on to `vision_infer` after a failed read in `describe_image_cached` - red."""
    image, other = _stored(TENANT), _stored(OTHER, FOREIGN)
    place = Path(image["path"])
    place.unlink()
    read = vision.load_image

    def load(img, **account):
        try:
            return read(img, **account)
        except FileNotFoundError:
            _link(place, Path(other["path"]))
            raise
    monkeypatch.setattr(vision, "load_image", load)
    assert vision.describe_image_cached(image, user_scope_id=TENANT) is None
    assert place.is_symlink() and provider == []


@pytest.mark.parametrize("case", ["blank scope", "no answer"])
def test_an_account_nobody_can_name_reads_nothing(look, home, monkeypatch, case):
    """As for `read_file`. MUTATION: allow on an error in `compute_user_jail` - red."""
    image, scope = _stored(TENANT), TENANT
    if case == "blank scope":
        scope = "   "
    else:
        def broken(_scope):
            raise RuntimeError("no answer")
        monkeypatch.setattr("vaf.core.session.get_user_projects_root", broken)
    assert look(image, scope, "user")[0] == []


def test_a_refused_image_is_left_out_like_a_missing_one(home, provider, monkeypatch):
    """MUTATION: raise out of `image_to_b64` for a refused file - red."""
    home.sent = provider
    refused, missing = _stored(OTHER, FOREIGN), _stored(TENANT)
    Path(missing["path"]).unlink()
    for reader in (_inline, _inline_fallback):
        assert (reader(home, monkeypatch, refused, (TENANT, "user"))
                == reader(home, monkeypatch, missing, (TENANT, "user")))
    assert provider == []


def test_an_empty_file_is_read_once(look, home, monkeypatch):
    """The entry is exchanged right after the first read. MUTATION: let `load_image` take an
    image with empty bytes for one that was not read - red for the description."""
    image, other = _stored(TENANT), _stored(OTHER, FOREIGN)
    place = Path(image["path"])
    place.write_bytes(b"")
    opened, reads = fs.open_stored, []

    class _Once:
        def __init__(self, file):
            self.file = file

        def __enter__(self):
            return self.file

        def __exit__(self, *_exc):
            self.file.close()
            if len(reads) == 1:
                _replace(place, Path(other["path"]))

    def open_stored(path):
        reads.append(path)
        return _Once(opened(path))
    monkeypatch.setattr(fs, "open_stored", open_stored)
    sent, answer = look(image, TENANT, "user")
    assert place.is_symlink() and len(reads) == 1
    assert sent == [] and "I SEE IT" not in answer


def test_an_image_file_has_the_size_limit_of_an_upload(look, home, monkeypatch):
    """MUTATION: drop the question to the open file in `load_image` - red (it is read); drop
    the limit altogether - red; answer it as any unreadable file in `_look` - red."""
    monkeypatch.setattr(vision, "IMAGE_FILE_MAX_BYTES", len(MINE))
    image = _stored(TENANT)
    assert look(image, TENANT, "user")[0] == [MINE]
    vision._DESC_CACHE.clear()
    Path(image["path"]).write_bytes(MINE + b"!")
    sent, answer = look(image, TENANT, "user")
    assert sent == [] and "I SEE IT" not in answer
    if look.reader in ("history", "stored chat", "named path"):
        assert answer.startswith("Error: the image `") and "is larger than" in answer


@pytest.mark.parametrize("grown", [False, True])
def test_a_file_over_the_limit_is_not_read_whole(home, monkeypatch, grown):
    """Asked of the open file before the read, and the read is bounded for a file that grows
    after the answer. MUTATION: drop either half of the condition in `load_image` - red."""
    import io
    import os
    monkeypatch.setattr(vision, "IMAGE_FILE_MAX_BYTES", 10)
    asked = []

    class _File(io.BytesIO):
        def read(self, size=-1):
            asked.append(size)
            return super().read(size)

        def fileno(self):
            return 0
    monkeypatch.setattr(vision, "os", SimpleNamespace(
        fstat=lambda _fd: SimpleNamespace(st_size=5 if grown else 100), strerror=os.strerror))
    monkeypatch.setattr(fs, "open_stored", lambda _path: _File(b"x" * 100))
    with pytest.raises(OSError):
        vision.load_image({"path": "/x.png"})
    assert sum(asked) == (11 if grown else 0) and min(asked, default=0) >= 0


def test_an_upload_is_stored_up_to_the_same_limit(home, monkeypatch):
    """MUTATION: a number of its own in `_persist_attached_images_to_files` - red."""
    from vaf.harness.web_server import _persist_attached_images_to_files
    assert vision.IMAGE_FILE_MAX_BYTES == 25 * 1024 * 1024
    monkeypatch.setattr(vision, "IMAGE_FILE_MAX_BYTES", len(MINE))
    _stored(TENANT)
    big = {"data": base64.b64encode(MINE + b"!").decode(), "mime_type": "image/png", "name": "b"}
    assert _persist_attached_images_to_files([big], CHAT, TENANT) == [big]


def test_the_vision_provider_is_only_asked_about_pictures_it_gets(home, provider, monkeypatch):
    """MUTATION: call the provider with no image left - red; name every image of the message
    again instead of the sent ones - red."""
    home.settings.update(vision_mode="inline_multimodal")
    own, foreign = _stored(TENANT, name="own.png"), _stored(OTHER, FOREIGN, name="foreign.png")

    def shown(images):
        return Agent._prepare_messages(_agent(TENANT, "user"), _turn(images))[-1]["content"]
    refused = shown([foreign])
    assert provider.calls == 0 and "analysed" not in refused
    assert "`foreign.png` could not be read" in refused and refused.endswith("look")
    assert "does not support vision" not in refused
    mixed = shown([own, foreign])
    assert provider.calls == 1 and provider == [MINE]
    assert "Image(s) own.png analysed]\nI SEE IT" in mixed and "foreign.png" not in mixed


@pytest.mark.parametrize("target", ["data", ".env"])
def test_nobodys_chat_image_leads_to_a_protected_file(look, home, target):
    """The machine owner's neither: their own tools do not read those files. MUTATION: drop the
    `is_vaf_state` question or the names from `_stored_refusal` - no change here, because a link's
    target is judged by the ordinary rule; drop the judgement of the target
    (`_judge_target` in `JudgedWalk._entry`) - red."""
    image = _stored(OWNER)
    secret = (Platform.data_dir() / "channel_messages.db" if target == "data"
              else home.path / "Documents" / ".env")
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_bytes(FOREIGN)
    _replace(Path(image["path"]), secret)
    assert FOREIGN not in look(image, OWNER, "admin")[0]


# -- what goes on --------------------------------------------------------------------------

WHO = {
    "the owner": (OWNER, "admin", OWNER),
    "the owner without a role": (OWNER, None, OWNER),
    "a second administrator": (SECOND_ADMIN, "admin", SECOND_ADMIN),
    "a second administrator on a messenger": (SECOND_ADMIN, None, SECOND_ADMIN),
    "an administrator in another account's chat": (OWNER, "admin", TENANT),
    "a second administrator in another account's chat": (SECOND_ADMIN, "admin", TENANT),
    "an account": (TENANT, "user", TENANT),
    "an account on a messenger": (TENANT, None, TENANT),
    "the owner on Discord": (OWNER, None, None),
    "no account": (None, None, None),
}
HOMES = ["ordinary", "on a share", "below a system folder", "reached through a link",
         "a link into a system folder"]


def _put_home(home, monkeypatch, where: str) -> None:
    if where == "ordinary":
        return
    if where == "on a share":
        if fs.os.name == "nt":
            pytest.skip("a share of this host's own needs a server")
        # On POSIX two leading slashes open the same folder and are spelled like a share.
        _move_home(monkeypatch, "/" + str(home.path))
    elif where == "below a system folder":
        _system_folder(monkeypatch, home.path)
    else:
        # The second as on a system whose /home is a link to /var/home.
        elsewhere = home.path.parent / "disk"
        elsewhere.mkdir()
        _link(home.path / "Documents", elsewhere)
        if where == "a link into a system folder":
            _system_folder(monkeypatch, elsewhere)


def _system_folder(monkeypatch, folder: Path) -> None:
    """``folder`` counts as one of the folders the file tools do not enter, like ``/var``."""
    if fs.os.name == "nt":
        pytest.skip("the system folders of Windows are names, not places")
    monkeypatch.setattr(fs, "_TEMP_ROOTS", ())
    monkeypatch.setattr(fs, "BLOCKED_DIRS", [*fs.BLOCKED_DIRS, folder.as_posix()])


@pytest.mark.parametrize("where", HOMES)
@pytest.mark.parametrize("who", WHO)
def test_every_image_vaf_stored_reads_on(look, home, handles, monkeypatch, who, where):
    """MUTATION: judge with `walk_allowed` alone in `open_stored` - red on a share and below a
    system folder; know only the first spelling in `_below_projects` - red for the link into one;
    drop the role in `load_image` - red for the second administrator."""
    if look.reader == "named path" and where not in ("ordinary", "reached through a link"):
        pytest.skip("a path the model names is read_file's question, which is refused there")
    scope, role, stored_for = WHO[who]
    _put_home(home, monkeypatch, where)
    assert look(_stored(stored_for), scope, role)[0] == [MINE]


def test_a_members_picture_from_the_rooms_folder_reads_on(home, provider, monkeypatch):
    """Also in a turn another member woke, which sees that folder only. MUTATION: install the
    account's jail instead of nesting it - red."""
    folder = Platform.documents_dir() / "VAF_Projects" / "ffff0000" / "room-folder"
    folder.mkdir(parents=True)
    (folder / "plan.png").write_bytes(MINE)
    monkeypatch.setattr(fs, "_shared_room_roots", lambda scope: [str(folder)])
    agent = _agent(TENANT, "user")
    agent._room_turn = {"room_id": "room-x", "from_user_only": False, "shared_folder": str(folder)}
    assert "I SEE IT" in _ask(agent, image_path=str(folder / "plan.png"))
    assert provider == [MINE]


def test_pictures_without_a_file_read_on(home, provider):
    """Screenshots of the browser, pages of a PDF, a marked part of an image, old chats: their
    bytes come with them. MUTATION: refuse an image without a path in `load_image` - red."""
    for data in (MINE, base64.b64encode(MINE).decode(),
                 "data:image/png;base64," + base64.b64encode(MINE).decode()):
        assert vision.vision_infer([{"data": data}], "what?") == "I SEE IT"
        assert vision.describe_image_cached({"data": data}) == "I SEE IT"
    assert set(provider) == {MINE}


# -- the rule itself -----------------------------------------------------------------------

def test_only_the_projects_folder_is_spared_the_question_where_it_lies(home, monkeypatch):
    """MUTATION: leave out the names, `is_vaf_state`, `in_vaf_code` or the jail in
    `_stored_refusal` - red each."""
    from vaf.core.workspace_guard import in_vaf_code
    _put_home(home, monkeypatch, "below a system folder" if fs.os.name != "nt" else "ordinary")
    projects = Platform.documents_dir() / "VAF_Projects"
    chat = projects / "cafe1234" / CHAT
    for name in ("shot.png", ".env", "state.png", "code.png"):
        chat.mkdir(parents=True, exist_ok=True)
        (chat / name).write_bytes(MINE)
    monkeypatch.setattr("vaf.core.data_stores.is_vaf_state",
                        lambda p, mode="write": str(p).endswith("state.png"))
    monkeypatch.setattr("vaf.core.workspace_guard.in_vaf_code",
                        lambda p, **k: str(p).endswith("code.png") or in_vaf_code(p, **k))
    with fs.open_stored(chat / "shot.png") as fh:
        assert fh.read() == MINE
    for name in (".env", "state.png", "code.png"):
        with pytest.raises(PathEscape):
            fs.open_stored(chat / name)
    with fs.user_jail(OTHER, "user", mode="read"), pytest.raises(PathEscape):
        fs.open_stored(chat / "shot.png")
    with pytest.raises(FileNotFoundError):
        fs.open_stored(chat / "gone.png")
    with pytest.raises(PathEscape):
        fs.open_stored(chat)


def test_a_path_through_endless_links_is_refused_before_anything_follows_it(home):
    """MUTATION: leave `links_without_end` out of `_stored_refusal` - red."""
    chat = Platform.documents_dir() / "VAF_Projects" / "cafe1234" / CHAT
    chat.mkdir(parents=True)
    _link(chat / "round.png", chat / "round.png")
    with pytest.raises(PathEscape) as refused:
        fs.open_stored(chat / "round.png")
    assert str(refused.value) == fs.ENDLESS_LINKS_REFUSAL


def test_a_share_somebody_else_named_is_never_asked(home, monkeypatch):
    """MUTATION: resolve the path in `_below_projects` before comparing it - red."""
    import os
    asked = []
    real = os.path.realpath

    def realpath(path, *a, **k):
        asked.append(str(path))
        return real(path, *a, **k)
    monkeypatch.setattr(os.path, "realpath", realpath)
    shares = ("//evil.example/share/x.png", "\\\\evil.example\\share\\x.png")
    for path in shares:
        with pytest.raises((PathEscape, OSError)):
            fs.open_stored(path)
    assert not set(shares) & set(asked)


# -- a whole turn --------------------------------------------------------------------------

def test_a_whole_turn_describes_only_what_the_account_may_read(world, provider, monkeypatch):  # noqa: F811
    """`chat_step` with two images: the account's own and one that leads elsewhere. MUTATION:
    call `describe_image_cached` without the account in `_ensure_image_base_descriptions` - red."""
    from vaf.core.identity_binding import Identity, bind_identity
    monkeypatch.setattr("vaf.core.model_roles.resolve_role", lambda *a, **k: SimpleNamespace(
        provider="google", model="gemini", source="set"))
    vision._DESC_CACHE.clear()
    own, foreign = _stored(BOB_SCOPE, chat=BOB_SESSION), _stored(OTHER, FOREIGN)
    agent = world.make()
    bind_identity(agent, Identity(scope=BOB_SCOPE, username="bobq7"))
    agent.load_session_context(BOB_SESSION)
    _use(agent, _Provider())
    images = [own, foreign]
    agent.chat_step("What is in the two pictures?", images=images)
    assert provider == [MINE]
    assert own["base_description"] == "I SEE IT" and "base_description" not in foreign
    vision._DESC_CACHE.clear()
