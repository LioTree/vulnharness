import queue
import threading
import time
import unittest
from unittest.mock import patch

from cli.adapters.jsonrpc import RpcError
from cli.adapters.pi_acp import serve


class PiCancelTest(unittest.TestCase):
    def test_cancel_is_processed_before_prompt_finishes(self):
        messages = queue.Queue()
        responses = queue.Queue()
        started = threading.Event()
        cancelled = threading.Event()

        class Client:
            def __init__(self, *args):
                pass
            def read(self):
                item = messages.get(timeout=3)
                if item is None:
                    raise RpcError("closed")
                return item
            def send(self, item):
                responses.put(item)
            def notify(self, *args):
                pass

        class Agent:
            session_id = "session"
            main = {"id": "grok-oauth/grok-4.6"}
            effort = "low"
            def start(self, **kwargs):
                pass
            def begin_prompt(self):
                pass
            def prompt(self, text, emit):
                started.set()
                if not cancelled.wait(2):
                    raise RpcError("cancel was never processed")
                return "cancelled"
            def cancel(self):
                cancelled.set()
            def close(self):
                pass

        with patch("cli.adapters.pi_acp.NdjsonRpc", Client), patch("cli.adapters.pi_acp.PiAcp", Agent):
            worker = threading.Thread(target=serve)
            worker.start()
            messages.put({"id": 1, "method": "session/new", "params": {"mcpServers": []}})
            self.assertEqual(responses.get(timeout=2)["id"], 1)
            messages.put({"id": 2, "method": "session/prompt", "params": {"sessionId": "session", "prompt": [{"text": "wait"}]}})
            self.assertTrue(started.wait(2))
            messages.put({"method": "session/cancel", "params": {"sessionId": "session"}})
            response = responses.get(timeout=2)
            self.assertEqual(response["result"]["stopReason"], "cancelled")
            messages.put(None)
            worker.join(timeout=2)
            self.assertFalse(worker.is_alive())

    def test_cancel_before_prompt_is_queued_does_not_abort_or_leak(self):
        messages = queue.Queue()
        responses = queue.Queue()
        entered = threading.Event()
        release = threading.Event()
        commands = []
        agents = {}

        class Rpc:
            def __init__(self):
                self.events = queue.Queue()
            def command(self, payload):
                commands.append(payload["type"])
                if payload["type"] == "prompt":
                    self.events.put({"type": "agent_end"})
                return {"success": True}
            def read(self):
                return self.events.get(timeout=2)

        from cli.adapters.pi_acp import PiAcp

        class Agent(PiAcp):
            def __init__(self):
                self.rpc = Rpc()
                self.session_id = "session"
                self.main = {"id": "grok-oauth/grok-4.6"}
                self.effort = "low"
                self.cancelled = threading.Event()
                self._turn = threading.Lock()
                self._prompt_queued = False
                agents["agent"] = self
            def start(self, **kwargs):
                pass
            def close(self):
                pass
            def prompt(self, text, emit):
                entered.set()
                if not release.wait(2):
                    raise RpcError("worker was not released")
                return super().prompt(text, emit)

        class Client:
            def __init__(self, *args):
                pass
            def read(self):
                item = messages.get(timeout=3)
                if item is None:
                    raise RpcError("closed")
                return item
            def send(self, item):
                responses.put(item)
            def notify(self, *args):
                pass

        with patch("cli.adapters.pi_acp.NdjsonRpc", Client), patch("cli.adapters.pi_acp.PiAcp", Agent):
            worker = threading.Thread(target=serve)
            worker.start()
            messages.put({"id": 1, "method": "session/new", "params": {"mcpServers": []}})
            self.assertEqual(responses.get(timeout=2)["id"], 1)
            messages.put({"id": 2, "method": "session/prompt", "params": {"sessionId": "session", "prompt": [{"text": "now"}]}})
            self.assertTrue(entered.wait(2))
            messages.put({"method": "session/cancel", "params": {"sessionId": "session"}})
            deadline = time.time() + 2
            while not agents["agent"].cancelled.is_set() and time.time() < deadline:
                time.sleep(0.01)
            self.assertTrue(agents["agent"].cancelled.is_set())
            self.assertEqual(commands, [])
            release.set()
            cancelled = responses.get(timeout=2)
            self.assertEqual(cancelled["result"]["stopReason"], "cancelled")
            self.assertEqual(commands, [])
            entered.clear()
            messages.put({"id": 3, "method": "session/prompt", "params": {"sessionId": "session", "prompt": [{"text": "next"}]}})
            followed = responses.get(timeout=2)
            self.assertEqual(followed["result"]["stopReason"], "end_turn")
            self.assertEqual(commands, ["prompt"])
            messages.put(None)
            worker.join(timeout=2)
            self.assertFalse(worker.is_alive())
