# -*- coding: utf-8 -*-
"""Unit tests for the shared phased-login block builder.

The builder (``billcollector.login_assembly.build_login_step``) takes a
recorded login section (credential fills + submit), the post-login success
locator and the optional budget options, and returns a validated
single-phase-shorthand ``login`` step dict. The tests cover the shape and
numbering, the option handling (defaults vs. supplied), the terminal-fill
submit (input-triggered submission), and the unbuildable-block guarantee
(an invalid block is a reported ``ValueError``, never a returned step).
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector.login import login_options  # noqa: E402
from billcollector.login_assembly import build_login_step  # noqa: E402


def counter(start=0):
    state = {"n": start}

    def next_step():
        state["n"] += 1
        return state["n"]
    return next_step


def fill_step(label, value, description=None):
    return {
        "description": description or f"Fill {label}",
        "methods": [
            {"method": "get_by_label",
             "arguments": [{"text": label}, {"exact": True}]},
            {"method": "fill", "arguments": [{"value": value}]},
        ],
    }


def click_submit(name="Login"):
    return {
        "description": "Submit the login form.",
        "methods": [
            {"method": "get_by_role",
             "arguments": [{"role": "button"}, {"name": name},
                           {"exact": True}]},
            {"method": "click"},
        ],
    }


def fill_submit(label, value):
    return {
        "description": f"Fill {label} to submit the login.",
        "methods": [
            {"method": "get_by_label",
             "arguments": [{"text": label}, {"exact": True}]},
            {"method": "fill", "arguments": [{"value": value}]},
        ],
    }


class BuilderShapeTests(unittest.TestCase):
    def test_shape_and_sequential_numbering(self):
        next_step = counter()
        step = build_login_step(
            next_step, {"selector": "#account"},
            [fill_step("User", "{{USERNAME}}"),
             fill_step("Pass", "{{PASSWORD}}")],
            click_submit())
        self.assertEqual(step["step"], 1)
        self.assertEqual(step["methods"], [
            {"method": "login",
             "arguments": [{"success": {"selector": "#account"}}]}])
        self.assertIn("steps", step)
        self.assertEqual([s["step"] for s in step["steps"]], [2, 3])
        self.assertEqual(step["submit"]["step"], 4)
        # Each preparation ends in a fill, the submit in a click.
        for preparation in step["steps"]:
            self.assertEqual(preparation["methods"][-1]["method"], "fill")
        self.assertEqual(step["submit"]["methods"][-1]["method"], "click")
        # The whole block re-validates through the login contract.
        login_options(step)

    def test_numbering_continues_the_caller_counter(self):
        next_step = counter(start=10)  # the login step is the 11th overall
        step = build_login_step(
            next_step, {"selector": "#account"},
            [fill_step("User", "{{USERNAME}}")], click_submit())
        self.assertEqual(step["step"], 11)
        self.assertEqual(step["steps"][0]["step"], 12)
        self.assertEqual(step["submit"]["step"], 13)

    def test_empty_preparations_yield_submit_only_block(self):
        next_step = counter()
        step = build_login_step(
            next_step, {"selector": "#account"}, [], click_submit())
        self.assertNotIn("steps", step)
        self.assertEqual(step["submit"]["step"], 2)
        login_options(step)

    def test_terminal_fill_submit_is_valid(self):
        next_step = counter()
        step = build_login_step(
            next_step, {"selector": "#account"},
            [fill_step("User", "{{USERNAME}}")],
            fill_submit("Pass", "{{PASSWORD}}"))
        self.assertEqual(step["submit"]["methods"][-1]["method"], "fill")
        login_options(step)

    def test_press_enter_submit_is_valid(self):
        next_step = counter()
        submit = {"description": "Submit the login form.",
                  "methods": [{"method": "get_by_role",
                               "arguments": [{"role": "textbox"},
                                             {"name": "Pass"},
                                             {"exact": True}]},
                              {"method": "press",
                               "arguments": [{"key": "Enter"}]}]}
        step = build_login_step(
            next_step, {"selector": "#account"},
            [fill_step("User", "{{USERNAME}}")], submit)
        login_options(step)


class BuilderOptionTests(unittest.TestCase):
    def test_options_default_when_omitted(self):
        next_step = counter()
        step = build_login_step(next_step, {"selector": "#account"},
                                [fill_step("User", "{{USERNAME}}")],
                                click_submit())
        # The step carries only the success argument; the defaults are
        # filled in by login_options when the block is executed/validated.
        self.assertEqual(step["methods"][0]["arguments"],
                         [{"success": {"selector": "#account"}}])
        options = login_options(step)
        self.assertEqual(options["max_failures"], 2)
        self.assertEqual(options["timeout_ms"], 10000)
        self.assertEqual(options["session_timeout_ms"], 1000)

    def test_supplied_options_are_passed_through(self):
        next_step = counter()
        step = build_login_step(
            next_step, {"selector": "#account"},
            [fill_step("User", "{{USERNAME}}")], click_submit(),
            max_failures=5, timeout_ms=4000, session_timeout_ms=300)
        arguments = step["methods"][0]["arguments"]
        self.assertEqual(arguments, [
            {"success": {"selector": "#account"}},
            {"max_failures": 5}, {"timeout_ms": 4000},
            {"session_timeout_ms": 300}])
        options = login_options(step)
        self.assertEqual(options["max_failures"], 5)
        self.assertEqual(options["timeout_ms"], 4000)
        self.assertEqual(options["session_timeout_ms"], 300)

    def test_partial_options_only_add_given_keys(self):
        next_step = counter()
        step = build_login_step(next_step, {"selector": "#account"},
                                [fill_step("User", "{{USERNAME}}")],
                                click_submit(), max_failures=1)
        self.assertEqual(step["methods"][0]["arguments"],
                         [{"success": {"selector": "#account"}},
                          {"max_failures": 1}])


class BuilderFailureTests(unittest.TestCase):
    def test_invalid_success_raises(self):
        next_step = counter()
        with self.assertRaises(ValueError):
            build_login_step(next_step, {"selector": "", "role": "link"},
                             [fill_step("User", "{{USERNAME}}")],
                             click_submit())

    def test_empty_success_raises(self):
        next_step = counter()
        with self.assertRaises(ValueError):
            build_login_step(next_step, {}, [fill_step("User", "{{USERNAME}}")],
                             click_submit())

    def test_preparation_ending_in_click_raises(self):
        # A preparation must end in a fill, not a click.
        bad_prep = click_submit()
        with self.assertRaises(ValueError):
            build_login_step(counter(), {"selector": "#account"}, [bad_prep],
                             click_submit())

    def test_submit_ending_in_goto_raises(self):
        bad_submit = {"description": "x",
                      "methods": [{"method": "goto",
                                   "arguments": [{"url": "https://x/"}]}]}
        with self.assertRaises(ValueError):
            build_login_step(counter(), {"selector": "#account"},
                             [fill_step("User", "{{USERNAME}}")], bad_submit)

    def test_press_with_non_enter_key_raises(self):
        bad_submit = {"description": "x",
                      "methods": [{"method": "get_by_role",
                                   "arguments": [{"role": "textbox"},
                                                 {"name": "Pass"},
                                                 {"exact": True}]},
                                  {"method": "press",
                                   "arguments": [{"key": "Tab"}]}]}
        with self.assertRaises(ValueError):
            build_login_step(counter(), {"selector": "#account"},
                             [fill_step("User", "{{USERNAME}}")], bad_submit)


if __name__ == "__main__":
    unittest.main()
