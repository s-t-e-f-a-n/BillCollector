# -*- coding: utf-8 -*-
"""Unit tests for the versioned control-socket protocol (v3).

Covers the wire contract directly (real ControlServer + ControlClient pair,
no runner, no browser): the version handshake, reserved-action guard,
unknown-action and malformed-request handling, and dispatch of the v3
manual-session actions (clipboard / capture_start / status) plus the new
locator_test action to registered handlers. The handlers themselves are the
runner's business (test_bc_runner); here they are recording stand-ins that
prove the payload shape flows through the socket.
"""

import json
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector.control import (  # noqa: E402
    ControlClient, ControlError, ControlServer, PROTOCOL_VERSION,
)


class ProtocolBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sock_path = Path(self.tmp.name) / "control.sock"
        # Recording stand-ins for the runner's manual-session handlers: they
        # capture the args and return the payload the UI expects.
        self.calls = []

        def _record(field=None):
            def handler(**args):
                self.calls.append((field, args))
                return {}

            return handler

        self.handlers = {
            "clipboard": _record("clipboard"),
            "capture_start": lambda **args: self.calls.append(("capture", args))
            or {"capture": True},
            "status": lambda **args: {"downloads": 2, "capture": True},
            "locator_test": lambda **args: self.calls.append(("locator_test", args))
            or {"matches": 1, "visible": True},
        }
        self.server = ControlServer(self.sock_path, self.handlers)
        self.server.start()
        self._stop = False

    def tearDown(self):
        self._stop = True
        self.server.close()
        self.tmp.cleanup()

    def _serve(self, until=None, timeout=10):
        """Drive ``poll()`` until ``until()`` is true (or timeout)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._stop:
                break
            self.server.poll(0.05)
            if until is not None and until():
                return
        self.server.poll(0.05)


def _raw_request(sock_path, payload, timeout=5):
    """Send one raw JSON-line request and return the decoded response."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect(str(sock_path))
        sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
        return json.loads(buf.decode("utf-8"))
    finally:
        sock.close()


class ProtocolVersionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sock_path = Path(self.tmp.name) / "control.sock"
        self.server = ControlServer(self.sock_path, {})
        self.server.start()

    def tearDown(self):
        self.server.close()
        self.tmp.cleanup()

    def test_protocol_version_is_v4(self):
        self.assertEqual(PROTOCOL_VERSION, 4)

    def test_old_version_request_is_rejected(self):
        for old_v in (2, 3):
            holder = {}

            def send(v=old_v, out=holder):
                out["resp"] = _raw_request(
                    self.sock_path, {"v": v, "action": "resume", "args": {}})

            t = threading.Thread(target=send)
            t.start()
            deadline = time.time() + 10
            while "resp" not in holder and time.time() < deadline:
                self.server.poll(0.05)
            t.join(timeout=10)
            self.assertFalse(t.is_alive())
            self.assertFalse(holder["resp"]["ok"])
            self.assertIn("unsupported protocol version", holder["resp"]["error"])


class ReservedActionTests(unittest.TestCase):
    def test_resume_cancel_and_review_proposal_cannot_be_handlers(self):
        path = str(Path(tempfile.mkdtemp()) / "c.sock")
        try:
            with self.assertRaises(ValueError):
                ControlServer(path, {"resume": lambda: {}})
            with self.assertRaises(ValueError):
                ControlServer(path, {"cancel": lambda: {}})
            with self.assertRaises(ValueError):
                ControlServer(path, {"review_proposal": lambda: {}})
        finally:
            shutil.rmtree(Path(path).parent, ignore_errors=True)


