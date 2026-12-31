# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A WhatsApp Node that answers, for tests whose send waits for its answer.

Not a test module. `AnsweringNode` stands where a process's stdin does: it keeps what was written
and answers every command that carries a `req_id`, as `wa-bridge.js` does. `SendingQueue` stands
for the bridge's outgoing queue and runs the real sender loop over each item at once, in the
calling thread, so no thread has to be started and stopped.
"""
import io
import json
import queue

from vaf.api import whatsapp_bridge as wa


class AnsweringNode(io.StringIO):
    """`answer` is (success, error), or None for a Node that never answers."""

    def __init__(self, answer=(True, None)):
        super().__init__()
        self.answer = answer

    def write(self, line):
        done = super().write(line)
        req_id = json.loads(line).get("req_id")
        if req_id and self.answer is not None:
            wa._complete_send_request(req_id, *self.answer)
        return done

    def asked(self):
        return [json.loads(line) for line in self.getvalue().splitlines()]


class SendingQueue(queue.Queue):
    def __init__(self):
        super().__init__()
        self.taken = []

    def put(self, item, *args, **kwargs):
        if item is None:
            return
        self.taken.append(item)
        run = queue.Queue()
        run.put(item)
        run.put(None)
        wa._sender_loop(run)
