# -*- coding: utf-8 -*-
"""The value-safe capture protocol shared by the manual session and the
offline codegen helper's value-safe recorder.

The in-page listener (``_CAPTURE_INSTALLER_JS``) records ``click`` and
``change`` events as element metadata only: tag, role, accessible name,
label/placeholder, text excerpt, frame URL, bounding rect - never a field
value (input values live in the ``value`` property, which the script never
reads). It is installed in every frame (init script for all future
navigations, one-shot evaluate for already-open frames) and is idempotent
per document. Every event is posted over the prefixed ``console.debug``
channel (``_CAPTURE_CONSOLE_PREFIX`` + JSON); the receiver parses only the
prefixed messages. The trace receivers (the manual session's
``_ManualCapture`` in :mod:`billcollector.runner` and the helper's
value-safe recorder) keep the same event shape, so one trainer maps both.
"""

# Console prefix of the capture listener's delivery channel: the in-page
# listener posts every captured event as
# ``console.debug(_CAPTURE_CONSOLE_PREFIX + JSON)`` and the runner-side
# ``console`` handler picks up only the prefixed messages.
_CAPTURE_CONSOLE_PREFIX = "bc-capture:"

# Phase B capture listener, installed in every frame (init script for all
# future navigations, one-shot evaluate for already-open frames). Records
# ``click`` and ``change`` events as element metadata only: tag, role,
# accessible name, label/placeholder, text excerpt, frame URL, bounding
# rect - never a field value (input values live in the ``value`` property,
# which the script never reads). Idempotent per document.
_CAPTURE_INSTALLER_JS = r"""
(() => {
  if (window.__bcCaptureInstalled) { return; }
  window.__bcCaptureInstalled = true;
  const PREFIX = "bc-capture:";
  const clean = (v, n) => {
    try {
      const s = v === null || v === undefined ? "" : String(v);
      return s.replace(/\s+/g, " ").trim().slice(0, n);
    } catch (e) { return ""; }
  };
  const meta = (el) => {
    if (!el || !el.tagName) { return null; }
    const m = { tag: el.tagName.toLowerCase(), role: null, name: null,
                label: null, text: "", url: "", rect: null,
                id: null, href: null };
    try { m.url = location.href; } catch (e) {}
    try { if (el.id) { m.id = clean(el.id, 120) || null; } } catch (e) {}
    try {
      if (el.tagName === "A" && el.getAttribute) {
        const h = el.getAttribute("href");
        if (h) { m.href = clean(h, 240) || null; }
      }
    } catch (e) {}
    try {
      const role = el.getAttribute("role");
      if (role) { m.role = clean(role, 60); }
    } catch (e) {}
    try {
      let name = el.getAttribute("aria-label");
      if (!name && el.getAttribute("aria-labelledby")) {
        name = el.getAttribute("aria-labelledby").split(/\s+/)
          .map((i) => {
            const t = document.getElementById(i);
            return t && t.textContent ? t.textContent : "";
          })
          .join(" ");
      }
      if (!name && el.hasAttribute("title")) {
        name = el.getAttribute("title");
      }
      if (!name) { name = el.textContent; }
      m.name = clean(name, 120) || null;
    } catch (e) {}
    try {
      let label = null;
      if (el.id) {
        const safe = el.id.replace(/"/g, "");
        const lab = document.querySelector('label[for="' + safe + '"]');
        if (lab) { label = lab.textContent; }
      }
      if (!label && el.closest) {
        const wrap = el.closest("label");
        if (wrap) { label = wrap.textContent; }
      }
      if (!label && el.getAttribute) {
        label = (el.getAttribute("placeholder")
                 || el.getAttribute("name") || el.id) || null;
      }
      m.label = clean(label, 120) || null;
    } catch (e) {}
    try { m.text = clean(el.textContent, 80); } catch (e) {}
    try {
      const r = el.getBoundingClientRect();
      m.rect = { x: Math.round(r.x), y: Math.round(r.y),
                 w: Math.round(r.width), h: Math.round(r.height) };
    } catch (e) {}
    return m;
  };
  const report = (type, el) => {
    try {
      const m = meta(el);
      if (m && typeof console !== "undefined" && console.debug) {
        console.debug(PREFIX + JSON.stringify(
          { type: type, ts: Date.now() / 1000, el: m }));
      }
    } catch (e) {}
  };
  document.addEventListener("click", (e) => { report("click", e.target); }, true);
  document.addEventListener("change", (e) => { report("change", e.target); }, true);
})();
""".strip()
