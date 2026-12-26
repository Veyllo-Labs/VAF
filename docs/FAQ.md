# FAQ - Developers Building on VAF

Short answers with pointers, for developers embedding or extending VAF.
Product/install troubleshooting lives in
[INSTALLATION_GUIDE.md](setup/INSTALLATION_GUIDE.md) and the platform setup
docs; debugging runtime issues in [DEBUGGING.md](DEBUGGING.md).

## Install and requirements

**Is VAF on PyPI?**
Yes (prerelease during the alpha): `pip install --pre vaf` gets the slim base,
`pip install --pre "vaf[memory,server]"` adds extras. A source checkout
(`git clone` + `pip install -e .`) works too. See [EMBEDDING.md](EMBEDDING.md).
The package carries VAF's web interface already built, so `vaf[server]` serves it
with no Node.js on the machine; a source checkout builds its own at the first start.
A pip install brings no database, and signing in needs one:
[Install](EMBEDDING.md#install) says how to give it one.

**Which Python versions are supported?**
3.10 to 3.13, the range CI tests (`requires-python` in pyproject.toml).

**Do I need Docker?**
The agent itself runs without it. Docker is hard-required for code-execution
tools (`python_sandbox`, the test runner - there is deliberately no host
fallback) and for the memory/RAG stack (PostgreSQL, Redis). Without Docker
those tools return error strings and the run continues. See the security
posture section in [EMBEDDING.md](EMBEDDING.md).

## Embedding

**Why does a tool come back with `[ERROR] Tool '...' requires confirmation`?**
The embedded default is `VAF_NONINTERACTIVE=1`: confirmation-gated tools
return an error string instead of blocking on a human. Grant specific tools
via the trust mechanisms (`mark_trusted_dir`, `set_tool_policy`) - see
"Headless safety" in [EMBEDDING.md](EMBEDDING.md).

**Why is `run()` slow or downloading gigabytes on first use?**
Local mode readies the model on the first `run()`: a multi-GB download plus
model load. Use an API provider for a quick first test.

**Can one `Agent` be shared across threads?**
No. One instance is one conversation and is effectively single-threaded;
create one instance per parallel conversation. For async callers there is
`await agent.run_async(...)` (a thread-executor wrapper, not a natively async
engine). See the concurrency contract in [CORE_AGENT.md](CORE_AGENT.md).

**Why did `chat_step()` return `"..."` instead of the answer?**
`chat_step()` returns the turn's answer (every answer of the turn, joined, reasoning
stripped). `"..."`, or a `Tool '<name>' finished: ...` line, comes back only when the
loop ended with no answer at all; a failed turn returns its failure text and sets
`last_turn.failed`. The stream callback carries everything that was shown, narration
before a tool call included. The `vaf.Agent` facade's `run()` falls back to the cleaned
stream for a bare `"..."`. The full return contract is in
[CORE_AGENT.md](CORE_AGENT.md).

**VAF writes log files into my venv/site-packages. How do I stop that?**
Set `VAF_LOG_DIR` before starting (a couple of writers ignore it - the
sub-agent debug tree and the desktop leak diagnostics). The full logging map,
including what `debug_logs_enabled` does and does not silence, is in
[DEBUGGING.md](DEBUGGING.md).

**Can I run the main agent on Ollama/vLLM/LM Studio?**
On vLLM, yes: `vaf engine vllm` checks the hardware, installs a pinned vLLM that
VAF manages, downloads a model and switches the local engine (Linux with an
NVIDIA GPU of compute capability 7.5 or newer, or a supported AMD GPU with
ROCm 7.2 or newer; other platforms get a verdict that says why not yet). See [VLLM_ENGINE.md](llm/VLLM_ENGINE.md). A server VAF
does not manage (your own Ollama, vLLM or LM Studio) is not supported for the
main chat loop; the `local_api_url` key redirects only the API-backend
consumers (browser agent, local vision, cloud-to-local failover). See
[EMBEDDING.md](EMBEDDING.md) and [PROVIDER_MODES.md](llm/PROVIDER_MODES.md).

**Can I use my own interface instead of VAF's?**
Yes. `vaf server ui set <folder>` serves your own web files in its place, behind VAF's sign-in, and
`vaf server ui reset` goes back. The contract is [BUILD_YOUR_OWN_UI.md](BUILD_YOUR_OWN_UI.md), a
finished page is [examples/own_web_ui](../examples/own_web_ui/README.md). For an interface without a
browser, see [ARCHITECTURE.md](ARCHITECTURE.md#how-an-interface-connects).

**How do I integrate VAF from a non-Python application?**
Spawn `vaf prompt --output-format stream-json` and parse the NDJSON event
stream. Contract and a runnable parser:
[OBSERVABILITY.md](OBSERVABILITY.md) and
[examples/03_stream_json_subprocess.py](../examples/03_stream_json_subprocess.py).

## Extending

**How do I add a tool without forking VAF?**
Four lanes: per Agent instance via `agent.add_tool(MyTool())` (simplest for
embedding; runnable in
[examples/04_inline_tool.py](../examples/04_inline_tool.py)), a pip package
exposing a `BaseTool` subclass via the `vaf.tools` entry-point group
(recommended for distribution; complete example in
[examples/vaf_example_tool/](../examples/vaf_example_tool/)), the
update-surviving `custom_tools/` folder in the platform data dir, or an
in-tree `vaf/tools/*.py` file for contributions. Registering MCP servers adds
external tools too. See [EMBEDDING.md](EMBEDDING.md) and
[vaf/tools/README.md](../vaf/tools/README.md).

**Can I add my own LLM provider?**
Not without forking today. The provider set lives in one registry,
`vaf/core/provider_registry.py`, but there is no public way to register a
provider of your own into it. The supported escape hatch is `local_api_url`
for the API-backend consumer lanes. A public registration is a known,
deliberately deferred seam (see the closing notes in
[ARCHITECTURE.md](ARCHITECTURE.md)); if it lands, it will be announced in
[CHANGELOG.md](../CHANGELOG.md).

**Can I swap the memory backend?**
No - long-term memory is PostgreSQL + pgvector. The memory stack is optional
though: without it, memory tools fail soft.

## Stability and licensing

**The version says 0.1.0aN - can I build on this?**
The declared public surface (`from vaf import Agent`, `CoreAgent` at the
documented level, `BaseTool`, the entry-point group) follows the
backward-compatibility rules in [RELEASING.md](setup/RELEASING.md) and is
pinned by a CI test; everything else under `vaf.core.*` may change between
releases. During the alpha, breaking changes to the surface are still
possible and are announced in the changelog. See
[ARCHITECTURE.md](ARCHITECTURE.md).

**Can I use VAF inside a closed-source product?**
VAF is AGPL-3.0-or-later with an additional permission for plugins, tools and
workflows, and commercial licensing exists - read
[LICENSING.md](../LICENSING.md) and [COMMERCIAL.md](legal/COMMERCIAL.md); this
FAQ is not the authoritative text.
