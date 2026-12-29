# -*- coding: utf-8 -*-
"""Unit tests for the runner's pause subsystem (M1 chunk C5).

Covers the pause context builder, the Run/task persist, the deadline math,
the coordinate-based Copilot action handlers, and the waiting loop (resume /
cancel / timeout) against a real ControlServer + ControlClient pair. No
browser, no vault, no network (the ntfy topic is emptied in the tests).
"""

import base64
import hashlib
import json
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector import config, pause  # noqa: E402
from billcollector.control import ControlClient  # noqa: E402
from billcollector.db import Database  # noqa: E402

pytestmark = pytest.mark.usefixtures('local_portal_policy')

FAKE_PNG = b"FAKEPNG"
VERIFIED_RECIPE = """\
$schema: "recipe-pw-schema.yaml"
services:
- serviceName: "svc"
  description: "Verified resume fixture."
  steps:
  - step: 1
    description: "Open"
    methods:
    - method: "goto"
      arguments:
      - url: "http://127.0.0.1:8787/"
  - step: 2
    description: "Click"
    methods:
    - method: "get_by_role"
      arguments:
      - role: "button"
      - name: "Go"
    - method: "click"
"""
VERIFIED_DOWNLOAD_RECIPE = """\
$schema: "recipe-pw-schema.yaml"
services:
- serviceName: "svc"
  description: "Verified download fixture."
  steps:
  - step: 1
    description: "Open"
    methods:
    - method: "goto"
      arguments:
      - url: "http://127.0.0.1:8787/"
  - step: 2
    description: "Download"
    methods:
    - method: "expect_download"
    steps:
    - step: 3
      description: "Click download"
      methods:
      - method: "get_by_role"
        arguments:
        - role: "link"
        - name: "PDF"
      - method: "click"
  - step: 4
    description: "Close"
    methods:
    - method: "close"
"""
# Raw pagestate scan entries (the js_collect output shape: tag/innerText/...).
# PageState.set_interactive_elements derives the locator candidates:
# - the button yields n=1 (get_by_role) + n=2 (get_by_text),
# - the input yields n=3 (get_by_label) + n=4 (get_by_role).
ELEMENTS = [
    {
        "tag": "button",
        "innerText": "Verify",
        "computedText": "Verify",
        "ariaLabel": "",
        "title": "",
        "placeholder": "",
        "id": "",
        "onclick": "",
        "contenteditable": False,
        "href": "",
        "value": "",
        "labelText": "",
        "rect": {"x": 10, "y": 20, "w": 100, "h": 30},
    },
    {
        "tag": "input",
        "innerText": "",
        "computedText": "",
        "ariaLabel": "",
        "title": "",
        "placeholder": "6-digit code",
        "id": "",
        "onclick": "",
        "contenteditable": False,
        "href": "",
        "value": "",
        "labelText": "",
        "rect": {"x": 10, "y": 60, "w": 120, "h": 24},
    },
]


class FakeMouse:
    def __init__(self):
        self.calls = []

    def click(self, x, y):
        self.calls.append(("click", x, y))

    def move(self, x, y, steps=None):
        self.calls.append(("move", x, y, steps))

    def down(self):
        self.calls.append(("down",))

    def up(self):
        self.calls.append(("up",))


class FakeKeyboard:
    def __init__(self):
        self.calls = []

    def type(self, text):
        self.calls.append(("type", text))

    def press(self, key):
        self.calls.append(("press", key))


class FakePage:
    def __init__(self, elements=ELEMENTS, title="Page title",
                  url="http://127.0.0.1:8787/autopause/", body="visible body text"):
        self.url = url
        self._title = title
        self.body = body
        self.elements = [dict(entry) for entry in elements]
        self.mouse = FakeMouse()
        self.keyboard = FakeKeyboard()

    def title(self):
        return self._title

    def inner_text(self, selector):
        return self.body

    def evaluate(self, script):
        if "MutationObserver" in script:
            return True
        return self.elements

    def screenshot(self, path=None):
        if path is not None:
            Path(path).write_bytes(FAKE_PNG)
        return FAKE_PNG


