# VAF Tools - Developer Guide

This directory contains all tools for the VAF (AI Agent Framework) system. Tools are Python classes that are automatically discovered and loaded.

---

## Table of Contents

1. [How VAF Tools Work](#how-vaf-tools-work)
2. [Adding a Custom Tool](#adding-a-custom-tool)
3. [Adding an MCP Tool](#adding-an-mcp-tool)
4. [Tool Examples](#tool-examples)
5. [Best Practices](#best-practices)

---

## How VAF Tools Work

### Architecture

VAF uses an **automatic plugin system**:

1. **Automatic Discovery**: All Python files in `vaf/tools/` are scanned at startup
2. **BaseTool Pattern**: Each tool inherits from `BaseTool` and implements `run()`
3. **JSON Schema**: Tools define their parameters using JSON Schema
4. **In-Process Execution**: Tools run in the same Python process (very fast, <1ms latency)

The `parameters` schema is validated at dispatch: common weak-model shape mistakes (a bare string for an array field, a stringified array, `null` on an optional field) are repaired before `run()` is called, and `content` / `code` fields are passed through verbatim. See [../../docs/agents/TOOL_INPUT_REPAIR.md](../../docs/agents/TOOL_INPUT_REPAIR.md).

### Tool Structure

```python
from vaf.tools.base import BaseTool

class MyTool(BaseTool):
    # REQUIRED: Tool name (used by the LLM)
    name = "my_tool"
    
    # REQUIRED: Description for the LLM
    description = "What does this tool do?"
    
    # OPTIONAL: Parameter schema (JSON Schema)
    parameters = {
        "type": "object",
        "properties": {
            "input": {
                "type": "string",
                "description": "Input parameter"
            }
        },
        "required": ["input"]
    }
    
    # OPTIONAL: Only available to Coder Sub-Agent
    coder_only = False
    
    # REQUIRED: Main logic
    def run(self, **kwargs) -> str:
        input_text = kwargs.get("input", "")
        # Tool logic here
        return "Result as string"
```

### Tool Lifecycle

1. **Startup**: VAF scans `vaf/tools/` and loads all `BaseTool` subclasses.
2. **Isolation**: Modules are imported individually. A failure in one tool (e.g., a missing dependency) will log a warning but won't stop other tools from being registered.
3. **Registration**: Valid tool instances are registered in the `agent.tools` dictionary.
4. **Execution**: The LLM calls tools via the standard `tool_calls` protocol.

### Optional Dependencies

Some tools depend on extra packages. VAF handles these gracefully:
- **GitHub tools** (`github_tools.py`) require **PyGithub** (`pip install PyGithub`).
- If a dependency is missing, VAF logs a `[WARN]` or `[ERROR]` and skips that specific module.
- Always check the console output if a tool is missing from the Web UI list.

---

## Adding a Custom Tool

### Step 1: Create New File

Create a new Python file in `vaf/tools/`:

```bash
# Example: vaf/tools/my_custom_tool.py
```

### Step 2: Implement Tool Class

```python
# vaf/tools/my_custom_tool.py
from vaf.tools.base import BaseTool

class MyCustomTool(BaseTool):
    name = "my_custom_tool"
    description = "Describes what this tool does. The LLM reads this!"
    
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Search query"
            },
            "limit": {
                "type": "integer",
                "description": "Maximum number of results",
                "default": 10
            }
        },
        "required": ["query"]
    }
    
    def run(self, **kwargs) -> str:
        query = kwargs.get("query", "")
        limit = kwargs.get("limit", 10)
        
        # Your tool logic here
        result = f"Searching for: {query}, Limit: {limit}"
        
        return result
```

### Step 3: Done!

The tool is **automatically discovered** on the next VAF startup. No manual registration needed!

### Example: Simple Calculator Tool

```python
# vaf/tools/calculator.py
from vaf.tools.base import BaseTool

class CalculatorTool(BaseTool):
    name = "calculator"
    description = "Performs mathematical calculations"
    
    parameters = {
        "type": "object",
        "properties": {
            "expression": {
                "type": "string",
                "description": "Mathematical expression (e.g., '2 + 2' or '10 * 5')"
            }
        },
        "required": ["expression"]
    }
    
    def run(self, **kwargs) -> str:
        expression = kwargs.get("expression", "")
        
        try:
            # Security: Only allow mathematical expressions
            allowed_chars = set("0123456789+-*/.() ")
            if not all(c in allowed_chars for c in expression):
                return "Error: Only mathematical expressions allowed"
            
            result = eval(expression)  # In production: use a safer parser
            return f"Result: {result}"
        except Exception as e:
            return f"Error: {e}"
```

---

## Adding an MCP Tool

MCP (Model Context Protocol) enables integration of tools from other languages and ecosystems.

### What is MCP?

- **Standardized protocol** for tool integration
- **Language-agnostic**: Tools can be written in Rust, Go, Node.js, etc.
- **JSON-RPC**: Communication over stdio, HTTP, or SSE
- **Ecosystem**: Many pre-built MCP servers available

### Option 1: Register the Server as Native Tools (Recommended)

Declare the server once in `mcp_servers.json` (in the VAF data directory, next to the
custom-tools data). At startup VAF connects to every enabled server, lists its tools,
and registers each one as a native tool named `mcp_<server>_<tool>`:

```json
{
  "servers": {
    "filesystem": {
      "command": "npx -y @modelcontextprotocol/server-filesystem /home/me/projects",
      "transport": "stdio",
      "enabled": true,
      "permission_level": "write"
    }
  }
}
```

The LLM then calls the server's tools directly, e.g. `mcp_filesystem_read_file(path=...)`.
Discovery runs in parallel with a per-server timeout; a slow or misconfigured server is
skipped and never blocks startup. The whole registration step is gated by the
`mcp_native_tools_enabled` config key (default `true`), the manifest is hot-reloadable,
and servers can also be managed in the Web UI under Settings > Advanced > MCP.
Full details (transports, permission levels, per-tool overrides):
[docs/agents/MCP_INTEGRATION.md](../../docs/agents/MCP_INTEGRATION.md).

### Option 2: Raw `mcp_call` Tool (Low-Level Fallback)

VAF also ships a generic `mcp_call` tool (`vaf/tools/mcp_client.py`) for a lane that
sees one tool name only (the coding agent) and for a remote server without a login.
It names a REGISTERED server; it never starts a command the model wrote, for any
account:

```python
# mcp_call(
#   server="filesystem",            # the server's name in mcp_servers.json
#   tool_name="read_file",
#   arguments={"path": "/path/to/file.txt"}
# )
```

Both paths coexist: registered `mcp_<server>_<tool>` tools are the day-to-day
convenience path, `mcp_call` is the low-level raw path to the same servers.

### Using Your Own MCP Server

If you have your own MCP server (Node.js, Go, Rust, Python, ...), register it in
`mcp_servers.json` like any other server:

```json
{
  "servers": {
    "my_server": {
      "command": "python /home/me/servers/my_mcp_server.py",
      "transport": "stdio",
      "enabled": true
    }
  }
}
```

Write the full path: VAF starts local servers in a folder of its own.
Its tools appear as `mcp_my_server_<tool>` after the next startup or manifest reload.
To test it before that, use the test button in the Settings editor, or call it from
code of your own, which may start a command it chose itself:

```python
from vaf.tools.mcp_client import get_mcp_client
get_mcp_client().call_stdio("python /home/me/servers/my_mcp_server.py", "my_custom_tool",
                            {"param1": "value1"})
```

### MCP Server Examples

**GitHub MCP Server (registered):**

```json
{
  "servers": {
    "github": {
      "command": "npx -y @modelcontextprotocol/server-github",
      "transport": "stdio",
      "enabled": true,
      "env": { "GITHUB_TOKEN": "..." }
    }
  }
}
```

This registers tools such as `mcp_github_search_repositories`.

### MCP vs. Native VAF Tools

| Aspect | Native VAF Tool | MCP Tool |
|--------|----------------|----------|
| **Performance** | <1ms (in-process) | 5-50ms (IPC/Network) |
| **Development** | Very simple (Python) | More complex (JSON-RPC) |
| **Language** | Python only | Any language |
| **Isolation** | Low | High (separate process) |
| **Reusability** | VAF only | Any MCP system |

**Recommendation:**
- **Native VAF Tools** for core functionality (fast, simple)
- **MCP Tools** for external integrations (GitHub, APIs, etc.)

---

## Tool Examples

### Example 1: Web Search Tool

```python
# vaf/tools/search.py (simplified)
from vaf.tools.base import BaseTool
import requests

class WebSearchTool(BaseTool):
    name = "web_search"
    description = "Searches the internet"
    
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "max_results": {"type": "integer", "default": 5}
        },
        "required": ["query"]
    }
    
    def run(self, **kwargs) -> str:
        query = kwargs.get("query")
        # Search logic here
        return f"Search results for: {query}"
```

### Example 2: File System Tool

```python
# vaf/tools/filesystem.py (simplified)
from vaf.tools.base import BaseTool
from pathlib import Path

class ReadFileTool(BaseTool):
    name = "read_file"
    description = "Reads a file"
    coder_only = True  # Only for Coder Sub-Agent
    
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string"}
        },
        "required": ["path"]
    }
    
    def run(self, **kwargs) -> str:
        path = kwargs.get("path")
        file = Path(path)
        if file.exists():
            return file.read_text()
        return f"Error: File not found: {path}"
```

---

## Best Practices

### 1. Tool Names

- **Clear and descriptive**: `web_search`, not `ws`
- **Lowercase with underscores**: `read_file`, not `ReadFile`
- **No abbreviations**: `coding_agent`, not `ca`

### 2. Descriptions

- **Precise**: Explain exactly what the tool does
- **Context**: Mention important limitations
- **Examples**: Provide examples if helpful

```python
# GOOD
description = "Searches the internet for current information. Supports deep search for detailed page analysis."

# BAD
description = "Searches stuff"
```

### 3. Parameter Schema

- **Complete**: Define all parameters with types
- **Descriptions**: Every parameter needs a description
- **Defaults**: Use defaults where appropriate

```python
parameters = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "Search query (e.g., 'Python AI Framework')"
        },
        "max_results": {
            "type": "integer",
            "description": "Maximum number of results (1-20)",
            "default": 5
        }
    },
    "required": ["query"]
}
```

### 4. Error Handling

- **Always return strings**: Even on errors
- **Clear error messages**: Explain what went wrong
- **Don't throw exceptions**: Catch all exceptions

```python
def run(self, **kwargs) -> str:
    try:
        # Tool logic
        return result
    except FileNotFoundError:
        return "Error: File not found"
    except Exception as e:
        return f"Error: {e}"
```

### 5. coder_only Flag

Use `coder_only = True` for:
- **File Operations**: `read_file`, `write_file`, `list_files`
- **Shell Commands**: `bash`, `python_exec`
- **Code-specific Tools**: `codesearch`

**Why?** These tools are too "low-level" for the Main Agent and are better used by Sub-Agents (e.g., `coding_agent`).

### 6. Performance

- **Fast**: Tools should take <100ms (if possible)
- **Caching**: Cache expensive operations
- **Async**: For I/O-intensive tools, use async if needed

### 7. Testing

```python
# Test your tool:
tool = MyTool()
result = tool.run(input="test")
assert "Result" in result
```

---

## Advanced Features

### Sub-Agent Filtering

Tools can be available only to specific sub-agents:

```python
class MyTool(BaseTool):
    coder_only = True  # Only available to coding_agent
    # Or: Automatically excluded if name in MAIN_AGENT_EXCLUDED_TOOLS
```

### Workflow Integration

Tools can be used in workflows:

```python
# workflow_steps:
{
    "tool": "my_tool",
    "input": "{variable}",
    "output": "result_variable"
}
```

### Trust System

VAF has a trust system for unsafe operations:

```python
from vaf.core.trust import is_trusted_dir, mark_trusted_dir

if not is_trusted_dir(Path.cwd()):
    return "Error: Directory not trusted"
```

---

## Shipping a tool as a pip package (complete example)

A third-party package can add tools to VAF without touching its source, via the
`vaf.tools` entry-point group. Any installed package that declares this group is
discovered at agent startup (a broken package is logged and skipped - it never breaks
startup). This is the same mechanism summarised in
[docs/EMBEDDING.md](../../docs/EMBEDDING.md); here is a full, copy-pasteable package.

### Directory layout

```
vaf-weather/
├── pyproject.toml
├── src/
│   └── vaf_weather/
│       ├── __init__.py
│       └── tools.py
└── tests/
    └── test_weather.py
```

### pyproject.toml

```toml
[build-system]
requires = ["setuptools>=61"]
build-backend = "setuptools.build_meta"

[project]
name = "vaf-weather"
version = "0.1.0"
dependencies = []          # add "requests" etc. if your tool needs them
# Do NOT depend on "vaf" here - the host app already provides it.

[project.entry-points."vaf.tools"]
get_weather = "vaf_weather.tools:WeatherTool"

[tool.setuptools.packages.find]
where = ["src"]
```

The entry-point name (`get_weather`) is a label; what matters is that the value resolves
to a `BaseTool` subclass. Declare several tools in the group if you ship more than one.

### src/vaf_weather/__init__.py

```python
from vaf_weather.tools import WeatherTool

__all__ = ["WeatherTool"]
```

### src/vaf_weather/tools.py

```python
from vaf.tools.base import BaseTool


class WeatherTool(BaseTool):
    name = "get_weather"
    description = "Return the current weather for a city."

    permission_level = "read"        # read | write | dangerous | system
    side_effect_class = "none"       # none | reversible | irreversible
    category = "web"                 # bundle it appears under in tool lists
    input_examples = [{"city": "Berlin"}]

    parameters = {
        "type": "object",
        "properties": {"city": {"type": "string", "description": "City name"}},
        "required": ["city"],
    }

    def run(self, **kwargs) -> str:
        city = (kwargs.get("city") or "").strip()
        if not city:
            return "Error: 'city' is required."
        self.log(f"[WEATHER] looking up {city}")
        # ... call your weather API here ...
        return f"It is sunny in {city}, 22°C."
```

`run()` always returns a **string** - never raise; return an `"Error: ..."` string on
failure so the agent can react.

`self.log(message)` writes one line to `tools_<date>.log` in the VAF log directory, with
your tool's name and the current session id filled in. Use it instead of
`logging.getLogger` or an import from `vaf.core.log_helper`: it follows `VAF_LOG_DIR` and
the `debug_logs_enabled` switch, the garbage collector cleans up after it, and it never
raises. Group your lines with a `[PREFIX]`, as the other log families do. The caller's
identity is not added for you - a tool instance is shared by every user of an agent, so
nothing identity-shaped may live on `self`; declare `identity_kwargs` and put it in the
message yourself if you need it.

### tests/test_weather.py

A tool is just a class, so you can unit-test it in isolation without running the agent:

```python
from vaf_weather.tools import WeatherTool


def test_returns_weather_for_a_city():
    out = WeatherTool().run(city="Berlin")
    assert isinstance(out, str)
    assert "Berlin" in out


def test_missing_city_is_a_string_error():
    out = WeatherTool().run()           # no args
    assert out.startswith("Error:")     # never raises
```

```bash
pip install -e .        # install the package (editable) into the same env as VAF
pytest                  # run the tool's own tests
```

### Verify discovery

After `pip install`, start VAF and confirm the tool is loaded - e.g. the model can call
`list_tools` / `search_tools` and see `get_weather`, or check programmatically that it
landed in the agent's tool registry:

```python
from vaf import Agent
assert "get_weather" in Agent().core.tools
```

---

## Additional Resources

- **BaseTool Documentation**: `vaf/tools/base.py`
- **Tool Examples**: See other tools in this directory
- **MCP Specification**: https://modelcontextprotocol.io
- **VAF Documentation**: `docs/agents/TOOL_ROUTER_ARCHITECTURE.md`

---

## FAQ

**Q: Why isn't my tool being recognized?**
A: Make sure:
- The file is in one of the discovery lanes: `vaf/tools/` (in-tree), the
  `custom_tools/` folder of the VAF data directory with a `manifest.json` entry
  (user-uploaded tools), or a pip package exposing a `vaf.tools` entry point
- The class inherits from `BaseTool`
- `name` and `description` are defined
- `run()` is implemented

**Q: Can I organize tools in subdirectories?**
A: Not inside the package: in-tree tools must be directly in `vaf/tools/`. Tools do
not have to live in the repo at all, though. For a local tool that survives VAF
updates, put it in the `custom_tools/` folder of the VAF data directory (e.g.
`~/.local/share/vaf/custom_tools/` on Linux) with a `manifest.json` entry - normally
created by uploading the tool in the Web UI, or by the agent's `create_agent_tool`. The
agent's file tools (`write_file`, `edit_file`, `move_file`) cannot write that folder: VAF
runs what is in it, so only those two writers put tools there. For distribution, ship it as a pip
package via the `vaf.tools` entry-point group (see "Shipping a tool as a pip package"
above). Use in-tree `vaf/tools/*.py` when contributing a tool to VAF itself.

**Q: How do I test my tool?**
A: Restart VAF and ask the LLM if it sees the tool. Or test directly:
```python
from vaf.tools.my_tool import MyTool
tool = MyTool()
print(tool.run(input="test"))
```

**Q: MCP vs. Native Tool - which to choose?**
A: 
- **Native**: For VAF-specific, performance-critical tools
- **MCP**: For external integrations, tools in other languages

---

*Last updated: 2026*

