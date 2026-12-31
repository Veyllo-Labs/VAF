# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The ID the workflow and skill editors make from a name (`web/lib/nameToId.ts`), run through
node: a name in any script gets an ID the server accepts and that is not taken yet, and a plain
name keeps the ID it always had.
"""
import json
import os
import random
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from _web_source import strip_js_comments

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
MODULE = WEB / "lib" / "nameToId.ts"
SETTINGS = WEB / "components" / "settings"
_TS = WEB / "node_modules" / "typescript"
_SERVER_RULE = re.compile(r"[a-z][a-z0-9_]*")

WORKFLOW = {"fallback": "my_workflow", "digitPrefix": "w_"}
SKILL = {"fallback": "my_skill", "digitPrefix": "s_"}

_SCRIPT = (
    "const ts = require(process.argv[1]);"
    "const fs = require('fs');"
    "const js = ts.transpileModule(fs.readFileSync(process.argv[2], 'utf8'), {compilerOptions:"
    " {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2017}}).outputText;"
    "const mod = {exports: {}}; new Function('module', 'exports', js)(mod, mod.exports);"
    "const calls = JSON.parse(fs.readFileSync(0, 'utf8'));"
    "process.stdout.write(JSON.stringify(calls.map(([name, options]) => mod.exports.nameToId(name, options))));"
)


def _ids(calls):
    if shutil.which("node") is None or not _TS.is_dir():
        pytest.skip("node or web/node_modules/typescript is not installed")
    res = subprocess.run(["node", "-e", _SCRIPT, str(_TS), str(MODULE)], input=json.dumps(calls),
                         capture_output=True, text=True, encoding="utf-8", timeout=300)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def _plain_id(name, fallback):
    """What both editors made of a name of a-z, A-Z, 0-9 and spaces before they shared one rule."""
    return re.sub(r"\s+", "_", re.sub(r"[^a-z0-9\s]", "", name.lower()).strip()) or fallback


TABLE = [
    ("週報", [], "my_workflow"),
    ("週報", ["my_workflow"], "my_workflow_2"),
    ("Отчёт", ["my_workflow", "my_workflow_2"], "my_workflow_3"),
    ("", [], "my_workflow"),
    ("Über uns", [], "ueber_uns"),
    ("U\u0308ber uns", [], "ueber_uns"),            # the same letters, as macOS writes them
    ("GRÖẞE Maß", [], "groesse_mass"),
    ("Año", [], "ano"),
    ("Işık raporu", [], "isik_raporu"),
    ("İstanbul", [], "istanbul"),
    ("Ｗｅｅｋｌｙ report™", [], "weekly_reporttm"),
    ("2024 Bericht", [], "w_2024_bericht"),
    ("2024 Bericht", ["w_2024_bericht"], "w_2024_bericht_2"),
    ("Weekly  report!", ["weekly_report"], "weekly_report_2"),
    ("a - b", [], "a_b"),
    (" - ", [], "my_workflow"),
    ("Con", [], "con_2"),                          # a device on Windows
    ("NUL", ["nul_2"], "nul_3"),
    ("Contacts", [], "contacts"),
]


def test_the_id_of_a_name():
    """MUTATIONS, each red: ignore `taken`, drop the spelled-out letters, drop `digitPrefix`,
    drop the first `normalize` (the decomposed umlaut), drop the second `toLowerCase`, drop
    `WINDOWS_DEVICE`."""
    got = _ids([[name, {**WORKFLOW, "taken": taken}] for name, taken, _ in TABLE])
    assert got == [want for _, _, want in TABLE]
    assert all(_SERVER_RULE.fullmatch(i) for i in got)
    assert _ids([["週報", {**SKILL, "taken": ["my_skill"]}], ["3D print", SKILL]]) == ["my_skill_2", "s_3d_print"]


def test_a_plain_name_keeps_the_id_it_had():
    names = ["My Cool Workflow", "report", "  Two  words ", "Version 2 of it", "a", "X1"]
    for options in (WORKFLOW, SKILL):
        assert _ids([[n, options] for n in names]) == [_plain_id(n, "") for n in names]


_POOL = [(0x20, 0x7E), (0x20, 0x7E), (0xA0, 0x24F), (0x300, 0x36F), (0x370, 0x5FF), (0x600, 0x6FF),
         (0xE00, 0xE7F), (0x1E00, 0x1EFF), (0x2000, 0x24FF), (0x3040, 0x30FF), (0x4E00, 0x9FFF),
         (0xAC00, 0xD7A3), (0xFF01, 0xFF5E), (0x1F300, 0x1F64F), (0x1D400, 0x1D7FF)]


def _draws(count, seed):
    rng = random.Random(seed)
    plain = "abcxyzABCXYZ0189   "
    for i in range(count):
        if i % 3 == 0:
            name = rng.choice("abcXYZ") + "".join(rng.choice(plain) for _ in range(rng.randint(0, 20)))
        else:
            name = "".join(chr(rng.randint(*rng.choice(_POOL))) for _ in range(rng.randint(0, 20)))
        yield i % 3 == 0, name


def test_every_name_gets_a_valid_and_free_id_under_fuzz():
    """Seeded (2,000 names in the suite; `VAF_FUZZ_DRAWS` for a larger run outside it). Each name
    is asked twice: free, and with its first answer taken. MUTATION: return `id` for a taken one
    - red."""
    draws = list(_draws(int(os.environ.get("VAF_FUZZ_DRAWS", "2000")), seed=759))
    first = _ids([[name, WORKFLOW] for _, name in draws])
    second = _ids([[name, {**WORKFLOW, "taken": [i, i + "_2"]}] for (_, name), i in zip(draws, first)])
    wrong = [(name, a, b) for (plain, name), a, b in zip(draws, first, second)
             if not _SERVER_RULE.fullmatch(a) or b != a + "_3"
             or (plain and a != _plain_id(name, "my_workflow"))]
    assert not wrong, f"{len(wrong)} of {len(draws)} names, first: {wrong[:3]}"


@pytest.mark.parametrize("name, setter, options", [
    ("WorkflowCreator.tsx", "setWfId", "{ fallback: 'my_workflow', digitPrefix: 'w_', taken: takenIds }"),
    ("SkillsEditor.tsx", "setSId", "{ fallback: 'my_skill', digitPrefix: 's_', taken: [...RESERVED_SKILL_IDS, ...takenIds] }"),
])
def test_the_editors_use_it_only_for_the_automatic_id(name, setter, options):
    """One call, on the name; an ID typed by hand switches it off and is stored as typed.
    MUTATIONS: pass the typed ID through `nameToId`; drop `!idEdited` - red."""
    src = strip_js_comments((SETTINGS / name).read_text(encoding="utf-8"))
    assert src.count("nameToId(") == 1
    assert f"const autoId = nameToId(name, {options});" in src
    assert f"if (!isEdit && !idEdited) {setter}(autoId);" in src
    assert src.count("autoId") == 4          # the call, the first value, the effect and its list
    assert "setIdEdited(true); " + setter + "(e.target.value);" in re.sub(r"\s+", " ", src)


def test_the_reserved_and_device_names_are_the_servers():
    """MUTATIONS: drop an ID from `RESERVED_SKILL_IDS`, or a device from `WINDOWS_DEVICE` - red."""
    from vaf.core.path_jail import _WINDOWS_DEVICES
    from vaf.core.skills_registry import _RESERVED_IDS
    src = MODULE.read_text(encoding="utf-8")
    listed = re.search(r"RESERVED_SKILL_IDS = \[([^\]]*)\]", src).group(1)
    assert set(re.findall(r"'(\w+)'", listed)) == _RESERVED_IDS
    devices = sorted(d for d in _WINDOWS_DEVICES if _SERVER_RULE.fullmatch(d))
    assert len(devices) >= 24
    assert _ids([[d, WORKFLOW] for d in devices]) == [d + "_2" for d in devices]


def test_a_new_skill_or_agent_workflow_of_a_device_name_is_refused(monkeypatch):
    """An existing one stays reachable, so it can be deleted. MUTATION: drop the check in
    `validate_skill_id` or in `create` of the workflow builder - red."""
    from vaf.core.skills_registry import validate_skill_id
    from vaf.tools.agent_workflow_builder import AgentWorkflowBuilderTool
    assert validate_skill_id("con") == "con" and validate_skill_id("contacts", new=True) == "contacts"
    with pytest.raises(ValueError):
        validate_skill_id("con", new=True)
    monkeypatch.setattr(AgentWorkflowBuilderTool, "_is_admin", lambda self: True)
    answer = AgentWorkflowBuilderTool()._create_persistent({"workflow_id": "con", "name": "N", "steps": []})
    assert "cannot be a file name" in answer


def test_every_way_to_a_new_skill_asks_for_a_portable_id(tmp_path, monkeypatch):
    """The agent's tool, the zip import and the editor. MUTATION: drop `new=` at any of them - red."""
    import zipfile
    from vaf.core import skills_registry
    from vaf.tools.create_skill import CreateSkillTool
    monkeypatch.setattr(skills_registry, "get_skills_dir", lambda: tmp_path)
    text = "---\nname: Con\ndescription: d\n---\nbody\n"
    assert "device name" in CreateSkillTool().run(skill_id="con", name="Con", description="d", body="body")
    packed = tmp_path / "upload.zip"
    with zipfile.ZipFile(packed, "w") as z:
        z.writestr("con/SKILL.md", text)
    with pytest.raises(ValueError, match="device name"):
        skills_registry.import_skill_zip(packed, created_by="alice")
    server = (WEB.parent / "vaf" / "harness" / "web_server.py").read_text(encoding="utf-8")
    assert 'validate_skill_id(cmd.get("skill_id") or "", new=not _is_update)' in server


def test_the_settings_pass_the_ids_that_exist():
    """MUTATION: drop either `takenIds` - red."""
    src = (WEB / "components" / "SettingsModal.tsx").read_text(encoding="utf-8")
    assert src.count("takenIds={workflows.map(w => w.id)}") == 1
    assert src.count("takenIds={skills.map(s => s.id)}") == 1
