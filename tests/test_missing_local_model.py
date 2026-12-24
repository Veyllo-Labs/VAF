# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""`vaf.core.backend.missing_local_model` names what the next local start downloads first: the
same file `ensure_model_available`, and the same vLLM repo `ServerManager.ensure_model_present`,
hands to Hugging Face, for every shape a configured model can have. Nothing is downloaded: both
download functions are stand-ins that record the request and fail.
"""
import pytest

from vaf.core import backend, gpu_detection, inference_profile, local_engine, vllm_server
from vaf.core.config import Config

DEFAULT = "unsloth/Qwen3.5-4B-GGUF/Qwen3.5-4B-Q4_K_M.gguf"
DEFAULT_FILE = "Qwen3.5-4B-Q4_K_M.gguf"


class _Refused(Exception):
    """The recorded request: no download starts."""


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """An installation of its own with an empty models folder; yields its settings, the files
    it holds and the downloads asked for."""
    import huggingface_hub
    values = {"model": "", "local_engine": "llama", "vllm_model": "auto",
              "vision_local_mmproj": "", "inference_profile": "local"}
    real = Config.get.__func__
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, k, d=None: values[k] if k in values else real(cls, k, d)))
    monkeypatch.delenv(inference_profile.NO_LOCAL_ENV, raising=False)
    monkeypatch.setattr(gpu_detection, "recommended_default_model", lambda *a: DEFAULT)
    monkeypatch.setattr(backend, "__file__", str(tmp_path / "vaf" / "core" / "backend.py"))
    asked = []

    def refuse(repo_id, filename=None, **kwargs):
        asked.append(filename or repo_id)
        raise _Refused()

    def snapshot(repo_id, **kwargs):
        if kwargs.get("local_files_only"):
            raise FileNotFoundError(repo_id)
        return refuse(repo_id)
    monkeypatch.setattr(huggingface_hub, "hf_hub_download", refuse)
    monkeypatch.setattr(huggingface_hub, "snapshot_download", snapshot)
    models = tmp_path / "models"
    models.mkdir()
    return values, models, asked


@pytest.mark.parametrize("present", [(), ("Qwen3.5-9B-Q6_K.gguf",), (DEFAULT_FILE,),
                                     ("custom.gguf",), ("mmproj-F16.gguf",), ("file.gguf",)],
                         ids=lambda files: files[0] if files else "empty")
@pytest.mark.parametrize("configured, first", [
    ("", DEFAULT_FILE), ("auto", DEFAULT_FILE), (" AUTO ", DEFAULT_FILE),
    ("Qwen3.5-9B-Q6_K.gguf", "Qwen3.5-9B-Q6_K.gguf"), ("Qwen3.5-9B-Q6_K", "Qwen3.5-9B-Q6_K.gguf"),
    ("custom.gguf", DEFAULT_FILE), ("owner/custom", "custom.gguf"),
    ("owner/repo/file.gguf", "file.gguf"),
    ("mmproj-F16.gguf", DEFAULT_FILE), ("owner/repo/mmproj-F16.gguf", DEFAULT_FILE)])
def test_it_names_the_first_download(machine, configured, first, present):
    """MUTATION: resolve the name a second way (the last part of the ref); leave out the
    projector rule; look for the default only - red."""
    values, models, asked = machine
    values["model"] = configured
    for name in present:
        (models / name).write_bytes(b"GGUF")
    named = backend.missing_local_model()
    assert asked == [], "it asked Hugging Face"
    path = backend.ensure_model_available(configured, models)
    assert named == (asked[0] if asked else ""), (path, asked)
    if not present:
        assert named == first


@pytest.mark.parametrize("installed", [True, False])
@pytest.mark.parametrize("on_disk", [True, False])
@pytest.mark.parametrize("setting", ["auto", "owner/model", "no repo id"])
def test_it_names_the_vllm_repo(machine, monkeypatch, setting, on_disk, installed):
    """An engine that is not installed downloads nothing. MUTATION: drop the `is_installed`
    check; ask no cache - red."""
    values, _models, asked = machine
    values.update(local_engine="vllm", vllm_model=setting)
    monkeypatch.setattr(local_engine, "default_vllm_model", lambda *a: "owner/default")
    monkeypatch.setattr(vllm_server, "is_installed", lambda: installed)
    monkeypatch.setattr(vllm_server, "venv_dir", lambda: _models / "vllm" / "venv")
    if on_disk:
        monkeypatch.setattr(vllm_server, "local_snapshot", lambda repo: str(_models))
    named = backend.missing_local_model()
    assert asked == []
    manager = backend.ServerManager.__new__(backend.ServerManager)
    manager.ensure_model_present()
    assert named == (asked[0] if asked else "")
    expected = {"auto": "owner/default", "owner/model": "owner/model"}.get(setting, "")
    assert named == (expected if installed and not on_disk else "")


def test_it_names_nothing_without_local_models(machine):
    """MUTATION: drop the profile check - red."""
    values, _models, _asked = machine
    values["inference_profile"] = "api"
    assert backend.missing_local_model() == ""
