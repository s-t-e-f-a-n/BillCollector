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

from billcollector.recipes import GOTO_CONTRACT_ERROR  # noqa: E402
from billcollector.recipes import validate_recipe  # noqa: E402
from billcollector.trainer import (  # noqa: E402
    _map_events,
    train_recipe,
    train_recipe_candidates,
)

START = "https://portal.example/login"
PAGE = "https://portal.example/konto"
LIST = "https://portal.example/rechnungen"
LOGIN_PROMPT = "testmanual: log in manually (pass any challenge), then resume"


def nav(url, ts=1.0, elements=None):
    return {"type": "navigation", "url": url, "title": None, "ts": ts,
            "elements": [] if elements is None else elements}


def el(tag="a", role=None, name=None, label=None, text="", url=PAGE,
       id=None, href=None):
    out = {"tag": tag, "role": role, "name": name, "label": label,
           "text": text, "url": url, "rect": None}
    if id is not None:
        out["id"] = id
    if href is not None:
        out["href"] = href
    return out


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
        # Capture started at START with credential fills recorded: no redundant
        # wait_user login step is emitted.
        self.assertEqual(step_methods(steps[0]), [("goto", [{"url": START}])])
        # The navigation-triggering click is replaced by a goto (the
        # sanitized URL is stable while the session cookie is valid).
        self.assertEqual(step_methods(steps[1]), [("goto", [{"url": LIST}])])
        # The credential fields map by label keyword (VARIABLE_LABELS).
        self.assertEqual(step_methods(steps[2]),
                         [("get_by_label", [{"text": "E-Mail-Adresse"},
                                            {"exact": True}]),
                          ("fill", [{"value": "{{USERNAME}}"}])])
        self.assertEqual(step_methods(steps[3]),
                         [("get_by_label", [{"text": "Passwort"},
                                            {"exact": True}]),
                          ("fill", [{"value": "{{PASSWORD}}"}])])
        self.assertEqual(step_methods(steps[4]),
                         [("get_by_role", [{"role": "button"},
                                           {"name": "Anmelden"},
                                           {"exact": True}]),
                          ("click", [])])
        # The download-triggering click is wrapped in expect_download.
        self.assertEqual(step_methods(steps[5]), [("expect_download", [])])
        nested = steps[5]["steps"][0]
        self.assertEqual(step_methods(nested),
                         [("get_by_text", [{"text": "Rechnung 2026"},
                                           {"exact": True}]),
                          ("click", [])])
        self.assertEqual(nested["step"], steps[5]["step"] + 1)
        # The recipe closes like the shipped recipes.
        self.assertEqual(step_methods(steps[6]), [("close", [])])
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
        self.assertEqual(step_methods(steps[1]),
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
        self.assertEqual(step_methods(steps[1]),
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
        self.assertEqual(step_methods(steps[1]), [("expect_download", [])])
        self.assertEqual(step_methods(steps[1]["steps"][0]),
                         [("goto", [{"url": LIST}])])

    def test_download_without_preceding_step_gets_manual_trigger(self):
        doc = doc_of([nav(START), download()])
        steps = doc["services"][0]["steps"]
        self.assertEqual(step_methods(steps[1]),
                         [("wait_user", [{
                             "prompt": "testmanual: trigger the download "
                                       "manually, then resume"}])])

    def test_no_start_url_falls_back_to_the_capture_start_page(self):
        doc = doc_of([nav(PAGE),
                      click(role="link", name="Rechnungen", text="Rechnungen"),
                      nav(LIST),
                      download()], start_url=None)
        service = doc["services"][0]
        steps = service["steps"]
        # The skeleton goto is the capture start page (the first navigation
        # record; the index-0 record is not also a step) and the fallback is
        # noted in the description.
        self.assertEqual(step_methods(steps[0]), [("goto", [{"url": PAGE}])])
        self.assertEqual(step_methods(steps[1]), [("expect_download", [])])
        self.assertEqual(
            service["description"],
            "Generated from manual capture (run 7) - review, then save to activate",
        )

    def test_pre_capture_login_emits_wait_user(self):
        # Capture attached on PAGE (different from START) with no credential
        # fills: pre-capture manual login/challenge occurred, so wait_user is kept.
        doc = doc_of([nav(PAGE),
                      click(role="link", name="Rechnungen", text="Rechnungen"),
                      nav(LIST),
                      download()], start_url=START)
        steps = doc["services"][0]["steps"]
        self.assertEqual(step_methods(steps[0]), [("goto", [{"url": START}])])
        self.assertEqual(step_methods(steps[1]),
                         [("wait_user", [{"prompt": LOGIN_PROMPT}])])

    def test_trace_start_url_is_used_when_no_explicit_start_url(self):
        trace = payload([nav(PAGE),
                         click(role="link", name="Rechnungen",
                               text="Rechnungen"),
                         nav(LIST), download()])
        trace["start_url"] = "https://portal.example/portal?token=secret"
        ok, error, text = train_recipe(trace, "testmanual")
        self.assertTrue(ok, error)
        service = yaml.safe_load(text)["services"][0]
        # The trace's own start record (the session's start page, sanitized)
        # wins over the capture start page, without the fallback note.
        self.assertEqual(step_methods(service["steps"][0]),
                         [("goto", [{"url": "https://portal.example/portal"}])])
        self.assertNotIn("capture start page", service["description"])

    def test_explicit_start_url_wins_over_trace_start_url(self):
        trace = payload([nav(PAGE),
                         click(role="link", name="Rechnungen",
                               text="Rechnungen"),
                         nav(LIST), download()])
        trace["start_url"] = PAGE
        ok, error, text = train_recipe(trace, "testmanual", START)
        self.assertTrue(ok, error)
        service = yaml.safe_load(text)["services"][0]
        self.assertEqual(step_methods(service["steps"][0]),
                         [("goto", [{"url": START}])])

    def test_attach_page_navigation_is_not_duplicated(self):
        # The session attached on a blank tab and its first real navigation
        # is the capture start page: the skeleton goto covers it, so the
        # mapped navigation to the same page is dropped, not repeated.
        doc = doc_of([nav("about:blank"),
                      nav(PAGE),
                      click(role="link", name="Rechnungen", text="Rechnungen"),
                      nav(LIST),
                      download()], start_url=None)
        service = doc["services"][0]
        steps = service["steps"]
        top_gotos = [s for s in steps
                     if any(m.get("method") == "goto"
                            for m in s.get("methods", []))]
        self.assertEqual(len(top_gotos), 1)
        self.assertEqual(step_methods(top_gotos[0]),
                         [("goto", [{"url": PAGE}])])
        self.assertEqual(
            service["description"],
            "Generated from manual capture (run 7) - review, then save to activate",
        )

    def test_challenge_navigation_is_not_the_start_page(self):
        challenge = ("https://challenges.cloudflare.com/"
                     "cdn-cgi/challenge-platform/turn")
        doc = doc_of([nav("about:blank"),
                      nav(challenge),
                      nav(PAGE),
                      click(role="link", name="Rechnungen",
                            text="Rechnungen"),
                      nav(LIST),
                      download()], start_url=None)
        service = doc["services"][0]
        steps = service["steps"]
        # The first replayable non-challenge navigation is the start page.
        self.assertEqual(step_methods(steps[0]), [("goto", [{"url": PAGE}])])
        self.assertNotIn("challenges.cloudflare.com", str(doc))
        self.assertEqual(
            service["description"],
            "Generated from manual capture (run 7) - review, then save to activate",
        )

    def test_trace_without_navigation_fails_the_goto_contract(self):
        # No navigation record and no start URL: there is no capture start
        # page to fall back to, so the proposal would have no goto skeleton -
        # the goto-first contract rejects it at the gate (the recipe editor
        # offers the prepend repair instead of a goto-less proposal).
        ok, error, text = train_recipe(
            payload([click(tag="a", text="Rechnung 2026", url=LIST),
                     download()]), "testmanual", None)
        self.assertFalse(ok)
        self.assertIsNone(text)
        self.assertIn(GOTO_CONTRACT_ERROR, error)
        self.assertIn("first step is not a goto", error)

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
        self.assertEqual(
            service["description"],
            "Generated from manual capture (run 7) - review, then save to activate",
        )
        steps = service["steps"]
        self.assertEqual(step_methods(steps[1]),
                         [("wait_user", [{
                             "prompt": "testmanual: trigger the download "
                                       "manually, then resume"}])])


MARKER = {"success": {"role": "link", "name": "Mein Konto", "exact": True},
          "max_failures": 2}


def login_events():
    """A vodafone-style login capture: consent, credentials, a submit click
    that triggers the post-login navigation, then the download."""
    return [nav(START),
            click(role="button", name="Zustimmen", text="Zustimmen",
                  url=START),
            change(tag="input", label="E-Mail-Adresse", url=START),
            change(tag="input", label="Passwort", url=START),
            click(role="button", name="Anmelden", text="Anmelden",
                  url=START),
            nav(LIST),
            click(tag="a", text="Rechnung 2026", url=LIST),
            download()]


def terminal_fill_events():
    """An input-triggered login: credentials then a navigation, no submit
    click (the last fill submits)."""
    return [nav(START),
            change(tag="input", label="E-Mail-Adresse", url=START),
            change(tag="input", label="Passwort", url=START),
            nav(LIST),
            click(tag="a", text="Rechnung 2026", url=LIST),
            download()]


def login_step_of(doc):
    for step in doc["services"][0]["steps"]:
        if any(m.get("method") == "login" for m in step.get("methods", [])):
            return step
    return None


class TrainerLoginTests(unittest.TestCase):
    def test_login_block_replaces_wait_user(self):
        ok, error, text = train_recipe(payload(login_events()),
                                       "kabeldeutschland", START,
                                       login=MARKER)
        self.assertTrue(ok, error)
        doc = yaml.safe_load(text)
        steps = doc["services"][0]["steps"]
        # No wait_user anywhere: the login block replaced the skeleton step.
        self.assertFalse(any("wait_user" in [m["method"] for m in s["methods"]]
                             for s in steps))
        login = login_step_of(doc)
        self.assertIsNotNone(login)
        # The pre-section consent click stays before the login block.
        self.assertEqual(steps[1]["methods"][-1]["method"], "click")
        self.assertEqual(steps[1]["description"], "Click Zustimmen")
        self.assertEqual(steps[2], login)
        # The login block carries the success locator and the budget option.
        arguments = login["methods"][0]["arguments"]
        self.assertEqual(arguments[0], {"success": MARKER["success"]})
        self.assertEqual(arguments[1], {"max_failures": 2})
        # Two credential preparations, then the submit click.
        self.assertEqual(len(login["steps"]), 2)
        self.assertEqual(login["steps"][0]["methods"][-1]["arguments"],
                         [{"value": "{{USERNAME}}"}])
        self.assertEqual(login["steps"][1]["methods"][-1]["arguments"],
                         [{"value": "{{PASSWORD}}"}])
        self.assertEqual(login["submit"]["methods"][-1]["method"], "click")
        self.assertIn("Anmelden", str(login["submit"]))
        # The download trigger after the login is still wrapped.
        wrapped = [s for s in steps
                   if any(m["method"] == "expect_download"
                          for m in s["methods"])]
        self.assertEqual(len(wrapped), 1)
        # The closing step is the close.
        self.assertEqual(steps[-1]["methods"], [{"method": "close"}])

    def test_submit_click_that_navigates_is_a_click_submit(self):
        # The submit click triggered the post-login navigation: it is kept as
        # a click submit (via the navigation's origin_click), not misread as a
        # terminal-fill submit, and no separate goto for that navigation is
        # emitted (the submit performs it).
        ok, error, text = train_recipe(payload(login_events()), "svc", START,
                                       login=MARKER)
        self.assertTrue(ok, error)
        login = login_step_of(yaml.safe_load(text))
        self.assertEqual(login["submit"]["methods"][-1]["method"], "click")
        doc = yaml.safe_load(text)
        self.assertFalse(any(s.get("description", "").startswith("Navigate")
                             and LIST in str(s.get("methods", []))
                             for s in doc["services"][0]["steps"]))

    def test_no_marker_omits_redundant_wait_user_when_credentials_captured(self):
        ok, error, text = train_recipe(payload(login_events()), "svc", START)
        self.assertTrue(ok, error)
        doc = yaml.safe_load(text)
        self.assertIsNone(login_step_of(doc))
        self.assertFalse(any("wait_user" in [m["method"] for m in s["methods"]]
                             for s in doc["services"][0]["steps"]))

    def test_marker_without_credential_fill_keeps_wait_user(self):
        events = [nav(START),
                  click(tag="a", text="Rechnung 2026", url=LIST),
                  download()]
        ok, error, text = train_recipe(payload(events), "svc", START,
                                       login=MARKER)
        self.assertTrue(ok, error)
        doc = yaml.safe_load(text)
        self.assertIsNone(login_step_of(doc))
        self.assertTrue(any("wait_user" in [m["method"] for m in s["methods"]]
                            for s in doc["services"][0]["steps"]))
        self.assertEqual(
            doc["services"][0]["description"],
            "Generated from manual capture (run 7) - review, then save to activate",
        )

    def test_invalid_marker_rejected_before_proposal(self):
        for marker in ({}, {"success": "nope"},
                       {"success": {"role": "link", "bogus": "x"}},
                       {"success": {"selector": "#a"}, "max_failures": 0}):
            ok, error, text = train_recipe(payload(login_events()), "svc",
                                           START, login=marker)
            self.assertFalse(ok)
            self.assertTrue(error)
            self.assertIsNone(text)

    def test_terminal_fill_submit(self):
        ok, error, text = train_recipe(payload(terminal_fill_events()), "svc",
                                       START, login={"success": {
                                           "selector": "#account"}})
        self.assertTrue(ok, error)
        login = login_step_of(yaml.safe_load(text))
        self.assertIsNotNone(login)
        # One preparation (the username), the password fill is the submit.
        self.assertEqual(len(login["steps"]), 1)
        self.assertEqual(login["steps"][0]["methods"][-1]["arguments"],
                         [{"value": "{{USERNAME}}"}])
        self.assertEqual(login["submit"]["methods"][-1]["method"], "fill")
        self.assertEqual(login["submit"]["methods"][-1]["arguments"],
                         [{"value": "{{PASSWORD}}"}])
        vok, verror, _ = validate_recipe(text)
        self.assertTrue(vok, verror)

    def test_challenge_events_skipped_with_login(self):
        events = [nav(START),
                  click(tag="button", text="Verify",
                        url="https://challenges.cloudflare.com/"
                            "cdn-cgi/challenge-platform/turn"),
                  change(tag="input", label="E-Mail-Adresse", url=START),
                  change(tag="input", label="Passwort", url=START),
                  click(role="button", name="Anmelden", text="Anmelden",
                        url=START),
                  nav(LIST),
                  click(tag="a", text="Rechnung 2026", url=LIST),
                  download()]
        ok, error, text = train_recipe(payload(events), "svc", START,
                                       login=MARKER)
        self.assertTrue(ok, error)
        doc = yaml.safe_load(text)
        self.assertNotIn("Verify", str(doc))
        self.assertIsNotNone(login_step_of(doc))


class TrainerStructuralLadderTests(unittest.TestCase):
    def test_click_with_id_prefers_get_by_id_over_role_and_text(self):
        events = [
            nav(START),
            click(tag="button", role="button", name="Download", text="Download",
                  id="dl-btn", url=LIST),
            download(),
        ]
        ok, error, text = train_recipe(payload(events), "svc", START)
        self.assertTrue(ok, error)
        doc = yaml.safe_load(text)
        wrapped = [s for s in doc["services"][0]["steps"]
                   if any(m["method"] == "expect_download" for m in s["methods"])][0]
        self.assertEqual(wrapped["steps"][0]["methods"][0], {
            "method": "get_by_id", "arguments": [{"id": "dl-btn"}],
        })

    def test_link_href_uses_raw_relative_and_strips_query_and_fragment(self):
        events = [
            nav(START),
            click(tag="a", role="link", name="PDF", text="PDF",
                  href="/bills/2026-07.pdf?token=secret#top", url=LIST),
            download(),
        ]
        ok, error, text = train_recipe(payload(events), "svc", START)
        self.assertTrue(ok, error)
        doc = yaml.safe_load(text)
        wrapped = [s for s in doc["services"][0]["steps"]
                   if any(m["method"] == "expect_download" for m in s["methods"])][0]
        self.assertEqual(wrapped["steps"][0]["methods"][0], {
            "method": "locator",
            "arguments": [{"selector": "a[href='/bills/2026-07.pdf']"}],
        })
        self.assertNotIn("secret", text)
        self.assertNotIn("#top", text)

    def test_non_link_skips_href_rung(self):
        events = [
            nav(START),
            click(tag="button", role="button", name="Download", text="Download",
                  href="/ignored.pdf", url=LIST),
            download(),
        ]
        ok, error, candidates = train_recipe_candidates(payload(events), "svc", START)
        self.assertTrue(ok, error)
        rungs = [c["rung"] for c in candidates]
        self.assertNotIn("structural_href", rungs)
        self.assertEqual(rungs[0], "role")

    def test_fill_with_id_prefers_get_by_id(self):
        events = [
            nav(START),
            change(tag="input", label="E-Mail-Adresse", name="email",
                   id="user-email", url=START),
            click(tag="a", text="Rechnung", url=LIST),
            download(),
        ]
        ok, error, text = train_recipe(payload(events), "svc", START)
        self.assertTrue(ok, error)
        doc = yaml.safe_load(text)
        fill_steps = [s for s in doc["services"][0]["steps"]
                      if any(m["method"] == "fill" for m in s["methods"])]
        self.assertEqual(len(fill_steps), 1)
        self.assertEqual(fill_steps[0]["methods"][0], {
            "method": "get_by_id", "arguments": [{"id": "user-email"}],
        })

    def test_same_role_links_disambiguate_with_filter_and_first(self):
        scan = [
            {"role": "link", "name": "PDF"},
            {"role": "link", "name": "PDF"},
        ]
        events = [
            nav(START, elements=[{"role": "link", "name": "OnlyOne"}]),
            nav(LIST, elements=scan),
            click(tag="a", role="link", name="PDF", text="Rechnung Juli",
                  url=LIST),
            download(),
        ]
        ok, error, text = train_recipe(payload(events), "svc", START)
        self.assertTrue(ok, error)
        doc = yaml.safe_load(text)
        wrapped = [s for s in doc["services"][0]["steps"]
                   if any(m["method"] == "expect_download" for m in s["methods"])][0]
        self.assertEqual(wrapped["steps"][0]["methods"][:3], [
            {"method": "get_by_role",
             "arguments": [{"role": "link"}, {"name": "PDF"}, {"exact": True}]},
            {"method": "filter", "arguments": [{"has_text": "Rechnung Juli"}]},
            {"method": "first"},
        ])

    def test_unique_role_stays_plain_role_rung(self):
        events = [
            nav(LIST, elements=[{"role": "link", "name": "PDF"}]),
            click(tag="a", role="link", name="PDF", text="Rechnung Juli",
                  url=LIST),
            download(),
        ]
        ok, error, candidates = train_recipe_candidates(payload(events), "svc", START)
        self.assertTrue(ok, error)
        self.assertEqual(candidates[0]["rung"], "role")
        self.assertEqual(len(candidates[0]["methods"]), 1)

    def test_alternatives_hold_full_ladder_and_candidates_align_with_proposal(self):
        scan = [{"role": "link", "name": "PDF"}, {"role": "link", "name": "PDF"}]
        events = [
            nav(START, elements=[]),
            change(tag="input", label="E-Mail-Adresse", name="user",
                   id="email-id", url=START),
            nav(LIST, elements=scan),
            click(tag="a", role="link", name="PDF", label="PDF label",
                  text="Rechnung Juli", id="pdf-1",
                  href="/bills/july.pdf?x=1", url=LIST),
            download(),
        ]
        items, _notes = _map_events(events, "svc")
        click_item = [it for it in items if it["kind"] == "click"][0]
        self.assertEqual(
            [tag for tag, _ in click_item["ladder"]],
            ["structural_id", "structural_href", "disambiguation", "label", "text"],
        )
        self.assertEqual(
            click_item["alternatives"],
            [methods for _tag, methods in click_item["ladder"]],
        )
        fill_item = [it for it in items if it["kind"] == "fill"][0]
        self.assertEqual(
            [tag for tag, _ in fill_item["ladder"]],
            ["structural_id", "label", "textbox"],
        )
        self.assertEqual(
            fill_item["alternatives"],
            [methods for _tag, methods in fill_item["ladder"]],
        )

        ok_r, err_r, text = train_recipe(payload(events), "svc", START)
        self.assertTrue(ok_r, err_r)
        ok_c, err_c, candidates = train_recipe_candidates(payload(events), "svc", START)
        self.assertTrue(ok_c, err_c)
        self.assertTrue(all(c["source"] == "trainer" for c in candidates))

        doc = yaml.safe_load(text)
        steps_by_num = {}
        for s in doc["services"][0]["steps"]:
            steps_by_num[s["step"]] = s
            for sub in s.get("steps") or []:
                steps_by_num[sub["step"]] = sub
        by_step = {}
        for row in candidates:
            by_step.setdefault(row["step"], []).append(row)

        self.assertEqual(len(by_step), 2)
        for step_num, rows in by_step.items():
            step_methods = steps_by_num[step_num]["methods"]
            loc_methods = [m for m in step_methods
                           if m["method"] not in ("click", "fill")]
            self.assertEqual(rows[0]["methods"], loc_methods)

    def test_sanitize_capture_url_preserves_routing_params_and_strips_secrets(self):
        from billcollector.redaction import sanitize_capture_url
        sap = (
            "https://online-service.suewag.de/sap/bc/ui5_ui5/sap/"
            "zisuumc_b2c_pri/index.html"
            "?CompanyID=SUEWAG&sap-client=001&sap-language=EN"
            "&token=secret123&code=abc&email=a@b.de#/home"
        )
        cleaned = sanitize_capture_url(sap)
        self.assertEqual(
            cleaned,
            "https://online-service.suewag.de/sap/bc/ui5_ui5/sap/"
            "zisuumc_b2c_pri/index.html"
            "?CompanyID=SUEWAG&sap-client=001&sap-language=EN",
        )

    def test_login_submit_click_after_fill_is_not_replaced_by_goto(self):
        doc = doc_of(login_events(), start_url=START)
        steps = doc["services"][0]["steps"]
        methods_list = [step_methods(s) for s in steps]
        # The Anmelden submit click after Passwort fill must stay a click,
        # not be replaced by a goto to LIST.
        self.assertTrue(
            any(
                m[0][0] == "get_by_role"
                and {"name": "Anmelden"} in m[0][1]
                and m[-1][0] == "click"
                for m in methods_list
            ),
            f"Expected Anmelden submit click to be preserved, got {methods_list}",
        )

    def test_same_url_spa_navigation_preserves_triggering_click(self):
        spa_url = (
            "https://online-service.suewag.de/sap/bc/ui5_ui5/sap/"
            "zisuumc_b2c_pri/index.html?CompanyID=SUEWAG&sap-client=001"
        )
        events = [
            nav(spa_url),
            click(tag="a", role="link", name="Letzte Rechnungen anzeigen",
                  text="Letzte Rechnungen anzeigen", url=spa_url),
            nav(spa_url),
            click(tag="span", id="__icon6-__xmlview2--invoiceTable-0",
                  url=spa_url),
            download(),
        ]
        doc = doc_of(events, start_url=spa_url)
        steps = doc["services"][0]["steps"]
        methods_list = [step_methods(s) for s in steps]
        # The SPA link click must stay a click (not become a duplicate goto).
        self.assertTrue(
            any(
                m[0][0] == "get_by_role"
                and {"name": "Letzte Rechnungen anzeigen"} in m[0][1]
                and m[-1][0] == "click"
                for m in methods_list
            ),
            f"Expected SPA link click to be preserved, got {methods_list}",
        )
        goto_steps = [m for m in methods_list if m[0][0] == "goto"]
        self.assertEqual(len(goto_steps), 1)

    def test_auto_graceful_and_explicit_graceful_clicks(self):
        popup_click = click(tag="button", id="__button13", url=LIST)
        popup_click["graceful"] = True
        events = [
            nav(START),
            click(tag="div", id="usercentrics-root", url=START),
            click(tag="button", text="×", url=START),
            popup_click,
            click(tag="a", role="link", name="Rechnung 2026",
                  text="Rechnung 2026", url=LIST),
            download(),
        ]
        doc = doc_of(events, start_url=START)
        steps = doc["services"][0]["steps"]
        graceful_steps = [s for s in steps if s.get("graceful") is True]
        self.assertEqual(len(graceful_steps), 3, f"Got steps: {steps}")
        graceful_str = str(graceful_steps)
        self.assertIn("usercentrics-root", graceful_str)
        self.assertIn("×", graceful_str)
        self.assertIn("__button13", graceful_str)

    def test_oauth2_redirect_is_not_replayed_as_goto(self):
        oauth_url = (
            "https://accounts.login.idm.telekom.com/oauth2/auth"
            "?max_age=1800&scope=openid&response_type=code"
        )
        events = [
            nav("https://www.telekom.de"),
            click(tag="a", role="link", name="Login", text="Login",
                  url="https://www.telekom.de"),
            nav(oauth_url),
            change(tag="input", label="Benutzername", url=oauth_url),
            click(tag="button", id="pw_submit", text="Weiter", url=oauth_url),
            download(),
        ]
        doc = doc_of(events, start_url="https://www.telekom.de")
        steps = doc["services"][0]["steps"]
        methods_list = [step_methods(s) for s in steps]
        # Must NOT emit a goto to /oauth2/auth; must keep the Login click.
        self.assertNotIn("oauth2/auth", str(doc))
        self.assertTrue(
            any(
                m[0][0] == "get_by_role"
                and {"name": "Login"} in m[0][1]
                and m[-1][0] == "click"
                for m in methods_list
            ),
            f"Expected Login click to be preserved, got {methods_list}",
        )


if __name__ == "__main__":
    unittest.main()
