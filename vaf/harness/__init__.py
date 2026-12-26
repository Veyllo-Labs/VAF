# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""VAF's own product, built on the framework (Layer 3 in docs/ARCHITECTURE.md).

The web and desktop layer of the VAF app, apart from the engine in ``vaf.core``:

- ``web_server``: the FastAPI app, its WebSocket endpoint and the HTTP routes that are not in
  ``vaf.api``.
- ``web_interface``: the event port's web listener; it turns the engine's events into the
  frames the browsers receive.
- ``live_view``: the live record of what a chat is doing right now, for a browser that was
  not watching it.
- ``ui_bundle``: the web interface, served by the web server from a folder of built files
  (VAF's own ``web/out`` or a folder of your own), and the one-shot build of ``web/out``.
- ``ui_try``: a VAF without a model for whoever builds a web interface (``vaf server ui try``),
  this package's web server and the engine's runner with a script for the model.
- ``desktop_window``: the native app window (pywebview).
- ``display_platform``: the Linux display-server choice for the desktop window.
- ``ws_client``: a program's connection to the running server's ``/ws``, the attached
  terminal app's (``vaf run`` while the service runs).

None of this is framework surface: a stranger builds their own product on ``vaf`` instead.
The engine never imports this package, nor ``vaf.tray`` or ``vaf.main``:
``tests/test_engine_upward_calls_ratchet.py``. Importing the package itself loads nothing;
each module is imported by its own name.
"""
