# -*- coding: utf-8 -*-
"""Unit tests for the shared locator resolver (recipe-repair Task 1).

These tests use stub pages and locators only; no browser, no Playwright
runtime, and no network are required.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector.interrupt import RunInterrupted  # noqa: E402
from billcollector.locators import (  # noqa: E402
    locator_from_candidate,
    probe,
)


class FakeLocator:
    def __init__(self, count=1, visible=True, error=None):
        self.count_value = count
        self.visible_value = visible
        self.error = error
        self.count_calls = 0
        self.visible_calls = 0

    @property
    def first(self):
        return self

    def count(self):
        self.count_calls += 1
        if self.error is not None:
            raise self.error
        return self.count_value

    def is_visible(self):
        self.visible_calls += 1
        if self.error is not None:
            raise self.error
        return self.visible_value


class FakePage:
    def __init__(self, locator=None):
        self.calls = []
        self.current_locator = locator or FakeLocator()

    def _make(self, name):
        def call(**kwargs):
            self.calls.append((name, kwargs))
            return self.current_locator

        return call

    def get_by_role(self, **kwargs):
        return self._make("get_by_role")(**kwargs)

    def get_by_text(self, **kwargs):
        return self._make("get_by_text")(**kwargs)

    def get_by_label(self, **kwargs):
        return self._make("get_by_label")(**kwargs)

    def get_by_title(self, **kwargs):
        return self._make("get_by_title")(**kwargs)

    def get_by_id(self, **kwargs):
        return self._make("get_by_id")(**kwargs)

    def locator(self, selector):
        self.calls.append(("locator", selector))
        return self.current_locator


class LocatorFromCandidateTests(unittest.TestCase):
    def test_get_by_role_maps_to_page_get_by_role(self):
        page = FakePage()
        candidate = {"locatorType": "get_by_role",
                     "arguments": {"role": "link", "name": "Postfach",
                                   "exact": True}}
        locator = locator_from_candidate(page, candidate)
        self.assertIs(locator, page.current_locator)
        self.assertEqual(page.calls, [
            ("get_by_role", {"role": "link", "name": "Postfach",
                             "exact": True})
        ])

    def test_get_by_text_maps_to_page_get_by_text(self):
        page = FakePage()
        candidate = {"locatorType": "get_by_text",
                     "arguments": {"text": "Postfach", "exact": True}}
        locator_from_candidate(page, candidate)
        self.assertEqual(page.calls, [
            ("get_by_text", {"text": "Postfach", "exact": True})
        ])

    def test_get_by_label_maps_to_page_get_by_label(self):
        page = FakePage()
        candidate = {"locatorType": "get_by_label",
                     "arguments": {"text": "OTP", "exact": True}}
        locator_from_candidate(page, candidate)
        self.assertEqual(page.calls, [
            ("get_by_label", {"text": "OTP", "exact": True})
        ])

    def test_get_by_title_maps_to_page_get_by_title(self):
        page = FakePage()
        candidate = {"locatorType": "get_by_title",
                     "arguments": {"text": "Menu", "exact": True}}
        locator_from_candidate(page, candidate)
        self.assertEqual(page.calls, [
            ("get_by_title", {"text": "Menu", "exact": True})
        ])

    def test_get_by_id_maps_to_page_get_by_id(self):
        page = FakePage()
        candidate = {"locatorType": "get_by_id", "arguments": {"id": "otp"}}
        locator_from_candidate(page, candidate)
        self.assertEqual(page.calls, [("get_by_id", {"id": "otp"})])

    def test_locator_uses_selector(self):
        page = FakePage()
        candidate = {"locatorType": "locator",
                     "arguments": {"selector": "a[href='/postfach']"}}
        locator_from_candidate(page, candidate)
        self.assertEqual(page.calls,
                         [("locator", "a[href='/postfach']")])

    def test_empty_arguments_are_permitted_for_get_by_types(self):
        page = FakePage()
        candidate = {"locatorType": "get_by_role", "arguments": {}}
        locator_from_candidate(page, candidate)
        self.assertEqual(page.calls, [("get_by_role", {})])

    def test_unknown_locator_type_raises_value_error(self):
        page = FakePage()
        with self.assertRaises(ValueError):
            locator_from_candidate(page, {
                "locatorType": "get_by_placeholder",
                "arguments": {"text": "x"},
            })

    def test_non_dict_candidate_raises_value_error(self):
        with self.assertRaises(ValueError):
            locator_from_candidate(FakePage(), "get_by_role")

    def test_missing_locator_type_raises_value_error(self):
        with self.assertRaises(ValueError):
            locator_from_candidate(FakePage(), {"arguments": {}})

    def test_non_dict_arguments_raise_value_error(self):
        with self.assertRaises(ValueError):
            locator_from_candidate(FakePage(), {
                "locatorType": "get_by_role",
                "arguments": ["role", "link"],
            })

    def test_locator_candidate_without_selector_raises_value_error(self):
        with self.assertRaises(ValueError):
            locator_from_candidate(FakePage(), {
                "locatorType": "locator",
                "arguments": {},
            })


class ProbeTests(unittest.TestCase):
    def test_probe_returns_count_and_visible(self):
        page = FakePage(FakeLocator(count=2, visible=True))
        result = probe(page, {"locatorType": "get_by_role",
                              "arguments": {"role": "link"}})
        self.assertEqual(result, {"matches": 2, "visible": True})
        self.assertEqual(page.current_locator.count_calls, 1)
        self.assertEqual(page.current_locator.visible_calls, 1)

    def test_probe_zero_matches_reports_not_visible(self):
        page = FakePage(FakeLocator(count=0, visible=False))
        result = probe(page, {"locatorType": "locator",
                              "arguments": {"selector": "a"}})
        self.assertEqual(result, {"matches": 0, "visible": False})

    def test_probe_locator_failure_returns_nulls(self):
        page = FakePage(FakeLocator(error=RuntimeError("locator failed")))
        result = probe(page, {"locatorType": "get_by_role",
                              "arguments": {"role": "link"}})
        self.assertEqual(result, {"matches": None, "visible": None})

    def test_probe_count_failure_returns_nulls(self):
        page = FakePage()
        page.current_locator.count = lambda: (_ for _ in ()).throw(RuntimeError("no"))
        result = probe(page, {"locatorType": "get_by_role",
                              "arguments": {"role": "link"}})
        self.assertEqual(result, {"matches": None, "visible": None})

    def test_probe_unknown_locator_type_returns_nulls(self):
        page = FakePage()
        result = probe(page, {"locatorType": "bogus", "arguments": {}})
        self.assertEqual(result, {"matches": None, "visible": None})

    def test_probe_propagates_run_interrupted(self):
        page = FakePage()
        page.get_by_role = lambda **kwargs: (
            _ for _ in ()).throw(RunInterrupted())
        with self.assertRaises(RunInterrupted):
            probe(page, {"locatorType": "get_by_role",
                         "arguments": {"role": "link"}})


if __name__ == "__main__":
    unittest.main()
