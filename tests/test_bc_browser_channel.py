# -*- coding: utf-8 -*-
"""BC_BROWSER_CHANNEL opt-in and the portal-consistent locale/timezone."""

from types import SimpleNamespace
from unittest.mock import Mock

from billcollector import config, runner


def _launch_kwargs(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "PROFILE_ROOT", tmp_path)
    context = SimpleNamespace(task={"service": "synthetic", "user": "sandbox"},
                              bcs=SimpleNamespace())
    playwright = Mock()
    runner._launch_browser(context, playwright)
    return playwright.chromium.launch_persistent_context.call_args.kwargs


def test_channel_unset_keeps_bundled_chromium(monkeypatch, tmp_path):
    monkeypatch.delenv("BC_BROWSER_CHANNEL", raising=False)
    assert config.browser_channel() is None
    assert _launch_kwargs(monkeypatch, tmp_path)["channel"] is None


def test_channel_value_is_passed_to_launch(monkeypatch, tmp_path):
    monkeypatch.setenv("BC_BROWSER_CHANNEL", "chrome")
    assert config.browser_channel() == "chrome"
    assert _launch_kwargs(monkeypatch, tmp_path)["channel"] == "chrome"


def test_blank_channel_is_unset(monkeypatch):
    monkeypatch.setenv("BC_BROWSER_CHANNEL", "   ")
    assert config.browser_channel() is None


def test_locale_and_timezone_match_german_portals(monkeypatch, tmp_path):
    monkeypatch.delenv("BC_CHROMIUM_ARGS", raising=False)
    kwargs = _launch_kwargs(monkeypatch, tmp_path)
    assert kwargs["locale"] == "de-DE"
    assert kwargs["timezone_id"] == "Europe/Berlin"
    # The HTTP Accept-Language header (the --lang launch flag) must agree
    # with the context locale.
    assert "--lang=de-DE" in kwargs["args"]


def test_launch_disables_automation_controlled(monkeypatch, tmp_path):
    # Cloudflare-managed-challenge portals (e.g. freenet) read
    # navigator.webdriver=true (Playwright's CDP default) as a hard
    # automation signal and fail the Turnstile widget even on a human tick,
    # while a real browser auto-passes. The daemon's persistent per-user
    # profile must present as a normal user session, so the blink
    # AutomationControlled feature is disabled at launch.
    monkeypatch.delenv("BC_CHROMIUM_ARGS", raising=False)
    kwargs = _launch_kwargs(monkeypatch, tmp_path)
    assert "--disable-blink-features=AutomationControlled" in kwargs["args"]


def test_launch_fills_the_run_display(monkeypatch, tmp_path):
    # The headful browser fills the run's Xvfb screen exactly (no X
    # desktop margin): the noVNC view of the auto run shows the browser
    # edge-to-edge, like the manual session.
    from billcollector import display
    monkeypatch.delenv("BC_CHROMIUM_ARGS", raising=False)
    kwargs = _launch_kwargs(monkeypatch, tmp_path)
    w, h = display.xvfb_default_size()
    assert f"--window-size={w},{h}" in kwargs["args"]
    assert "--window-position=0,0" in kwargs["args"]
    # Playwright's default 1280x720 viewport would resize the OS window to
    # ~1288x851, leaving a black desktop band in the noVNC view; no_viewport
    # keeps the --window-size window and matches the manual session.
    assert kwargs["no_viewport"] is True
