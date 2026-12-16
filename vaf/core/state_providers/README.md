# VAF State Providers

This directory contains `StateProvider` implementations used for VAF session-state persistence. Each provider captures the runtime state of a particular subsystem so that it can be restored when a session is resumed.

## Key Modules

- **context_state.py**: Persists and restores the `ContextManager`'s intent (goals, constraints, keywords) and state tracking (files, errors, decisions), along with its token limits and trigger threshold.
- **sandbox_state.py**: Persists the Python sandbox state, including serializable global variables, import statements, execution history, and the working directory.
- **tool_activity_state.py**: Tracks active and recent tool executions (currently running tools, recent history, and usage statistics) for session resumption.

## Usage

State providers are registered into the agent's own `StateRegistry` (created once in `Agent.__init__`), for example:

```python
self.state_registry.register('context', ContextStateProvider(self.context_manager))
```

The `StateRegistry` is wired into the `SessionManager`, which captures a snapshot of every registered provider when a session is saved and restores it when the session is resumed.

A provider's state belongs to one conversation. The registry keeps each provider's state from the moment it was registered as its baseline, and `StateRegistry.reset_providers` puts every provider but `context` back to it whenever the agent starts another conversation (`Agent._reset_chat_state`: a switch to another chat, `init_chat`, a failed load); the session load then restores the target chat's own snapshot. `restore_state` must replace the whole state and raise when it fails, and `get_state` must return the same plain, comparable data for the same state (no timestamps, counters or objects that compare by identity). The reset is checked (`StateRegistry._holds`): a provider whose baseline cannot be taken, whose restore raises, or whose `get_state()` afterwards differs from the baseline or cannot be compared (a merging restore, a swallowed failure, unstable data) is held back with a warning, left out of every capture. A later restore of a chat's own state (`restore_snapshot`, `update_provider_state`) releases it only when `get_state()` then equals that state; for a provider that is not held back, those restores are not checked. Every provider is held back before the first is reset, so one provider's failure never leaves another released with the old state. So no file receives another conversation's state, for every provider that keeps the contract above, with the one exception named below. Held back protects the files only: the provider keeps its live state across the switch.

NAMED BOUNDARY: the guarantee covers providers that keep the contract (`get_state` returns plain, deterministic, comparable data; `restore_state` replaces the whole state and raises on failure). A provider that breaks it is held back wherever the registry can detect the breach, and beyond that is outside the guarantee.

NAMED BOUNDARY: register before the first chat. The baseline is the state at registration, so a provider registered after a conversation began takes that conversation's state as its baseline, every reset puts it back, and the next chat's file receives it. VAF's own registrations (the context provider and the tools' providers in `Agent.__init__`, the facade's `add_tool` providers at engine build) all happen before the first session load.

## Development

When adding a new state-persistence provider:
1. Create a new provider file in this directory.
2. Implement the `StateProvider` interface (`get_state`, `restore_state`, `state_version`).
3. Register the provider into the agent's `StateRegistry`.
