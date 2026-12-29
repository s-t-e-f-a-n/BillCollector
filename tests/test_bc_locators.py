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
    extract_locator_prefix,
    locator_from_candidate,
    prepare_probe_candidate,
    probe,
    validate_probe_methods,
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


class _ChainLocator:
    def __init__(self, calls, matches=1, visible=True):
        self.calls = calls
        self._matches = matches
        self._visible = visible

    def filter(self, **kwargs):
        self.calls.append(("filter", kwargs))
        return self

    @property
    def first(self):
        self.calls.append(("first", None))
        return self

    @property
    def last(self):
        self.calls.append(("last", None))
        return self

    def nth(self, index):
        self.calls.append(("nth", index))
        return self

    def count(self):
        return self._matches

    def is_visible(self, timeout=None):
        return self._visible


class _ChainPage:
    def __init__(self, matches=1, visible=True, with_get_by_id=True):
        self.calls = []
        self._matches = matches
        self._visible = visible
        if with_get_by_id:
            self.get_by_id = self._get_by_id

    def _get_by_id(self, **kwargs):
        self.calls.append(("get_by_id", kwargs))
        return _ChainLocator(self.calls, self._matches, self._visible)

    def get_by_role(self, **kwargs):
        self.calls.append(("get_by_role", kwargs))
        return _ChainLocator(self.calls, self._matches, self._visible)

    def locator(self, selector):
        self.calls.append(("locator", selector))
        return _ChainLocator(self.calls, self._matches, self._visible)


class ChainCandidateTests(unittest.TestCase):
    def test_chain_role_filter_first_resolves_and_probes(self):
        page = _ChainPage(matches=1, visible=True)
        cand = {"methods": [
            {"method": "get_by_role",
             "arguments": [{"role": "link"}, {"name": "PDF"}, {"exact": True}]},
            {"method": "filter", "arguments": [{"has_text": "Rechnung Juli"}]},
            {"method": "first"},
        ]}
        result = probe(page, cand)
        self.assertEqual(result, {"matches": 1, "visible": True})
        self.assertEqual(page.calls, [
            ("get_by_role", {"role": "link", "name": "PDF", "exact": True}),
            ("filter", {"has_text": "Rechnung Juli"}),
            ("first", None),
            ("first", None),
        ])

    def test_property_entries_and_nth_int_arg(self):
        page = _ChainPage(matches=2, visible=True)
        cand = {"methods": [
            {"method": "get_by_role", "arguments": [{"role": "link"}]},
            {"method": "nth", "arguments": [1]},
            {"method": "last"},
        ]}
        loc = locator_from_candidate(page, cand)
        self.assertEqual(loc.count(), 2)
        self.assertEqual(page.calls, [
            ("get_by_role", {"role": "link"}),
            ("nth", 1),
            ("last", None),
        ])

    def test_get_by_id_direct_and_css_fallback(self):
        page = _ChainPage(with_get_by_id=True)
        locator_from_candidate(page, {"methods": [
            {"method": "get_by_id", "arguments": [{"id": "dl-btn"}]},
        ]})
        self.assertEqual(page.calls, [("get_by_id", {"id": "dl-btn"})])

        fallback_page = _ChainPage(with_get_by_id=False)
        locator_from_candidate(fallback_page, {"methods": [
            {"method": "get_by_id", "arguments": [{"id": "a'b\\c"}]},
        ]})
        self.assertEqual(fallback_page.calls, [
            ("locator", "[id='a\\'b\\\\c']"),
        ])

    def test_unknown_method_raises_value_error(self):
        page = _ChainPage()
        with self.assertRaises(ValueError):
            locator_from_candidate(page, {"methods": [
                {"method": "get_by_role", "arguments": [{"role": "link"}]},
                {"method": "not_a_method"},
            ]})

    def test_both_locator_type_and_methods_raises_value_error(self):
        page = _ChainPage()
        with self.assertRaises(ValueError):
            locator_from_candidate(page, {
                "locatorType": "get_by_role",
                "arguments": {"role": "link"},
                "methods": [{"method": "get_by_role", "arguments": [{"role": "link"}]}],
            })

    def test_failing_chain_yields_null_probe_results(self):
        page = _ChainPage()
        result = probe(page, {"methods": [
            {"method": "get_by_role", "arguments": [{"role": "link"}]},
            {"method": "not_a_method"},
        ]})
        self.assertEqual(result, {"matches": None, "visible": None})