class FakeCtx:
    def __init__(self, db, run_id, page):
        self.db = db
        self.run_id = run_id
        self.task = {"id": 1, "service": "svc", "user": "u1"}
        self.page = page
        self.pause_count = 0
        self.last_pause_context = None
        self.last_pause_deadline = None


class FakeCapture:
    """A stand-in for the manual session's ``_ManualCapture``:
    ``primary_page`` is the only surface the manual Copilot handlers
    need (the page is resolved per request, not pre-bound)."""

    def __init__(self, page=None):
        self.page = page
        self.lookups = 0

    def primary_page(self):
        self.lookups += 1
        return self.page


class PauseTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        # Redirect run artifacts and the control socket into the temp dir.
        self._old_run_dir = config.RUN_DIR
        config.RUN_DIR = self.tmp / "runs"
        self.db = Database(self.tmp / "test.db")
        task_id = self.db.create_task("svc", "u1")
        self.run_id = self.db.create_run(task_id)
        self.page = FakePage()
        self.ctx = FakeCtx(self.db, self.run_id, self.page)

    def tearDown(self):
        self.db.close()
        config.RUN_DIR = self._old_run_dir
        self._tmp.cleanup()


class BuildPauseContextTests(PauseTestBase):
    def test_context_payload_shape(self):
        ctx = self.ctx
        ctx.pause_count = 1
        context = pause.build_pause_context(
            ctx, "step_failed", "Step 11 failed",
            json.dumps({"description": "d", "locators": [], "actions": []}),
            "boom", "2026-10-10 13:00:00", step_number=11)
        self.assertEqual(context["reason"], "step_failed")
        self.assertEqual(context["prompt"], "Step 11 failed")
        self.assertEqual(context["url"], "http://127.0.0.1:8787/autopause/")
        self.assertEqual(context["page_title"], "Page title")
        self.assertEqual(context["error"], "boom")
        self.assertEqual(context["step_number"], 11)
        self.assertEqual(context["step"]["description"], "d")
        self.assertEqual(context["deadline_at"], "2026-10-10 13:00:00")
        self.assertEqual(context["page_text"], "visible body text")

        shot = context["screenshot"]
        self.assertTrue(shot["path"])
        self.assertTrue(Path(shot["path"]).exists())
        self.assertEqual(base64.b64decode(shot["data"]), FAKE_PNG)

        elements = context["elements"]
        self.assertEqual([e["n"] for e in elements], [1, 2, 3, 4])
        self.assertEqual(elements[0]["role"], "button")
        self.assertEqual(elements[0]["name"], "Verify")
        self.assertEqual(elements[0]["rect"], {"x": 10, "y": 20, "w": 100, "h": 30})
        self.assertEqual(elements[2]["actionTypes"], ["click", "fill"])

    def test_context_url_drops_query_and_fragment(self):
        self.page.url = "https://portal.invalid/account?session=synthetic-secret#details"
        context = pause.build_pause_context(
            self.ctx, "wait_user", "p", None, None, "d")
        self.assertEqual(context["url"], "https://portal.invalid/account")

    def test_step_number_defaults_to_none(self):
        # M3 decision 8: a pause without a step carries step_number=None.
        context = pause.build_pause_context(self.ctx, "wait_user", "p", None, None, "d")
        self.assertIsNone(context["step_number"])

    def test_page_text_is_capped(self):
        self.page.body = "x" * (pause.PAUSE_PAGE_TEXT_CAP + 5000)
        context = pause.build_pause_context(self.ctx, "wait_user", "p", None, None, "d")
        self.assertEqual(len(context["page_text"]), pause.PAUSE_PAGE_TEXT_CAP)

    def test_context_degrades_when_the_page_is_broken(self):
        page = FakePage()
        page.title = lambda: (_ for _ in ()).throw(RuntimeError("nav gone"))
        page.inner_text = lambda selector: (_ for _ in ()).throw(RuntimeError("nav gone"))
        page.evaluate = lambda script: (_ for _ in ()).throw(RuntimeError("nav gone"))
        page.screenshot = lambda path=None: (_ for _ in ()).throw(RuntimeError("nav gone"))
        ctx = FakeCtx(self.db, self.run_id, page)
        ctx.pause_count = 1
        context = pause.build_pause_context(ctx, "step_failed", "p", None, "e", "d")
        self.assertIsNone(context["page_title"])
        self.assertIsNone(context["page_text"])
        self.assertEqual(context["elements"], [])
        self.assertIsNone(context["screenshot"]["path"])
        self.assertIsNone(context["screenshot"]["data"])

    def test_context_elements_carry_the_optional_id(self):
        # ELEMENTS[1] (the input) gets a markup id; ELEMENTS[0] (the button)
        # has none, so its entries must not gain an "id" key. The input's
        # id also produces a structural get_by_id candidate row.
        self.page.elements[1]["id"] = "otp-input"
        context = pause.build_pause_context(
            self.ctx, "wait_user", "p", None, None, "d")
        elements = context["elements"]
        self.assertEqual([e["n"] for e in elements], [1, 2, 3, 4, 5])
        self.assertEqual(elements[4]["locator"]["locatorType"], "get_by_id")
        self.assertEqual(elements[2]["id"], "otp-input")
        self.assertEqual(elements[3]["id"], "otp-input")
        self.assertEqual(elements[4]["id"], "otp-input")
        self.assertNotIn("id", elements[0])
        self.assertNotIn("id", elements[1])

    def test_locator_probe_is_omitted_by_default(self):
        context = pause.build_pause_context(
            self.ctx, "wait_user", "p", None, None, "d")
        self.assertNotIn("locator_probe", context)

    def test_locator_probe_is_carried_when_provided(self):
        probe = {"matches": 0, "visible": None}
        context = pause.build_pause_context(
            self.ctx, "step_failed", "p", None, "e", "d",
            locator_probe=probe)
        self.assertEqual(context["locator_probe"], probe)


