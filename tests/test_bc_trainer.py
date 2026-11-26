# -*- coding: utf-8 -*-
"""Unit tests for the deterministic capture-trace recipe trainer.

Synthetic traces (the runner's ``capture_trace.json`` shape) are mapped to
recipe YAML and gated through ``validate_recipe``: the challenge-gated
skeleton (goto + wait_user), locator mapping from click metadata,
variable mapping by label keyword, the ``expect_download`` wrapping of
the download trigger, the ``goto`` preference for navigations, the
challenge-frame skip, and invalid-input handling (a result, never an
exception).
"""

import sys
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector.recipes import validate_recipe  # noqa: E402
from billcollector.trainer import train_recipe  # noqa: E402

START = "https://portal.example/login"
PAGE = "https://portal.example/konto"
LIST = "https://portal.example/rechnungen"
LOGIN_PROMPT = "testmanual: log in manually (pass any challenge), then resume"


def nav(url, ts=1.0):
    return {"type": "navigation", "url": url, "title": None, "ts": ts,
            "elements": []}


def el(tag="a", role=None, name=None, label=None, text="", url=PAGE):
    return {"tag": tag, "role": role, "name": name, "label": label,
            "text": text, "url": url, "rect": None}


def click(**kwargs):
    return {"type": "click", "ts": 1.0, "el": el(**kwargs)}


def change(**kwargs):
    return {"type": "change", "ts": 1.0, "el": el(**kwargs)}


def download(name="rechnung.pdf", ts=1.0):
    return {"type": "download", "url": LIST, "suggested_filename": name,
            "ts": ts}


def payload(events, run_id=7):
    return {"run_id": run_id, "captured": True, "started_at": None,
            "ended_at": None, "events": events}


def doc_of(events, service="testmanual", start_url=START):
    ok, error, text = train_recipe(payload(events), service, start_url)
    if not ok:
        raise AssertionError(f"training failed: {error}")
    return yaml.safe_load(text)


def step_methods(step):
    return [(m.get("method"), m.get("arguments", [])) for m in step.get("methods", [])]


