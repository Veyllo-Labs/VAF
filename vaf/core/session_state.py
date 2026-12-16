# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""
VAF Session State Management - Dynamic Runtime State Persistence

Provides infrastructure for persisting and restoring contextual runtime state
including tool activity, variables, preferences, and intermediate results.

This allows sessions to be resumed seamlessly with full context restoration.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field, asdict
from typing import Dict, Any, List, Optional, Callable
from datetime import datetime
import copy
import logging
import json

log = logging.getLogger(__name__)


def _error_text(exc: BaseException) -> str:
    """An exception as log text that cannot raise: its ``str()``, or its type name when that
    fails. The registry logs a provider's errors in the middle of loops that must reach
    every provider, and a handler may format the message on the spot and raise there."""
    try:
        return str(exc)
    except Exception:
        return type(exc).__name__


# ═══════════════════════════════════════════════════════════════════════════════
# STATE PROVIDER INTERFACE
# ═══════════════════════════════════════════════════════════════════════════════

class StateProvider(ABC):
    """
    Abstract base class for tool-specific state providers.
    
    Tools implement this interface to expose their runtime state for persistence.
    The state must be serializable to JSON.

    THE CONTRACT, which the per-conversation guarantee rests on: ``get_state`` returns
    plain, deterministic, comparable data (the same state gives the same answer: no
    timestamps, counters or objects that compare by identity), and ``restore_state``
    replaces the whole state and raises when it fails. For a provider that keeps it, no
    saved chat ever receives another conversation's state (``StateRegistry.reset_providers``).
    NAMED BOUNDARY: a provider that breaks it is held back from saves wherever the registry
    can detect the breach (a restore that raises, a state that does not compare equal
    after a reset or after the restore that would release it); beyond that it is outside
    the guarantee.
    
    Example:
        class MyToolStateProvider(StateProvider):
            def __init__(self, tool):
                self.tool = tool
            
            @property
            def state_version(self) -> str:
                return "1.0"
            
            def get_state(self) -> Dict[str, Any]:
                return {"variables": self.tool.variables}
            
            def restore_state(self, state: Dict[str, Any]) -> None:
                self.tool.variables = state.get("variables", {})
    """
    
    @abstractmethod
    def get_state(self) -> Dict[str, Any]:
        """
        Capture current runtime state as a serializable dictionary.

        Must return the same plain, comparable data for the same state: no timestamps,
        counters or objects that compare by identity. After a restore the registry compares
        this with the state it restored (``StateRegistry._holds``); a provider whose answer
        differs, or cannot be compared, is held back and its state is not saved.

        Returns:
            Dictionary containing the current state. Must be JSON-serializable.
        """
        pass
    
    @abstractmethod
    def restore_state(self, state: Dict[str, Any]) -> None:
        """
        Restore runtime state from a previously captured state dictionary.

        Must REPLACE the whole state, not merge into it, and must raise when it fails
        rather than log and go on: a switch to another conversation restores the state the
        provider had when it was registered (``StateRegistry.reset_providers``), and a merge
        or a swallowed failure would leave the previous conversation's state live. The
        registry checks the result against that state and holds a provider whose restore
        did not reproduce it back from every save.

        Args:
            state: Dictionary containing serialized state to restore
        """
        pass
    
    @property
    @abstractmethod
    def state_version(self) -> str:
        """
        Version string for this state provider.
        
        Used for backward compatibility when state schema changes.
        Format: "major.minor" (e.g., "1.0", "1.1", "2.0")
        
        Returns:
            Version string
        """
        pass
    
    def validate_state(self, state: Dict[str, Any]) -> bool:
        """
        Optional validation of state before restoration.
        
        Override to add custom validation logic.
        
        Args:
            state: State dictionary to validate
            
        Returns:
            True if state is valid, False otherwise
        """
        return True
    
    def migrate_state(self, state: Dict[str, Any], from_version: str) -> Dict[str, Any]:
        """
        Optional migration of state from older versions.
        
        Override to handle state schema changes across versions.
        
        Args:
            state: State dictionary in old format
            from_version: Version string of the old state
            
        Returns:
            Migrated state dictionary
        """
        return state