class PersistPauseTests(PauseTestBase):
    def test_persist_pause_writes_run_row_and_task_status(self):
        context = {"reason": "step_failed", "prompt": "p"}
        pause.persist_pause(self.db, self.run_id, 1, "step_failed", "p",
                            context, "2026-10-10 13:00:00")
        run = self.db.get_run(self.run_id)
        self.assertEqual(run["pause_reason"], "step_failed")
        self.assertEqual(run["pause_prompt"], "p")
        self.assertEqual(json.loads(run["pause_context"]), context)
        self.assertEqual(run["pause_deadline_at"], "2026-10-10 13:00:00")
        task = self.db.get_task(1)
        self.assertEqual(task["status"], "waiting")


class DeadlineMathTests(unittest.TestCase):
    def test_deadline_after(self):
        ref = datetime(2026, 10, 10, 12, 0, 0)
        self.assertEqual(
            pause.deadline_after(90, reference=ref), "2026-10-10 12:01:30")

    def test_deadline_passed(self):
        self.assertFalse(pause.deadline_passed("2999-01-01 00:00:00"))
        self.assertTrue(pause.deadline_passed("2000-01-01 00:00:00"))


class ActionHandlerTests(PauseTestBase):
    def setUp(self):
        super().setUp()
        self.handlers = pause.make_action_handlers(self.ctx)

    def test_screenshot_returns_base64(self):
        response = self.handlers["screenshot"]()
        self.assertEqual(base64.b64decode(response["screenshot"]), FAKE_PNG)

    def test_elements_returns_numbered_scan(self):
        response = self.handlers["elements"]()
        self.assertEqual([e["n"] for e in response["elements"]], [1, 2, 3, 4])
        self.assertEqual(response["elements"][0]["name"], "Verify")

    def test_context_returns_the_last_pause_context(self):
        self.ctx.last_pause_context = {"reason": "wait_user"}
        self.assertEqual(self.handlers["context"](),
                         {"context": {"reason": "wait_user"}})

    def test_click_acts_on_the_rect_center(self):
        self.assertEqual(self.handlers["click"](1), {"action": "click", "n": 1})
        self.assertEqual(self.page.mouse.calls, [("click", 60.0, 35.0)])

    def test_click_rejects_unknown_elements(self):
        with self.assertRaises(ValueError):
            self.handlers["click"](99)
        with self.assertRaises(ValueError):
            self.handlers["click"](-1)
        self.assertEqual(self.page.mouse.calls, [])

    def test_fill_clicks_center_then_types(self):
        self.handlers["fill"](3, "123456")
        self.assertEqual(self.page.mouse.calls, [("click", 70.0, 72.0)])
        self.assertEqual(self.page.keyboard.calls, [("type", "123456")])

    def test_press_forwards_to_the_keyboard(self):
        self.assertEqual(self.handlers["press"]("Enter"),
                         {"action": "press", "key": "Enter"})
        self.assertEqual(self.page.keyboard.calls, [("press", "Enter")])

    def test_drag_moves_down_moves_up_from_the_center(self):
        self.handlers["drag"](1, dx=100, dy=10)
        self.assertEqual(self.page.mouse.calls, [
            ("move", 60.0, 35.0, None),
            ("down",),
            ("move", 160.0, 45.0, 10),
            ("up",),
        ])

    def test_locator_test_probes_the_current_page(self):
        candidate = {"locatorType": "get_by_role",
                     "arguments": {"role": "link", "name": "Postfach",
                                   "exact": True}}
        with mock.patch.object(
                pause, "probe",
                return_value={"matches": 1, "visible": True}) as p:
            response = self.handlers["locator_test"](candidate)
        self.assertEqual(response, {"matches": 1, "visible": True})
        p.assert_called_once_with(self.page, candidate)