class _AllMethods:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        raise AssertionError(f"dynamic attribute dispatch: {name}")

    def _record(self, name, args, kwargs):
        self.calls.append((name, args, kwargs))
        return self

    def locator(self, *args, **kwargs):
        return self._record("locator", args, kwargs)

    def get_by_role(self, *args, **kwargs):
        return self._record("get_by_role", args, kwargs)

    def get_by_label(self, *args, **kwargs):
        return self._record("get_by_label", args, kwargs)

    def get_by_text(self, *args, **kwargs):
        return self._record("get_by_text", args, kwargs)

    def get_by_title(self, *args, **kwargs):
        return self._record("get_by_title", args, kwargs)

    def get_by_placeholder(self, *args, **kwargs):
        return self._record("get_by_placeholder", args, kwargs)

    def get_by_test_id(self, *args, **kwargs):
        return self._record("get_by_test_id", args, kwargs)

    def get_by_id(self, *args, **kwargs):
        return self._record("get_by_id", args, kwargs)

    @property
    def first(self):
        return self._record("first", (), {})

    @property
    def last(self):
        return self._record("last", (), {})

    def nth(self, *args, **kwargs):
        return self._record("nth", args, kwargs)

    def filter(self, *args, **kwargs):
        return self._record("filter", args, kwargs)

    def get(self, *args, **kwargs):
        return self._record("get", args, kwargs)

    @property
    def content_frame(self):
        return self._record("content_frame", (), {})

    def frame_locator(self, *args, **kwargs):
        return self._record("frame_locator", args, kwargs)


class ProbeContractTests(unittest.TestCase):
    def test_prefix_stops_before_actions_and_terminal_methods(self):
        methods = [
            {"method": "get_by_role", "arguments": [{"role": "link"}]},
            {"method": "filter", "arguments": [{"has_text": "PDF"}]},
            {"method": "click"},
            {"method": "fill", "arguments": [{"value": "secret"}]},
        ]
        self.assertEqual(extract_locator_prefix(methods), methods[:2])
        self.assertEqual(extract_locator_prefix([
            {"method": "get_by_role"}, {"method": "count"},
        ]), [{"method": "get_by_role"}])
        self.assertEqual(extract_locator_prefix([
            {"method": "get_by_role"}, {"method": "expect_download"},
        ]), [{"method": "get_by_role"}])

    def test_prefix_rejects_unknown_action_first_and_chain_first(self):
        for methods in (
            [{"method": "evaluate"}],
            [{"method": "click"}],
            [{"method": "first"}],
            [{"method": "get_by_role"}, {"method": "evaluate"}],
            [{"method": "get_by_role"}, {"method": "not_a_method"}],
            [],
        ):
            with self.subTest(methods=methods):
                with self.assertRaises(ValueError):
                    extract_locator_prefix(methods)

    def test_prepare_candidate_truncates_methods_and_preserves_legacy(self):
        methods = [
            {"method": "get_by_role", "arguments": [{"role": "button"}]},
            {"method": "first"},
            {"method": "click"},
        ]
        self.assertEqual(prepare_probe_candidate({"methods": methods}),
                         {"methods": methods[:-1]})
        legacy = {"locatorType": "get_by_role", "arguments": {"role": "link"}}
        self.assertEqual(prepare_probe_candidate(legacy), legacy)
        with self.assertRaises(ValueError):
            prepare_probe_candidate({"locatorType": "get_by_role", "methods": methods})

    def test_all_allowlisted_methods_resolve_without_dynamic_dispatch(self):
        methods = [
            {"method": "locator", "arguments": ["a"]},
            {"method": "get_by_role", "arguments": [{"role": "link"}]},
            {"method": "get_by_label", "arguments": [{"text": "Label"}]},
            {"method": "get_by_text", "arguments": [{"text": "Text"}]},
            {"method": "get_by_title", "arguments": [{"text": "Title"}]},
            {"method": "get_by_placeholder", "arguments": [{"text": "Placeholder"}]},
            {"method": "get_by_test_id", "arguments": [{"test_id": "id"}]},
            {"method": "get_by_id", "arguments": [{"id": "id"}]},
            {"method": "first"},
            {"method": "last"},
            {"method": "nth", "arguments": [0]},
            {"method": "filter", "arguments": [{"has_text": "PDF"}]},
            {"method": "get"},
            {"method": "content_frame"},
            {"method": "frame_locator", "arguments": ["iframe"]},
        ]
        page = _AllMethods()
        locator_from_candidate(page, {"methods": methods})
        self.assertEqual([call[0] for call in page.calls],
                         [entry["method"] for entry in methods])

    def test_runner_rejects_unsafe_chains_before_any_resolution(self):
        for name in (
            "click", "fill", "press", "goto", "close", "count",
            "is_visible", "inner_text", "login", "expect_download",
            "download_all", "evaluate", "not_a_method", "_private",
        ):
            with self.subTest(name=name):
                page = _AllMethods()
                with self.assertRaises(ValueError) as caught:
                    locator_from_candidate(page, {"methods": [
                        {"method": "get_by_role", "arguments": [{"role": "link"}]},
                        {"method": name, "arguments": [{"value": "do-not-leak"}]},
                    ]})
                self.assertEqual(page.calls, [])
                self.assertNotIn("do-not-leak", str(caught.exception))

    def test_validate_probe_methods_rejects_terminal_read_only_methods(self):
        with self.assertRaises(ValueError):
            validate_probe_methods([
                {"method": "get_by_role"}, {"method": "is_visible"},
            ])


if __name__ == "__main__":
    unittest.main()
