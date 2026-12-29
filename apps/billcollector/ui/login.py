# -*- coding: utf-8 -*-
"""Login / set-password page for the daemon UI (M2 chunk D1).

The form submits natively (plain HTTP POST to /login) so the handler can
read ``request.form()`` and set the session cookie; no websocket
round-trip is involved in authentication. Two modes:

- setup (first start, no hash stored yet): the one-time console token plus
  two password fields, minimum length 8, both must match; success rotates
  the session secret and returns to the login form for a fresh sign-in;
- login (hash stored): one password field, wrong password re-renders with
  an inline error and exponential per-client backoff.

The page (GET) and the POST handler are separate routes: the NiceGUI page
route only accepts GET, so the submission runs on a plain FastAPI POST
route. Failures bounce back to ``/login?error=<code>`` and the page maps
the code to an inline message (no free-form text in the query string).
"""

import logging
import math

from fastapi import Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from nicegui import app as nicegui_app
from nicegui import ui

from . import auth
from .theme import apply_theme

logger = logging.getLogger("billcollector.ui.login")

_ERRORS = {
    "too_short": ("Password must be at least "
                  f"{auth.MIN_PASSWORD_LENGTH} characters."),
    "mismatch": "The two password fields must match.",
    "wrong_password": "Wrong password.",
    "setup_required": ("Enter the one-time setup token printed in the "
                       "daemon console."),
    "password_updated": "Password set. Sign in with the new password.",
}

# Token-based dark login styling (the public /login page is themed
# directly, not via build_layout): a centered surface card (slate-900 on
# the slate-950 page, 1px slate-800 border), slate-800 input borders, an
# emerald submit button.
_FORM_CSS = """
.bc-login-card {
    max-width: 24rem; margin: 2rem auto; padding: 1.5rem 2rem;
    background: #0f172a; border: 1px solid #1e293b; border-radius: 0.5rem;
}
.bc-login-input {
    width: 100%; margin: 0.5rem 0; padding: 0.5rem 0.75rem;
    border: 1px solid #1e293b; border-radius: 4px; font-size: 1rem;
    background: #090d16; color: #f1f5f9;
}
.bc-login-button {
    padding: 0.5rem 1.5rem; border: none; border-radius: 4px;
    background: #10b981; color: #090d16; font-size: 1rem; cursor: pointer;
}
.bc-login-button:hover { background: #059669; }
"""


def register_login_page(db) -> None:
    """Register the /login page (GET) and the /login POST handler."""

    @ui.page("/login", title="BillCollector")
    def login_page(request: Request) -> None:
        apply_theme()
        error = _ERRORS.get(request.query_params.get("error") or "")
        set_mode = auth.get_password_hash(db) is None
        setup_ready = bool(request.session.get("setup_authenticated"))
        ui.add_head_html(f"<style>{_FORM_CSS}</style>")
        with ui.column().classes("bc-login-card items-center gap-2"):
            ui.label("BillCollector").classes("text-h4 font-bold")
            if set_mode:
                ui.label("First start: set the password for the UI login.")
                if setup_ready:
                    ui.label("Setup token accepted.").mark("login-setup-ready")
                else:
                    ui.label("Setup token required.").mark("login-setup-required")
            else:
                ui.label("Sign in to the BillCollector dashboard.")
            if error:
                ui.label(error).classes("text-rose-400").mark("login-error")

            setup_input = (
                '<input type="text" name="setup_token" '
                'class="bc-login-input" placeholder="One-time setup token" '
                'autocomplete="off">'
                if set_mode and not setup_ready else "")
            confirm_input = ('<input type="password" '
                             'name="password_confirm" '
                             'class="bc-login-input" '
                             'placeholder="Repeat password">') \
                if set_mode else ""
            submit = "Set password" if set_mode else "Sign in"
            ui.html(
                '<form method="post" action="/login" class="w-full">'
                f"{setup_input}"
                '<input type="password" name="password" '
                'class="bc-login-input" placeholder="Password" autofocus>'
                f"{confirm_input}"
                f'<br><button type="submit" '
                f'class="bc-login-button">{submit}</button>'
                "</form>")

    @nicegui_app.post("/login")
    async def login_post(request: Request):
        """Handle the native form POST; redirects only (no page render).

        All redirects are 303 See Other, not 307: a 307 would make the
        browser re-POST to the Location, which 405s on the GET-only page
        routes (e.g. the success redirect to /)."""
        form = await request.form()
        password = str(form.get("password") or "")
        retry_after = auth.login_retry_after(db, request)
        if retry_after:
            return PlainTextResponse(
                "Wrong password.", status_code=429,
                headers={"Retry-After": str(retry_after)})
        stored = auth.get_password_hash(db)
        if stored is None:
            setup_token = str(form.get("setup_token") or "")
            confirm = str(form.get("password_confirm") or "")
            if len(password) < auth.MIN_PASSWORD_LENGTH:
                return RedirectResponse("/login?error=too_short", status_code=303)
            if password != confirm:
                return RedirectResponse("/login?error=mismatch", status_code=303)
            if not (request.session.get("setup_authenticated")
                    or auth.setup_token_valid(db, setup_token)):
                return RedirectResponse(
                    "/login?error=setup_required", status_code=303)
            auth.set_password_hash(db, auth.hash_password(password))
            auth.rotate_session_secret(db)
            logger.info("ui password set via the first-start form")
            request.session.clear()
            return RedirectResponse("/login?error=password_updated", status_code=303)
        elif not auth.verify_password(password, stored):
            delay = auth.record_login_failure(db, request)
            return RedirectResponse(
                "/login?error=wrong_password", status_code=303,
                headers={"Retry-After": str(math.ceil(delay))})
        auth.reset_login_failure(db, request)
        request.session.clear()
        request.session["authenticated"] = True
        return RedirectResponse("/", status_code=303)

    @nicegui_app.post("/logout")
    async def logout_post(request: Request):
        """Clear the session and invalidate every pre-logout cookie."""
        auth.rotate_session_secret(db)
        request.session.clear()
        return RedirectResponse("/login", status_code=303)