# ═══════════════════════════════════════════════════════════════════════════════
# STATE SNAPSHOT
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class StateSnapshot:
    """
    Versioned snapshot of runtime state from all providers.
    
    This is what gets serialized and stored with sessions.
    """
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())
    schema_version: str = "1.0"  # Overall state format version
    providers: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to serializable dictionary."""
        return {
            "timestamp": self.timestamp,
            "schema_version": self.schema_version,
            "providers": self.providers
        }
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "StateSnapshot":
        """Create from dictionary."""
        return cls(
            timestamp=data.get("timestamp", datetime.now().isoformat()),
            schema_version=data.get("schema_version", "1.0"),
            providers=data.get("providers", {})
        )


# ═══════════════════════════════════════════════════════════════════════════════
# STATE REGISTRY
# ═══════════════════════════════════════════════════════════════════════════════

class StateRegistry:
    """
    Central registry for all state providers in the system.
    
    Coordinates state collection and restoration across multiple providers.
    Supports event listeners for real-time state updates.
    """
    
    def __init__(self):
        self._providers: Dict[str, StateProvider] = {}
        self._listeners: List[Callable[[str, Dict[str, Any]], None]] = []
        self._enabled = True
        # Each provider's state when it was registered: what a fresh conversation starts
        # from (reset_providers). A provider without one is held back from capture after a
        # reset until a chat's own state restores it (_unreset).
        self._baselines: Dict[str, Dict[str, Any]] = {}
        self._unreset: set = set()
    
    def register(self, name: str, provider: StateProvider) -> None:
        """
        Register a state provider.
        
        Args:
            name: Unique name for this provider (e.g., "sandbox", "context")
            provider: StateProvider implementation
        """
        if name in self._providers:
            log.warning(f"State provider '{name}' is already registered. Replacing.")
        
        self._providers[name] = provider
        self._unreset.discard(name)
        try:
            self._baselines[name] = copy.deepcopy(provider.get_state())
        except Exception as e:
            self._baselines.pop(name, None)
            # Held back from saves after every reset until a chat's own state is restored.
            log.warning("No baseline state for provider '%s'; it is held back from saves "
                        "after every reset: %s", name, _error_text(e))
        log.debug(f"Registered state provider: {name} (version {provider.state_version})")
    
    def unregister(self, name: str) -> None:
        """
        Unregister a state provider.
        
        Args:
            name: Name of provider to remove
        """
        if name in self._providers:
            del self._providers[name]
            self._baselines.pop(name, None)
            self._unreset.discard(name)
            log.debug(f"Unregistered state provider: {name}")
    
    def get_provider(self, name: str) -> Optional[StateProvider]:
        """
        Get a specific state provider by name.
        
        Args:
            name: Provider name
            
        Returns:
            StateProvider instance or None if not found
        """
        return self._providers.get(name)
    
    def list_providers(self) -> List[str]:
        """
        Get list of all registered provider names.
        
        Returns:
            List of provider names
        """
        return list(self._providers.keys())
    
    def capture_snapshot(self) -> StateSnapshot:
        """
        Capture state from all registered providers.
        
        Returns:
            StateSnapshot containing all provider states
        """
        if not self._enabled:
            return StateSnapshot()
        
        snapshot = StateSnapshot()
        
        for name, provider in self._providers.items():
            if name in self._unreset:
                # Still holds the previous conversation's state (reset_providers).
                continue
            try:
                state = provider.get_state()
                snapshot.providers[name] = {
                    "version": provider.state_version,
                    "state": state,
                    "captured_at": datetime.now().isoformat()
                }
                log.debug(f"Captured state from provider: {name}")
            except Exception as e:
                log.error("Failed to capture state from provider '%s': %s", name, _error_text(e))
                # Continue with other providers
        
        return snapshot
    
    def restore_snapshot(self, snapshot: StateSnapshot) -> None:
        """
        Restore state to all registered providers.
        
        Args:
            snapshot: StateSnapshot to restore
        """
        if not self._enabled:
            return
        
        for name, provider_data in snapshot.providers.items():
            provider = self._providers.get(name)
            
            if not provider:
                log.warning(f"No provider registered for '{name}'. Skipping restoration.")
                continue
            
            try:
                state = provider_data.get("state", {})
                stored_version = provider_data.get("version", "1.0")
                current_version = provider.state_version
                
                # Handle version migration if needed
                if stored_version != current_version:
                    log.info(f"Migrating state for '{name}' from v{stored_version} to v{current_version}")
                    state = provider.migrate_state(state, stored_version)
                
                # Validate state
                if not provider.validate_state(state):
                    log.error(f"State validation failed for provider '{name}'. Skipping restoration.")
                    continue
                
                # Restore a copy, then compare with the untouched state: a restore that
                # edits its argument must not make the compare agree with itself.
                provider.restore_state(copy.deepcopy(state))
                if name in self._unreset and self._holds(name, provider, state):
                    # A held-back provider is released only once it holds this chat's
                    # own state: a merging or swallowing restore keeps the previous one.
                    self._unreset.discard(name)
                log.debug(f"Restored state to provider: {name}")
                
                # Notify listeners
                self._notify_listeners(name, state)
                
            except Exception as e:
                # Text that cannot raise: a message whose str() raises must not escape here.
                log.error("Failed to restore state to provider '%s': %s", name, _error_text(e))
                # Continue with other providers
    
    def reset_providers(self, keep=()) -> None:
        """Start every provider but those in ``keep`` from its state at registration.

        One agent serves conversation after conversation (a runner worker, a terminal
        switch, the facade's ``load_session_context`` and ``new_session``), and a provider's
        state belongs to the conversation it was registered in: kept across a switch, it is
        read in the next chat and captured into that chat's file by the next save. The
        session loader calls this before it restores the target chat's own snapshot, which
        then puts back what that chat saved.

        The reset is checked, not trusted: after ``restore_state(baseline)`` the provider's
        ``get_state()`` must equal the baseline (``_holds``). A provider whose baseline could
        not be taken, whose restore raises, whose restore did not reproduce it (it merged
        into the old state, or caught its own failure) or whose state cannot be compared is
        HELD BACK: left out of every capture until a restore (``restore_snapshot``,
        ``update_provider_state``) provably gives it a state of its own; there the compare
        only decides whether a held-back provider is released, and a provider that is not
        held back is restored as before. Every provider is held back before the first is
        touched, so whatever stops the loop leaves none released with the old state. So a
        save never captures the previous chat's state of a provider that keeps the
        ``StateProvider`` contract. It does capture what is not checked: the ``context``
        provider (reset in place by its context manager) and whatever a provider writes
        itself during the new chat.

        NAMED BOUNDARY: holding back protects the saved files only. A held-back provider
        keeps its live state across the switch, so the tool reads the previous chat's state
        in the next chat until a chat's own snapshot is restored into it; the registry
        cannot clear a state the provider will not replace. A provider registered after the
        conversation began has that conversation's state as its baseline: register before
        the first chat (vaf/core/state_providers/README.md); that is the one case in which
        a file can receive another conversation's state.
        """
        providers = [(n, p) for n, p in self._providers.items() if n not in keep]
        # Every one held back BEFORE any is touched, and released only by a reset that
        # provably worked: whatever stops this loop, no provider it did not reach is left
        # released with the previous conversation's state.
        self._unreset.update(n for n, _ in providers)
        for name, provider in providers:
            try:
                if name not in self._baselines:
                    continue
                baseline = self._baselines[name]
                provider.restore_state(copy.deepcopy(baseline))
                if self._holds(name, provider, baseline):
                    self._unreset.discard(name)
            except Exception as e:
                # Text that cannot raise: a message whose str() raises must not escape here.
                log.error("Failed to reset state provider '%s': %s", name, _error_text(e))

    @staticmethod
    def _holds(name: str, provider: StateProvider, state: Dict[str, Any]) -> bool:
        """Does ``provider`` now report exactly ``state``? The check behind every release of
        a held-back provider. The comparison and its truth value are both taken here, so a
        state whose ``==`` raises or answers with something that is not a plain bool (an
        array, a frame) counts as "no", never as an error that escapes the caller's loop."""
        try:
            same = bool(provider.get_state() == state)
        except Exception as e:
            log.warning("State provider '%s' could not be compared after a restore and "
                        "is held back from saves: %s", name, _error_text(e))
            return False
        if not same:
            log.warning("State provider '%s' does not report the state it was restored "
                        "to (its restore merged, or failed without raising, or its state is "
                        "not plain comparable data) and is held back from saves", name)
        return same

    def update_provider_state(self, name: str, state: Dict[str, Any]) -> None:
        """
        Update state for a specific provider and notify listeners.
        
        Args:
            name: Provider name
            state: New state to apply
        """
        if not self._enabled:
            return
        
        provider = self._providers.get(name)
        if not provider:
            log.warning(f"No provider registered for '{name}'")
            return
        
        try:
            # A copy, compared below with the untouched state (as in restore_snapshot).
            provider.restore_state(copy.deepcopy(state))
        except Exception as e:
            # A held-back provider stays held back: it still holds another state.
            log.error("Failed to update state for provider '%s': %s", name, _error_text(e))
            return
        # As in restore_snapshot: released only once it provably holds the state given.
        if name in self._unreset and self._holds(name, provider, state):
            self._unreset.discard(name)
        self._notify_listeners(name, state)
    
    def add_listener(self, callback: Callable[[str, Dict[str, Any]], None]) -> None:
        """
        Add a listener for state updates.
        
        Listeners are called when provider state changes.
        
        Args:
            callback: Function called with (provider_name, state) on updates
        """
        self._listeners.append(callback)
    
    def remove_listener(self, callback: Callable[[str, Dict[str, Any]], None]) -> None:
        """
        Remove a state update listener.
        
        Args:
            callback: Listener to remove
        """
        if callback in self._listeners:
            self._listeners.remove(callback)
    
    def _notify_listeners(self, provider_name: str, state: Dict[str, Any]) -> None:
        """Notify all listeners of a state update."""
        for listener in self._listeners:
            try:
                listener(provider_name, state)
            except Exception as e:
                log.error("Error in state listener: %s", _error_text(e))
    
    def enable(self) -> None:
        """Enable state capture and restoration."""
        self._enabled = True
    
    def disable(self) -> None:
        """Disable state capture and restoration."""
        self._enabled = False
    
    def is_enabled(self) -> bool:
        """Check if state management is enabled."""
        return self._enabled
    
    def clear(self) -> None:
        """Clear all registered providers."""
        self._providers.clear()
        self._baselines.clear()
        self._unreset.clear()
        log.debug("Cleared all state providers")


# ═══════════════════════════════════════════════════════════════════════════════
# SERIALIZATION UTILITIES
# ═══════════════════════════════════════════════════════════════════════════════

class StateSerializer:
    """
    Utilities for serializing and deserializing state snapshots.
    
    Handles edge cases like non-serializable objects gracefully.
    """
    
    @staticmethod
    def serialize(snapshot: StateSnapshot) -> str:
        """
        Serialize state snapshot to JSON string.
        
        Args:
            snapshot: StateSnapshot to serialize
            
        Returns:
            JSON string
        """
        try:
            return json.dumps(snapshot.to_dict(), indent=2, ensure_ascii=False, default=str)
        except Exception as e:
            log.error("Failed to serialize state snapshot: %s", _error_text(e))
            # Return minimal snapshot on error
            return json.dumps({"timestamp": snapshot.timestamp, "providers": {}})
    
    @staticmethod
    def deserialize(data: str) -> StateSnapshot:
        """
        Deserialize JSON string to state snapshot.
        
        Args:
            data: JSON string
            
        Returns:
            StateSnapshot instance
        """
        try:
            parsed = json.loads(data)
            return StateSnapshot.from_dict(parsed)
        except Exception as e:
            log.error("Failed to deserialize state snapshot: %s", _error_text(e))
            # Return empty snapshot on error
            return StateSnapshot()
    
    @staticmethod
    def sanitize_state(state: Dict[str, Any]) -> Dict[str, Any]:
        """
        Sanitize state dictionary to ensure JSON serializability.
        
        Converts non-serializable objects to string representations.
        
        Args:
            state: State dictionary to sanitize
            
        Returns:
            Sanitized state dictionary
        """
        def sanitize_value(val):
            if val is None or isinstance(val, (bool, int, float, str)):
                return val
            elif isinstance(val, dict):
                return {k: sanitize_value(v) for k, v in val.items()}
            elif isinstance(val, (list, tuple)):
                return [sanitize_value(item) for item in val]
            else:
                # Convert to string for non-serializable objects
                return str(val)
        
        return sanitize_value(state)
