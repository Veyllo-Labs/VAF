# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A stand-in for the `vaf` command whose agent answers from a script. Test-only.

`examples/03_stream_json_subprocess.py` drives `vaf prompt --output-format stream-json` as
a subprocess. tests/test_examples_offline.py runs that example UNCHANGED and turns its
argv `["vaf", ...]` into `[sys.executable, <this file>, ...]`. This file then runs the real
command line (`vaf.main.main`, the console script's entry point): the typer parsing,
`prompt_once`, the local-admin identity binding and the NDJSON emitter. The one difference
is the model: `vaf.CoreAgent`, which the command line builds its agent with, is bound to a
`CoreAgent` with a `vaf.ScriptedBackend`, so the turn needs no key, reaches no network and books nothing.

Named boundary: the `vaf` command itself has no offline switch, no flag and no environment
variable that selects a scripted model. Its one subprocess consumer is example 03, and a
per-run switch on an installed product command would be a way to make an installation
answer canned text. The scripted route exists only here, in the test tree, by rebinding
the class the facade hands out (`vaf.framework.CoreAgent`, read at every access); if
`_make_cli_agent` stops asking the facade for it, this file refuses to start instead of
quietly asking a real model.
"""
import functools
import inspect
import os
import sys

# A stand-in must never install anything: the source-checkout dependency check of
# vaf.main can offer to run pip.
os.environ["VAF_SKIP_DEP_CHECK"] = "1"

import vaf  # noqa: E402
import vaf.cli.cmd.run as cli_run  # noqa: E402
import vaf.framework  # noqa: E402
import vaf.main  # noqa: E402

SB = vaf.ScriptedBackend
ANSWER = "An agent framework is a library that runs a language model in a loop with tools."


def main() -> None:
    # Only the one command this file stands in for. `vaf run` from a terminal would attach to a
    # running VAF service, whose agent is a real one.
    if sys.argv[1:2] != ["prompt"]:
        raise SystemExit("this stand-in answers `vaf prompt` only")
    backend = SB([SB.tool_call("utc_time", {}, text="Let me check. "), ANSWER])
    if "from vaf import CoreAgent" not in inspect.getsource(cli_run._make_cli_agent):
        raise SystemExit("vaf/cli/cmd/run.py no longer builds its agent through "
                         "`vaf.CoreAgent`; the scripted stand-in cannot reach it")
    vaf.framework.CoreAgent = functools.partial(vaf.CoreAgent, backend=backend)
    sys.argv = ["vaf", *sys.argv[1:]]
    vaf.main.main()


if __name__ == "__main__":
    main()