class VerifiedResumeHandlerTests(PauseTestBase):
    def setUp(self):
        super().setUp()
        self.recipe_path = self.tmp / "recipe-pw__svc.yaml"
        self._write_recipe(VERIFIED_RECIPE)
        self.ctx.task["recipe_file"] = str(self.recipe_path)
        self.ctx._pause_reason = "step_failed"
        self.ctx._pause_service_name = "svc"
        self.ctx._pause_step_number = 2
        self.handlers = pause.make_action_handlers(self.ctx)

    def _write_recipe(self, text):
        self.recipe_path.write_text(text, encoding="utf-8")

    def _expected_hash(self):
        return hashlib.sha256(self.recipe_path.read_bytes()).hexdigest()

    def _locators(self):
        return [{"methods": [
            {"method": "get_by_role",
             "arguments": [{"role": "button"}, {"name": "Go"}]},
        ]}]

    def test_success_stores_snapshot_and_run_evidence(self):
        candidate = self._locators()[0]
        with mock.patch.object(pause, "probe",
                               return_value={"matches": 1, "visible": True}) as probe:
            response = self.handlers["resume_verified"](
                expected_recipe_sha256=self._expected_hash(),
                locators=[candidate],
            )
        self.assertTrue(response["verified"])
        self.assertEqual(response["recipe_sha256"], self._expected_hash())
        self.assertEqual(self.ctx._verified_resume["recipe_sha256"],
                         self._expected_hash())
        self.assertEqual(self.ctx._verified_resume["document"]["services"][0]
                         ["serviceName"], "svc")
        self.assertEqual(self.db.get_run(self.run_id)["recipe_sha256"],
                         self._expected_hash())
        probe.assert_called_once_with(self.page, candidate)

    def test_hash_mismatch_stops_before_probe_or_evidence_update(self):
        with mock.patch.object(pause, "probe") as probe:
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                self.handlers["resume_verified"](
                    expected_recipe_sha256="0" * 64,
                    locators=self._locators(),
                )
        probe.assert_not_called()
        self.assertIsNone(self.ctx._verified_resume)
        self.assertIsNone(self.db.get_run(self.run_id)["recipe_sha256"])

    def test_probe_must_return_exactly_one_visible_match(self):
        for result in ({"matches": 0, "visible": False},
                       {"matches": 2, "visible": True},
                       {"matches": 1, "visible": False},
                       {"matches": None, "visible": None}):
            with self.subTest(result=result):
                self.ctx._verified_resume = None
                self.db.update_run(self.run_id, recipe_sha256=None)
                with mock.patch.object(pause, "probe", return_value=result):
                    with self.assertRaisesRegex(ValueError, "exactly one visible"):
                        self.handlers["resume_verified"](
                            expected_recipe_sha256=self._expected_hash(),
                            locators=self._locators(),
                        )
                self.assertIsNone(self.ctx._verified_resume)
                self.assertIsNone(self.db.get_run(self.run_id)["recipe_sha256"])

    def test_invalid_hash_and_empty_locators_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "lowercase hex"):
            self.handlers["resume_verified"](
                expected_recipe_sha256="ABC", locators=self._locators())
        with self.assertRaisesRegex(ValueError, "non-empty"):
            self.handlers["resume_verified"](
                expected_recipe_sha256=self._expected_hash(), locators=[])

    def test_missing_target_and_wrapper_loss_are_rejected(self):
        self.ctx._pause_step_number = 99
        with self.assertRaisesRegex(ValueError, "target"):
            self.handlers["resume_verified"](
                expected_recipe_sha256=self._expected_hash(),
                locators=self._locators(),
            )
        self.ctx._pause_step_number = 2
        self.ctx._pause_reason = "download_failed"
        with mock.patch.object(pause, "probe") as probe:
            with self.assertRaisesRegex(ValueError, "expect_download"):
                self.handlers["resume_verified"](
                    expected_recipe_sha256=self._expected_hash(),
                    locators=self._locators(),
                )
        probe.assert_not_called()

    def test_valid_download_wrapper_can_resume(self):
        self._write_recipe(VERIFIED_DOWNLOAD_RECIPE)
        self.ctx._pause_reason = "download_failed"
        with mock.patch.object(pause, "probe",
                               return_value={"matches": 1, "visible": True}):
            response = self.handlers["resume_verified"](
                expected_recipe_sha256=self._expected_hash(),
                locators=self._locators(),
            )
        self.assertTrue(response["verified"])
        wrapper = self.ctx._verified_resume["document"]["services"][0]["steps"][1]
        self.assertEqual(wrapper["methods"], [{"method": "expect_download"}])

    def test_evidence_update_failure_leaves_snapshot_clear(self):
        with mock.patch.object(pause, "probe",
                               return_value={"matches": 1, "visible": True}), \
                mock.patch.object(self.db, "update_run",
                                  side_effect=RuntimeError("boom")):
            with self.assertRaisesRegex(ValueError, "evidence update"):
                self.handlers["resume_verified"](
                    expected_recipe_sha256=self._expected_hash(),
                    locators=self._locators(),
                )
        self.assertIsNone(self.ctx._verified_resume)

    def test_unsupported_pause_reason_is_rejected_before_probe(self):
        self.ctx._pause_reason = "wait_user"
        with mock.patch.object(pause, "probe") as probe:
            with self.assertRaisesRegex(ValueError, "pause reason"):
                self.handlers["resume_verified"](
                    expected_recipe_sha256=self._expected_hash(),
                    locators=self._locators(),
                )
        probe.assert_not_called()

    def test_socket_verified_resume_completes_pause(self):
        self.db.set_setting("ntfy_topic", "")
        outcome = {}
        with mock.patch.object(pause, "probe",
                               return_value={"matches": 1, "visible": True}):
            thread = threading.Thread(target=lambda: outcome.setdefault(
                "value",
                pause.pause_loop(
                    self.ctx, "step_failed", "p", None, "e", 2,
                    service_name="svc",
                ),
            ))
            thread.start()
            sock_path = pause.control_sock_path(self.run_id)
            deadline = time.time() + 10
            while not sock_path.exists() and time.time() < deadline:
                time.sleep(0.02)
            response = ControlClient(sock_path).request(
                "resume_verified",
                expected_recipe_sha256=self._expected_hash(),
                locators=self._locators(),
            )
            thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertTrue(response["verified"])
        self.assertEqual(outcome["value"], "resume")
        self.assertIsNotNone(self.ctx._verified_resume)
        self.assertEqual(self.db.get_run(self.run_id)["pause_reason"],
                         "step_failed")
        self.assertEqual(self.db.get_task(self.ctx.task["id"])["status"],
                         "running")

    def test_ordinary_resume_clears_a_stale_verified_snapshot(self):
        self.db.set_setting("ntfy_topic", "")
        self.ctx._verified_resume = {"document": {"stale": True}}
        outcome = {}
        thread = threading.Thread(target=lambda: outcome.setdefault(
            "value",
            pause.pause_loop(
                self.ctx, "step_failed", "p", None, "e", 2,
                service_name="svc",
            ),
        ))
        thread.start()
        sock_path = pause.control_sock_path(self.run_id)
        deadline = time.time() + 10
        while not sock_path.exists() and time.time() < deadline:
            time.sleep(0.02)
        ControlClient(sock_path).request("resume")
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcome["value"], "resume")
        self.assertIsNone(self.ctx._verified_resume)


