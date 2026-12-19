# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A stand-in for the `vaf` command whose agent answers from a script. Test-only.

`examples/03_stream_json_subprocess.py` drives `vaf prompt --output-format stream-json` as
a subprocess. tests/test_examples_offline.py runs that example UNCHANGED and turns its
argv `["vaf", ...]` into `[sys.executable, <this file>, ...]`. This file then runs the real
command line (`vaf.main.main`, the console script's entry point): the typer parsing,
`prompt_once`, the local-admin identity binding and the NDJSON emitter. The one difference
is the model: the CLI module's `Agent` name is bound to `CoreAgent` with a
`vaf.ScriptedBackend`, so the turn needs no key, reaches no network and books nothing.

Named boundary: the `vaf` command itself has no offline switch, no flag and no environment
variable that selects a scripted model. Its one subprocess consumer is example 03, and a
per-run switch on an installed product command would be a way to make an installation
answer canned text. The scripted route exists only here, in the test tree, by rebinding a
module global of `vaf/cli/cmd/run.py`; if that module stops calling `Agent(...)` by that
name, the example 03 test fails loudly instead of quietly asking a real model.
"""
import functools
import os
import sys

# A stand-in must never install anything: the source-checkout dependency check of
# vaf.main can offer to run pip.
os.environ["VAF_SKIP_DEP_CHECK"] = "1"

import vaf  # noqa: E402
import vaf.cli.cmd.run as cli_run  # noqa: E402
import vaf.main  # noqa: E402

SB = vaf.ScriptedBackend
ANSWER = "An agent framework is a library that runs a language model in a loop with tools."


def main() -> None:
    backend = SB([SB.tool_call("utc_time", {}, text="Let me check. "), ANSWER])
    if not isinstance(getattr(cli_run, "Agent", None), type):
        raise SystemExit("vaf/cli/cmd/run.py no longer builds its agent through the name "
                         "`Agent`; the scripted stand-in cannot reach it")
    cli_run.Agent = functools.partial(vaf.CoreAgent, backend=backend)
    sys.argv = ["vaf", *sys.argv[1:]]
    vaf.main.main()


if __name__ == "__main__":
    main()
