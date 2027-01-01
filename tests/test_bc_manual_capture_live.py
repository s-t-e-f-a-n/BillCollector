"""Start capture works next to the session's running egress connection."""

import socket
import subprocess

from playwright.sync_api import sync_playwright

from billcollector import egress, runner


def test_capture_attaches_through_the_session_playwright(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with sync_playwright() as playwright:
        binary = playwright.chromium.executable_path
    browser = subprocess.Popen(
        [binary, "--headless", f"--remote-debugging-port={port}",
         f"--user-data-dir={tmp_path}", "--no-first-run", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    manual = None
    capture = runner._ManualCapture(1, "https://portal.example/")
    try:
        manual = egress.ManualEgress(
            port, None, egress.EgressPolicy(), process=browser, attempts=100)
        capture.start(port, manual.playwright)
        assert capture.active
        page = capture.primary_page()
        page.evaluate("document.body.innerHTML = '<button>Invoices</button>'")
        page.click("button")
        page.wait_for_timeout(300)
        assert any(event["type"] == "click"
                   for event in capture.recent_events())
        capture.close()
        assert not capture.active
        # Only the capture is gone: browser and egress barrier still work.
        assert browser.poll() is None
        assert manual.context.pages[0].evaluate("1 + 1") == 2
    finally:
        capture.close()
        if manual is not None:
            manual.close()
        browser.kill()
        browser.wait(timeout=5)
