# -*- coding: utf-8 -*-
"""Shared phased-login block assembly for the recipe acquisition paths.

Both acquisition paths (the manual-capture trainer and the offline codegen
helper) assemble the C7 protected-login block from a recorded login section.
This module is the single pure builder they share: it takes the preparation
steps (credential fills), the submit step, the post-login success locator and
the optional budget options, and returns a validated single-phase-shorthand
``login`` step dict (per ``doc/SAFE_LOGIN.md`` and
``doc/examples/recipe-pw__synthetic.yaml``).

The builder validates its own output before returning (``login.login_options``,
which runs ``validate_success`` and the terminal-action checks), so an
unbuildable block is a reported error, never a written recipe. The module is
pure (no I/O, no daemon state) so it can be imported by both the daemon
package and the offline helper.
"""

from .login import login_options


def _numbered(step, number):
    """A copy of ``step`` with the ``step`` number set and ordered first."""
    ordered = {"step": number}
    for key, value in step.items():
        if key != "step":
            ordered[key] = value
    return ordered


def build_login_step(next_step, success, preparations, submit, *,
                     max_failures=None, timeout_ms=None,
                     session_timeout_ms=None, description=None):
    """Assemble a validated single-phase ``login`` step dict.

    ``next_step`` is a zero-argument callable returning the next step number
    (the caller's shared sequential counter); the login step, each preparation
    and the submit each consume one number, so the caller's counter stays in
    sync with the rest of the step list. ``success`` is the post-login success
    locator dict (one of ``login.SUCCESS_KEYS``). ``preparations`` is a list
    of step dicts (credential fills, a locator chain ending in ``fill``); an
    empty list yields a submit-only block. ``submit`` is the submit step dict
    (a locator chain ending in ``click``, ``press(key="Enter")`` or a terminal
    ``fill`` for input-triggered submission). The optional budget arguments are
    positive integers (defaults are filled in by ``login_options`` when
    omitted).

    Returns the login step dict. Raises ``ValueError`` when the assembled
    block does not validate (the unbuildable-block guarantee).
    """
    number = next_step()
    arguments = [{"success": success}]
    for key, value in (("max_failures", max_failures),
                       ("timeout_ms", timeout_ms),
                       ("session_timeout_ms", session_timeout_ms)):
        if value is not None:
            arguments.append({key: value})
    login_step = {
        "step": number,
        "description": description or "Log in with the vault credentials.",
        "methods": [{"method": "login", "arguments": arguments}],
    }
    numbered = [_numbered(preparation, next_step())
                for preparation in preparations]
    if numbered:
        login_step["steps"] = numbered
    login_step["submit"] = _numbered(submit, next_step())
    try:
        login_options(login_step)
    except ValueError as error:
        raise ValueError(f"unbuildable login block: {error}") from None
    return login_step
