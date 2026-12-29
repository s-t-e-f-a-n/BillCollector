"""Shared explicit diff review for catalog install and update actions."""

import asyncio
import inspect

from nicegui import ui

from .. import catalog
from .. import secrets as secret_store
from ..db import Database
from ..secrets import CredentialProviderError, Credentials


def vault_login_uris(db: Database, service: str, tasks=None) -> tuple[str, ...]:
    """Return login URIs for the service's first task with a user."""
    if tasks is None:
        key = service.lower().replace(" ", "_")
        tasks = [task for task in db.list_tasks()
                 if task["service"].lower().replace(" ", "_") == key]
    task = next((task for task in tasks if task["user"]), None)
    if task is None:
        return ()
    selected = secret_store.provider(db)
    if not selected.configured():
        return ()
    try:
        credentials = selected.fetch_credentials(service, task["user"])
    except Exception as exc:
        raise CredentialProviderError(
            "credential provider login URIs unavailable") from exc
    if isinstance(credentials, Credentials):
        raw_uris = credentials.uris
        if not raw_uris:
            raise CredentialProviderError(
                "credential provider returned no login URI metadata")
    elif isinstance(credentials, dict):
        raw_uris = credentials.get("urls")
        if raw_uris is None:
            raw_uris = [credentials.get("url")]
    else:
        raise CredentialProviderError("invalid credential provider response")
    if not isinstance(raw_uris, (list, tuple)):
        raise CredentialProviderError("invalid credential provider login URIs")
    uris = tuple(str(uri).strip() for uri in raw_uris
                 if isinstance(uri, str) and uri.strip())
    if isinstance(credentials, Credentials) and not uris:
        raise CredentialProviderError(
            "credential provider returned no valid login URIs")
    return uris


def prepare_review(db: Database, entry: dict, tasks=None) -> dict:
    service = str(entry.get("service") or "")
    return catalog.review_recipe(
        db, entry, vault_uris=vault_login_uris(db, service, tasks))


async def open_review(db: Database, entry: dict, tasks, on_success, *,
                      confirm_marker="catalog-review-confirm",
                      cancel_marker="catalog-review-cancel",
                      diff_marker="catalog-review-diff",
                      message_marker="catalog-review-message",
                      message=None):
    """Show a diff and host warnings; write only after explicit confirmation."""
    review = None
    with ui.dialog() as dialog, ui.card().classes(
            "w-[48rem] max-w-[92vw] max-h-[88vh] overflow-auto") as card:
        card.mark("catalog-review-dialog")
        ui.label(message or "Review catalog changes before writing. Local edits "
                 "are overwritten only after this confirmation.").classes("text-h6") \
            .mark(message_marker)
        content = ui.column().classes("w-full gap-2")
        error_label = ui.label("").classes("text-negative") \
            .mark("catalog-review-error")
        with ui.row().classes("w-full justify-end gap-2"):
            ui.button("Cancel", on_click=dialog.close).props("flat") \
                .mark(cancel_marker)
            confirm = ui.button("Install reviewed recipe") \
                .props("color=primary").mark(confirm_marker)
            confirm.disable()

    async def on_confirm(_e=None) -> None:
        confirm.disable()
        ok, error = await asyncio.to_thread(
            catalog.install, db, entry, review=review)
        if not ok:
            message = (error or "install failed").split("\n")[0]
            error_label.text = message
            ui.notify(message, type="negative")
            confirm.enable()
            return
        dialog.close()
        result = on_success()
        if inspect.isawaitable(result):
            await result

    confirm.on("click", on_confirm)
    dialog.open()
    with content:
        ui.label("Loading catalog review…").classes("text-xs text-slate-400")
    try:
        review = await asyncio.to_thread(prepare_review, db, entry, tasks)
    except Exception as exc:
        review = {"ok": False, "error": f"review failed: {exc}", "text": None,
                  "diff": [], "host_warnings": [], "revision": None}
    content.clear()
    with content:
        revision = review.get("revision")
        ui.label(
            f"Pinned catalog commit {revision[:12]}" if revision
            else "Mutable catalog URL — explicit review required"
        ).classes("text-xs text-slate-400").mark("catalog-review-revision")
        if review.get("text") is not None:
            lines = review.get("diff") or []
            ui.code("\n".join(lines[:200]) if lines else "No line differences.",
                    language="diff").classes(
                        "w-full max-h-96 overflow-auto text-xs").mark(diff_marker)
        for warning in review.get("host_warnings") or []:
            ui.label(warning).classes("text-amber-300 text-xs") \
                .mark("catalog-review-warning")
        if not review.get("ok"):
            error_label.text = str(review.get("error") or "review failed")
        else:
            confirm.enable()
    return dialog
