# -*- coding: utf-8 -*-
"""Unit tests for the interactive-element scan in ``pagestate``.

The scan's candidate loop is exercised against a stub page whose
``evaluate`` returns a fixed element list (no browser, no MutationObserver
wait). The focus is on the structural candidates (``get_by_id`` and the
href-based ``locator`` candidate) and their dedup behavior.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector.pagestate import PageState  # noqa: E402


def _element(**overrides):
    base = {
        "tag": "a",
        "innerText": "",
        "computedText": "",
        "ariaLabel": "",
        "title": "",
        "placeholder": "",
        "id": "",
        "onclick": "",
        "contenteditable": False,
        "href": "",
        "inputType": "",
        "value": "",
        "labelText": "",
        "rect": {"x": 0, "y": 0, "w": 10, "h": 10},
    }
    base.update(overrides)
    return base


class FakePage:
    def __init__(self, elements):
        self.elements = elements

    def evaluate(self, script):
        if "MutationObserver" in script:
            return True
        return self.elements


class PageStateScanTests(unittest.TestCase):
    def _scan(self, elements):
        return PageState("svc", 1, FakePage(elements)).interactive_elements

    def test_structural_candidates_are_appended_after_the_existing_ones(self):
        elements = self._scan([
            _element(innerText="Postfach",
                     href="/kunde/pages/postfach/postfach.html",
                     id="postfach-link"),
        ])
        self.assertEqual(
            [entry["locator"]["locatorType"] for entry in elements],
            ["get_by_role", "get_by_text", "get_by_id", "locator"])
        self.assertEqual([entry["name"] for entry in elements],
                         ["Postfach"] * 4)
        id_entry = elements[2]
        self.assertEqual(id_entry["locator"],
                         {"locatorType": "get_by_id",
                          "arguments": {"id": "postfach-link"}})
        self.assertEqual(id_entry["id"], "postfach-link")
        href_entry = elements[3]
        self.assertEqual(href_entry["locator"],
                         {"locatorType": "locator",
                          "arguments": {"selector":
                                        "a[href='/kunde/pages/postfach/"
                                        "postfach.html']"}})
        self.assertEqual(href_entry["url"],
                         "/kunde/pages/postfach/postfach.html")

    def test_duplicate_names_dedup_existing_but_not_structural_candidates(self):
        elements = self._scan([
            _element(innerText="Postfach",
                     href="/kunde/pages/postfach/postfach.html",
                     id="postfach-a"),
            _element(innerText="Postfach",
                     href="/kunde/pages/postfach/postfach-2.html",
                     id="postfach-b"),
        ])
        self.assertEqual(
            [entry["locator"]["locatorType"] for entry in elements],
            ["get_by_role", "get_by_text", "get_by_id", "locator",
             "get_by_id", "locator"])
        self.assertEqual([entry["locator"]["arguments"].get("id")
                          for entry in elements
                          if entry["locator"]["locatorType"] == "get_by_id"],
                         ["postfach-a", "postfach-b"])
        self.assertEqual([entry["locator"]["arguments"].get("selector")
                          for entry in elements
                          if entry["locator"]["locatorType"] == "locator"],
                         ["a[href='/kunde/pages/postfach/postfach.html']",
                          "a[href='/kunde/pages/postfach/postfach-2.html']"])

    def test_structural_candidates_are_deduped_by_handle(self):
        elements = self._scan([
            _element(innerText="First",
                     href="/kunde/pages/postfach/postfach.html",
                     id="shared"),
            _element(innerText="Second",
                     href="/kunde/pages/postfach/postfach.html",
                     id="shared"),
        ])
        self.assertEqual(
            [entry["locator"]["locatorType"] for entry in elements],
            ["get_by_role", "get_by_text", "get_by_id", "locator",
             "get_by_role", "get_by_text"])

    def test_href_quotes_are_css_escaped(self):
        elements = self._scan([
            _element(innerText="Odd",
                     href="/kunde/'quote'",
                     id="odd"),
        ])
        locator_entries = [
            entry for entry in elements
            if entry["locator"]["locatorType"] == "locator"
        ]
        self.assertEqual(
            [entry["locator"]["arguments"]["selector"]
             for entry in locator_entries],
            [r"a[href='/kunde/\'quote\'']"])

    def test_id_fallback_name_when_the_element_has_no_text(self):
        elements = self._scan([_element(id="icon-only")])
        id_entries = [
            entry for entry in elements
            if entry["locator"]["locatorType"] == "get_by_id"
        ]
        self.assertEqual([entry["name"] for entry in id_entries],
                         ["icon-only"])


if __name__ == "__main__":
    unittest.main()