class CaptureActionHandlerTests(unittest.TestCase):
    """5f: make_capture_action_handlers (the manual Copilot map after the
    one-shot CDP attach) - the same coordinate-based actions as
    make_action_handlers, but the page is resolved per request from the
    capture's newest open page (a manual session has no ctx.page), and
    there is no context action."""

    def setUp(self):
        self.page = FakePage()
        self.capture = FakeCapture(self.page)
        self.handlers = pause.make_capture_action_handlers(self.capture)

    def test_map_carries_the_copilot_actions_including_locator_test(self):
        self.assertEqual(sorted(self.handlers),
                         ["click", "drag", "elements", "fill",
                           "locator_test", "press", "screenshot"])

    def test_screenshot_reads_the_primary_page(self):
        response = self.handlers["screenshot"]()
        self.assertEqual(base64.b64decode(response["screenshot"]), FAKE_PNG)
        self.assertEqual(self.capture.lookups, 1)

    def test_elements_returns_numbered_scan(self):
        response = self.handlers["elements"]()
        self.assertEqual([e["n"] for e in response["elements"]], [1, 2, 3, 4])
        self.assertEqual(response["elements"][0]["name"], "Verify")

    def test_click_acts_on_the_rect_center(self):
        self.assertEqual(self.handlers["click"](1), {"action": "click", "n": 1})
        self.assertEqual(self.page.mouse.calls, [("click", 60.0, 35.0)])

    def test_click_rejects_unknown_elements(self):
        with self.assertRaises(ValueError):
            self.handlers["click"](99)
        with self.assertRaises(ValueError):
            self.handlers["click"](-1)
        self.assertEqual(self.page.mouse.calls, [])

    def test_fill_clicks_center_then_types(self):
        self.handlers["fill"](3, "123456")
        self.assertEqual(self.page.mouse.calls, [("click", 70.0, 72.0)])
        self.assertEqual(self.page.keyboard.calls, [("type", "123456")])

    def test_press_forwards_to_the_keyboard(self):
        self.assertEqual(self.handlers["press"]("Enter"),
                         {"action": "press", "key": "Enter"})
        self.assertEqual(self.page.keyboard.calls, [("press", "Enter")])

    def test_drag_moves_down_moves_up_from_the_center(self):
        self.handlers["drag"](1, dx=100, dy=10)
        self.assertEqual(self.page.mouse.calls, [
            ("move", 60.0, 35.0, None),
            ("down",),
            ("move", 160.0, 45.0, 10),
            ("up",),
        ])

    def test_locator_test_probes_the_current_primary_page(self):
        candidate = {"locatorType": "locator",
                     "arguments": {"selector": "a[href='/postfach']"}}
        with mock.patch.object(
                pause, "probe",
                return_value={"matches": 1, "visible": True}) as p:
            response = self.handlers["locator_test"](candidate)
        self.assertEqual(response, {"matches": 1, "visible": True})
        p.assert_called_once_with(self.page, candidate)
        self.assertEqual(self.capture.lookups, 1)

    def test_locator_test_without_open_page_fails_cleanly(self):
        self.capture.page = None
        with self.assertRaises(RuntimeError):
            self.handlers["locator_test"]({
                "locatorType": "get_by_role",
                "arguments": {"role": "link"},
            })

    def test_page_is_resolved_per_request(self):
        first = self.page
        second = FakePage(url="http://127.0.0.1:8787/other/")
        self.handlers["click"](1)
        self.capture.page = second  # the operator's front tab changes
        self.handlers["click"](1)
        self.assertEqual(self.capture.lookups, 2)
        self.assertEqual(first.mouse.calls, [("click", 60.0, 35.0)])
        self.assertEqual(second.mouse.calls, [("click", 60.0, 35.0)])

    def test_no_open_page_fails_with_a_clean_error(self):
        self.capture.page = None  # the operator closed every tab
        for name, args in (("screenshot", ()), ("elements", ()),
                           ("click", (1,)), ("fill", (1, "x")),
                           ("press", ("Enter",)), ("drag", (1,)),
                           ("locator_test", ({},))):
            with self.assertRaises(RuntimeError) as ctx:
                self.handlers[name](*args)
            self.assertEqual(str(ctx.exception),
                             "no browser page is open in the session")


