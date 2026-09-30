import queue
import threading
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