class ManualSessionActionTests(ProtocolBase):
    def test_status_returns_downloads_and_capture(self):
        resp = {}

        def until():
            return "resp" in resp

        def client():
            resp["resp"] = ControlClient(self.sock_path).request("status")

        t = threading.Thread(target=client)
        t.start()
        self._serve(until=until)
        t.join(timeout=10)
        self.assertFalse(t.is_alive())
        self.assertEqual(resp["resp"]["downloads"], 2)
        self.assertTrue(resp["resp"]["capture"])

    def test_locator_test_forwards_the_candidate_and_returns_probe(self):
        resp = {}

        def until():
            return "resp" in resp

        def client():
            resp["resp"] = ControlClient(self.sock_path).request(
                "locator_test",
                locator={"locatorType": "get_by_role",
                         "arguments": {"role": "link", "name": "Postfach",
                                       "exact": True}})

        t = threading.Thread(target=client)
        t.start()
        self._serve(until=until)
        t.join(timeout=10)
        self.assertFalse(t.is_alive())
        self.assertEqual(resp["resp"]["matches"], 1)
        self.assertTrue(resp["resp"]["visible"])
        self.assertEqual(self.calls, [
            ("locator_test", {"locator": {
                "locatorType": "get_by_role",
                "arguments": {"role": "link", "name": "Postfach",
                              "exact": True},
            }}),
        ])

    def test_capture_start_returns_capture_flag(self):
        resp = {}

        def until():
            return "resp" in resp

        def client():
            resp["resp"] = ControlClient(self.sock_path).request("capture_start")

        t = threading.Thread(target=client)
        t.start()
        self._serve(until=until)
        t.join(timeout=10)
        self.assertFalse(t.is_alive())
        self.assertTrue(resp["resp"]["capture"])
        self.assertIn(("capture", {}), self.calls)

    def test_clipboard_field_is_forwarded_never_returned(self):
        # The clipboard value must never appear in the response payload;
        # the field name is forwarded to the handler.
        resp = {}

        def until():
            return "resp" in resp

        def client():
            resp["resp"] = ControlClient(
                self.sock_path).request("clipboard", field="otp")

        t = threading.Thread(target=client)
        t.start()
        self._serve(until=until)
        t.join(timeout=10)
        self.assertFalse(t.is_alive())
        self.assertTrue(resp["resp"]["ok"])
        self.assertNotIn("password", json.dumps(resp["resp"]))
        self.assertIn(("clipboard", {"field": "otp"}), self.calls)

    def test_unknown_action_is_rejected(self):
        result = {}

        def client():
            try:
                ControlClient(self.sock_path).request("nonexistent")
                result["ok"] = True
            except ControlError as e:
                result["error"] = str(e)

        t = threading.Thread(target=client)
        t.start()
        deadline = time.time() + 10
        while "error" not in result and time.time() < deadline:
            self.server.poll(0.05)
        t.join(timeout=10)
        self.assertFalse(t.is_alive())
        self.assertIn("unknown action", result["error"])

    def test_resume_reserved_action_flags_the_server(self):
        resp = {}

        def until():
            return self.server.resume_requested

        def client():
            resp["resp"] = ControlClient(self.sock_path).request("resume")

        t = threading.Thread(target=client)
        t.start()
        self._serve(until=until)
        t.join(timeout=10)
        self.assertFalse(t.is_alive())
        self.assertTrue(self.server.resume_requested)

    def test_review_proposal_reserved_action_flags_the_server(self):
        resp = {}

        def until():
            return self.server.review_requested

        def client():
            resp["resp"] = ControlClient(self.sock_path).request("review_proposal")

        t = threading.Thread(target=client)
        t.start()
        self._serve(until=until)
        t.join(timeout=10)
        self.assertFalse(t.is_alive())
        self.assertTrue(resp["resp"]["ok"])
        self.assertEqual(resp["resp"]["v"], PROTOCOL_VERSION)
        self.assertTrue(self.server.review_requested)

    def test_handler_exception_is_reported_not_raised(self):
        def boom(**args):
            raise RuntimeError("boom")

        self.server.handlers["status"] = boom
        result = {}

        def client():
            try:
                ControlClient(self.sock_path).request("status")
                result["ok"] = True
            except ControlError as e:
                result["error"] = str(e)

        t = threading.Thread(target=client)
        t.start()
        deadline = time.time() + 10
        while "error" not in result and time.time() < deadline:
            self.server.poll(0.05)
        t.join(timeout=10)
        self.assertFalse(t.is_alive())
        self.assertIn("boom", result["error"])


if __name__ == "__main__":
    unittest.main()