class WaitingLoopTests(PauseTestBase):
    def setUp(self):
        super().setUp()
        # No ntfy network access from the unit tests.
        self.db.set_setting("ntfy_topic", "")

    def _wait_for_socket(self, timeout=10):
        sock_path = pause.control_sock_path(self.run_id)
        deadline = time.time() + timeout
        while not sock_path.exists():
            if time.time() > deadline:
                self.fail("control socket was not created")
            time.sleep(0.02)
        return sock_path

    def _run_pause(self, **pause_kwargs):
        outcome = {}

        def target():
            outcome["value"] = pause.pause_loop(self.ctx, **pause_kwargs)

        thread = threading.Thread(target=target)
        thread.start()
        return thread, outcome

    def test_resume_completes_the_pause(self):
        thread, outcome = self._run_pause(
            reason="step_failed", prompt="p",
            step_action_json=None, error="e", step_number=3)
        sock_path = self._wait_for_socket()
        client = ControlClient(sock_path)
        self.assertEqual(client.request("screenshot")["screenshot"],
                         base64.b64encode(FAKE_PNG).decode("ascii"))
        self.assertEqual(len(client.request("elements")["elements"]), 4)
        self.assertEqual(client.request("context")["context"]["reason"],
                         "step_failed")
        self.assertEqual(self.db.get_task(1)["status"], "waiting")
        client.request("resume")
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcome["value"], "resume")

        run = self.db.get_run(self.run_id)
        self.assertEqual(run["pause_reason"], "step_failed")
        self.assertEqual(run["pause_prompt"], "p")
        self.assertTrue(run["pause_context"])
        self.assertEqual(json.loads(run["pause_context"])["step_number"], 3)
        self.assertEqual(run["control_sock"], str(sock_path))
        self.assertFalse(sock_path.exists())
        # The resume continues the run: the task is back to "running"
        # (persist_pause flipped it to "waiting"), not left waiting until
        # the run finishes.
        self.assertEqual(self.db.get_task(1)["status"], "running")

    def test_cancel_aborts_the_pause(self):
        thread, outcome = self._run_pause(
            reason="wait_user", prompt="p", step_action_json=None, error=None)
        sock_path = self._wait_for_socket()
        ControlClient(sock_path).request("cancel")
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcome["value"], "cancel")

    def test_pause_loop_forwards_locator_probe_to_the_context(self):
        thread, outcome = self._run_pause(
            reason="step_failed", prompt="p", step_action_json=None,
            error="e", locator_probe={"matches": 2, "visible": False})
        sock_path = self._wait_for_socket()
        client = ControlClient(sock_path)
        context = client.request("context")["context"]
        self.assertEqual(context["locator_probe"],
                         {"matches": 2, "visible": False})
        client.request("cancel")
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcome["value"], "cancel")

    def test_deadline_exceeded_times_out(self):
        self.db.set_setting("pause_deadline_seconds", "1")
        thread, outcome = self._run_pause(
            reason="step_failed", prompt="p", step_action_json=None, error="e")
        self._wait_for_socket()
        thread.join(timeout=20)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcome["value"], "timeout")

    def test_pause_deadline_is_persisted_from_the_setting(self):
        # C5.6: the pause deadline comes from pause_deadline_seconds and is
        # persisted on the Run row (the waiting loop and the context both
        # read it back from there).
        self.db.set_setting("pause_deadline_seconds", "90")
        thread, outcome = self._run_pause(
            reason="step_failed", prompt="p", step_action_json=None, error="e")
        sock_path = self._wait_for_socket()
        ControlClient(sock_path).request("resume")
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        run = self.db.get_run(self.run_id)
        remaining = (pause.parse_ts(run["pause_deadline_at"])
                     - datetime.now()).total_seconds()
        self.assertGreaterEqual(remaining, 85)
        self.assertLessEqual(remaining, 95)
        self.assertEqual(
            pause.parse_ts(
                json.loads(run["pause_context"])["deadline_at"]),
            pause.parse_ts(run["pause_deadline_at"]))

    def test_ntfy_is_pushed_on_every_pause(self):
        # C5.6: every pause (not just the first) pushes the ntfy deep link.
        with mock.patch.object(pause.notify, "notify_pause",
                               return_value=True) as ntfy:
            for _ in range(2):
                thread, outcome = self._run_pause(
                    reason="step_failed", prompt="p",
                    step_action_json=None, error="e")
                sock_path = self._wait_for_socket()
                ControlClient(sock_path).request("cancel")
                thread.join(timeout=10)
                self.assertFalse(thread.is_alive())
                self.assertEqual(outcome["value"], "cancel")
        self.assertEqual(ntfy.call_count, 2)
        for call in ntfy.call_args_list:
            db_arg, run_arg, task_arg = call.args
            self.assertIs(db_arg, self.db)
            self.assertEqual(run_arg["id"], self.run_id)
            self.assertEqual(task_arg["id"], 1)

    def test_second_pause_increments_the_pause_counter(self):
        thread, outcome = self._run_pause(
            reason="step_failed", prompt="p", step_action_json=None, error="e")
        sock_path = self._wait_for_socket()
        ControlClient(sock_path).request("cancel")
        thread.join(timeout=10)
        self.assertEqual(self.ctx.pause_count, 1)
        self.assertTrue((config.RUN_DIR / str(self.run_id) / "pause_1.png").exists())
        thread, outcome = self._run_pause(
            reason="step_failed", prompt="p2", step_action_json=None, error="e")
        self._wait_for_socket()
        ControlClient(pause.control_sock_path(self.run_id)).request("cancel")
        thread.join(timeout=10)
        self.assertEqual(self.ctx.pause_count, 2)
        self.assertTrue((config.RUN_DIR / str(self.run_id) / "pause_2.png").exists())

    def test_pause_loop_returns_review_on_review_proposal_action(self):
        thread, outcome = self._run_pause(
            reason="manual", prompt="p", step_action_json=None, error=None)
        sock_path = self._wait_for_socket()
        resp = ControlClient(sock_path).request("review_proposal")
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertTrue(resp["ok"])
        self.assertEqual(outcome["value"], "review")

    def test_pause_loop_candidates_and_elements_kwargs(self):
        cands = [{"step": 3, "rung": "structural_id", "source": "trainer",
                  "methods": [{"method": "get_by_id", "arguments": [{"id": "dl"}]}]}]
        raw_els = [
            {"role": "link", "name": "PDF", "id": "dl",
             "rect": {"x": 1, "y": 2, "w": 30, "h": 15},
             "locator": {"locatorType": "get_by_role",
                         "arguments": {"role": "link", "name": "PDF"}},
             "actionTypes": ["click"]},
        ]
        thread, outcome = self._run_pause(
            reason="proposal_review", prompt="p", step_action_json=None,
            error=None, candidates=cands, elements=raw_els)
        sock_path = self._wait_for_socket()
        client = ControlClient(sock_path)
        context = client.request("context")["context"]
        self.assertEqual(context["candidates"], cands)
        self.assertEqual(len(context["elements"]), 1)
        self.assertEqual(context["elements"][0]["n"], 1)
        self.assertEqual(context["elements"][0]["id"], "dl")
        client.request("cancel")
        thread.join(timeout=10)
        self.assertEqual(outcome["value"], "cancel")

    def test_pause_context_omits_candidates_when_not_passed_and_handles_none_page(self):
        self.ctx.page = None
        ctx_no_els = pause.build_pause_context(
            self.ctx, "manual", "p", None, None, "2099-01-01T00:00:00")
        self.assertNotIn("candidates", ctx_no_els)
        self.assertEqual(ctx_no_els["elements"], [])

        ctx_with_els = pause.build_pause_context(
            self.ctx, "proposal_review", "p", None, None, "2099-01-01T00:00:00",
            elements=[{"role": "button", "name": "Go",
                       "rect": {"x": 0, "y": 0, "w": 10, "h": 10},
                       "locator": {}, "actionTypes": ["click"]}])
        self.assertEqual(len(ctx_with_els["elements"]), 1)
        self.assertEqual(ctx_with_els["elements"][0]["n"], 1)


if __name__ == "__main__":
    unittest.main()