class TrainerTests(unittest.TestCase):
    def test_skeleton_and_event_mapping(self):
        doc = doc_of([nav(START),
                      click(role="link", name="Rechnungen", text="Rechnungen",
                            url=PAGE),
                      nav(LIST),
                      change(tag="input", label="E-Mail-Adresse"),
                      change(tag="input", label="Passwort"),
                      click(role="button", name="Anmelden"),
                      click(text="Rechnung 2026", url=LIST),
                      download()])
        service = doc["services"][0]
        self.assertEqual(service["serviceName"], "testmanual")
        self.assertIn("run 7", service["description"])
        steps = service["steps"]
        # The skeleton: goto the start URL, then the wait_user login step.
        self.assertEqual(step_methods(steps[0]), [("goto", [{"url": START}])])
        self.assertEqual(step_methods(steps[1]),
                         [("wait_user", [{"prompt": LOGIN_PROMPT}])])
        # The navigation-triggering click is replaced by a goto (the
        # sanitized URL is stable while the session cookie is valid).
        self.assertEqual(step_methods(steps[2]), [("goto", [{"url": LIST}])])
        # The credential fields map by label keyword (VARIABLE_LABELS).
        self.assertEqual(step_methods(steps[3]),
                         [("get_by_label", [{"text": "E-Mail-Adresse"},
                                            {"exact": True}]),
                          ("fill", [{"value": "{{USERNAME}}"}])])
        self.assertEqual(step_methods(steps[4]),
                         [("get_by_label", [{"text": "Passwort"},
                                            {"exact": True}]),
                          ("fill", [{"value": "{{PASSWORD}}"}])])
        self.assertEqual(step_methods(steps[5]),
                         [("get_by_role", [{"role": "button"},
                                           {"name": "Anmelden"},
                                           {"exact": True}]),
                          ("click", [])])
        # The download-triggering click is wrapped in expect_download.
        self.assertEqual(step_methods(steps[6]), [("expect_download", [])])
        nested = steps[6]["steps"][0]
        self.assertEqual(step_methods(nested),
                         [("get_by_text", [{"text": "Rechnung 2026"},
                                           {"exact": True}]),
                          ("click", [])])
        self.assertEqual(nested["step"], steps[6]["step"] + 1)
        # The recipe closes like the shipped recipes.
        self.assertEqual(step_methods(steps[7]), [("close", [])])
        # The whole proposal passes the shared recipe gate.
        ok, error, _ = train_recipe(payload([
            nav(START), click(role="link", name="Rechnungen",
                              text="Rechnungen", url=PAGE),
            nav(LIST), click(text="Rechnung 2026", url=LIST), download()]),
            "testmanual", START)
        self.assertTrue(ok, error)
        vok, verror, _ = validate_recipe(yaml.safe_dump(
            {"$schema": "recipe-pw-schema.yaml", "services": doc["services"]},
            sort_keys=False))
        self.assertTrue(vok, verror)

    def test_otp_label_maps_to_otp_variable(self):
        doc = doc_of([nav(START),
                      change(tag="input", label="6-digit code"),
                      click(role="link", name="Rechnung 2026",
                            text="Rechnung 2026", url=LIST),
                      download()])
        fills = [s for s in doc["services"][0]["steps"]
                 if any(m["method"] == "fill" for m in s["methods"])]
        self.assertEqual(len(fills), 1)
        self.assertEqual(fills[0]["methods"][1]["arguments"],
                         [{"value": "{{OTP}}"}])

    def test_unmatched_field_becomes_wait_user_review_step(self):
        doc = doc_of([nav(START),
                      change(tag="input", label="Suchbegriff"),
                      click(role="link", name="Rechnung 2026",
                            text="Rechnung 2026", url=LIST),
                      download()])
        steps = doc["services"][0]["steps"]
        self.assertEqual(step_methods(steps[2]),
                         [("wait_user", [{
                             "prompt": "testmanual: fill Suchbegriff "
                                       "manually, then resume"}])])

    def test_change_without_locator_becomes_wait_user(self):
        doc = doc_of([nav(START),
                      change(tag="input"),
                      click(role="link", name="Rechnung 2026",
                            text="Rechnung 2026", url=LIST),
                      download()])
        steps = doc["services"][0]["steps"]
        self.assertEqual(step_methods(steps[2]),
                         [("wait_user", [{
                             "prompt": "testmanual: fill the unlabeled "
                                       "form field manually, then resume"}])])

    def test_challenge_frame_events_are_skipped(self):
        doc = doc_of([nav(START),
                      click(tag="button", text="Verify",
                            url="https://challenges.cloudflare.com/"
                                "cdn-cgi/challenge-platform/turn"),
                      click(role="link", name="Rechnungen", text="Rechnungen"),
                      nav(LIST),
                      download()])
        steps = doc["services"][0]["steps"]
        self.assertNotIn("Verify", str(doc))
        # The navigation after the (kept) click becomes the goto, and the
        # download wraps that goto (page-load download).
        self.assertEqual(step_methods(steps[2]), [("expect_download", [])])
        self.assertEqual(step_methods(steps[2]["steps"][0]),
                         [("goto", [{"url": LIST}])])

    def test_download_without_preceding_step_gets_manual_trigger(self):
        doc = doc_of([nav(START), download()])
        steps = doc["services"][0]["steps"]
        self.assertEqual(step_methods(steps[2]),
                         [("wait_user", [{
                             "prompt": "testmanual: trigger the download "
                                       "manually, then resume"}])])

    def test_no_start_url_drops_the_goto_skeleton_step(self):
        doc = doc_of([nav(PAGE),
                      click(role="link", name="Rechnungen", text="Rechnungen"),
                      nav(LIST),
                      download()], start_url=None)
        steps = doc["services"][0]["steps"]
        self.assertEqual(step_methods(steps[0]),
                         [("wait_user", [{"prompt": LOGIN_PROMPT}])])

    def test_service_key_is_normalized(self):
        ok, error, text = train_recipe(
            payload([nav(START),
                     click(role="link", name="Rechnungen", text="Rechnungen"),
                     nav(LIST), download()]),
            "Freenet Mobilfunk")
        self.assertTrue(ok, error)
        self.assertEqual(yaml.safe_load(text)["services"][0]["serviceName"],
                         "freenet_mobilfunk")

    def test_start_url_is_sanitized(self):
        doc = doc_of([nav(START),
                      click(role="link", name="Rechnungen", text="Rechnungen"),
                      nav(LIST), download()],
                     start_url="https://portal.example/login?token=secret")
        steps = doc["services"][0]["steps"]
        self.assertEqual(step_methods(steps[0]),
                         [("goto", [{"url": "https://portal.example/login"}])])

    def test_variable_delimiters_in_captured_text_are_rejected(self):
        # Captured text with variable delimiters cannot be a locator (the
        # variable gate would fail on it): the candidate is dropped and the
        # proposal stays valid.
        doc = doc_of([nav(START),
                      click(text="price {{1}}"),
                      click(role="link", name="Rechnungen", text="Rechnungen"),
                      nav(LIST), download()])
        self.assertNotIn("price", str(doc))

    def test_malformed_events_are_skipped_without_crash(self):
        doc = doc_of([nav(START), "garbage", 42, None, {"type": "hover"},
                      click(role="link", name="Rechnungen", text="Rechnungen"),
                      nav(LIST), download()])
        self.assertEqual(doc["services"][0]["serviceName"], "testmanual")

    def test_invalid_inputs_are_results_never_exceptions(self):
        for bad in (None, 42, "trace", {}, {"events": "nope"},
                    {"events": [nav(START)]},  # no download event
                    payload([nav(START)])):
            ok, error, text = train_recipe(bad, "testmanual", START)
            self.assertFalse(ok)
            self.assertTrue(error)
            self.assertIsNone(text)
        # No service name.
        ok, error, text = train_recipe(
            payload([nav(START), click(role="link", name="R", text="R"),
                     nav(LIST), download()]), "  ", START)
        self.assertFalse(ok)
        self.assertIsNone(text)

    def test_unlocatable_click_is_noted_and_download_still_trains(self):
        # The click has no locator candidate: it is skipped and noted, the
        # download keeps a manual wait_user trigger, the proposal is valid.
        doc = doc_of([nav(START), click(tag="div"), download()])
        service = doc["services"][0]
        self.assertIn("click on <div> skipped", service["description"])
        steps = service["steps"]
        self.assertEqual(step_methods(steps[2]),
                         [("wait_user", [{
                             "prompt": "testmanual: trigger the download "
                                       "manually, then resume"}])])


if __name__ == "__main__":
    unittest.main()
