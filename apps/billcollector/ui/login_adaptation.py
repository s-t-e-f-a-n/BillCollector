import asyncio

from fastapi import Request
from nicegui import ui

from .. import config, doctor, login_adapt, login_proposal, recipes
from .auth import require_auth
from .layout import build_layout


def register_login_adaptation(db):
    @ui.page("/login-adapt/{service}", title="Login adaptation")
    async def login_adaptation_page(request: Request, service: str) -> None:
        redirect = require_auth(request)
        if redirect is not None:
            return redirect
        build_layout(active="Recipes", db=db)
        path = config.recipe_path_for(service)
        save_path = config.recipe_save_path_for(service)
        ok, load_error, text, _data = recipes.load_recipe(path)
        if not ok:
            ui.label(f"Cannot load recipe: {load_error}").classes("text-rose-400")
            ui.button("Back to recipe editor", on_click=lambda: ui.navigate.to(
                f"/recipes/{service}"))
            return
        artifact = None
        artifact_error = None
        try:
            artifact = login_proposal.read_login_proposal(save_path, text)
        except ValueError as error:
            artifact_error = str(error)
        state = {
            "busy": False,
            "generation": 0,
            "proposal_current": artifact is not None,
            "analysis": artifact["analysis"] if artifact else None,
            "proposal": artifact["proposal"] if artifact else None,
            "artifact": artifact,
            "expected_editor_value": None,
            "activation_error": "",
        }
        ui.label(f"Login adaptation: {service}").classes("text-h5")
        ui.button("Back to recipe editor", icon="arrow_back",
                  on_click=lambda: ui.navigate.to(f"/recipes/{service}")) \
            .props("no-caps dense flat")
        result_label = ui.label("").classes("text-sm").mark("login-adapt-result")
        banner = ui.label("").classes(
            "text-sm text-amber-300").mark("login-adapt-banner")
        banner.visible = artifact is not None or artifact_error is not None
        if artifact is not None:
            banner.set_text(
                "Proposal only - the active recipe is unchanged until "
                "two-state evidence, fresh semantic confirmation, and Save")
            result_label.set_text(
                "Proposal loaded; fresh semantic confirmation is required")
            result_label.classes(replace="text-sm text-emerald-400")
        elif artifact_error is not None:
            banner.set_text(artifact_error)
            result_label.set_text(artifact_error)
            result_label.classes(replace="text-sm text-rose-400")
        else:
            result_label.set_text(
                "Analyze the legacy login span to create a review-only proposal")
            result_label.classes(replace="text-sm text-slate-300")
        with ui.row().classes("w-full items-start gap-4 flex-wrap"):
            with ui.card().classes("min-w-[320px] flex-1"):
                ui.label("Active legacy recipe (read-only)").classes(
                    "text-subtitle2")
                legacy_editor = ui.textarea(value=text).props(
                    "readonly outlined autogrow").classes(
                    "w-full font-mono text-xs").mark("login-adapt-legacy")
            with ui.card().classes("min-w-[320px] flex-1"):
                ui.label("Review proposal (editable)").classes("text-subtitle2")
                proposal_editor = ui.textarea(
                    value=artifact["new_text"] if artifact else text
                ).props("outlined autogrow").classes(
                    "w-full font-mono text-xs").mark("login-adapt-editor")
        diff_editor = ui.textarea(
            value=artifact["diff"] if artifact else ""
        ).props("readonly outlined autogrow").classes(
            "w-full font-mono text-xs").mark("login-adapt-diff")
        with ui.card().classes("w-full border border-slate-700 bg-sky-500/5"):
            ui.label("Success marker and human evidence").classes(
                "text-subtitle1")
            ui.label(
                "Attestations are human evidence, not automatic proof. "
                "Semantic confirmation is required again on every page load."
            ).classes("text-xs text-slate-400").mark("login-adapt-evidence-note")
            marker_input = ui.input(
                "Success marker (CSS or role:<role>:<name>)",
                value=artifact["marker_input"] if artifact else "",
                placeholder="#account-menu or role:heading:Account",
            ).classes("w-full font-mono").mark("login-adapt-marker")
            logged_out = ui.checkbox(
                "I verified this marker is absent on the logged-out page",
                value=bool(artifact and artifact["evidence"].get(
                    "logged_out_absent")),
            ).mark("login-adapt-logged-out")
            logged_in = ui.checkbox(
                "I verified exactly one visible match on the authenticated page",
                value=bool(artifact and artifact["evidence"].get(
                    "logged_in_unique_visible")),
            ).mark("login-adapt-logged-in")
            semantic = ui.checkbox(
                "I confirmed this marker proves successful authentication",
                value=False,
            ).mark("login-adapt-semantic")
            graceful = ui.checkbox(
                "I reviewed and approve removing graceful flags inside login",
                value=bool(artifact and artifact["evidence"].get(
                    "graceful_confirmed")),
            ).mark("login-adapt-graceful")
            graceful.visible = bool(
                artifact and any(
                    step.get("graceful") is True
                    for step in artifact["analysis"]["steps"].values())
            )
            with ui.row().classes("gap-2"):
                create_btn = ui.button(
                    "Analyze / Ask AI", icon="auto_awesome") \
                    .props("no-caps dense outline color=primary") \
                    .mark("login-adapt-create")
                save_btn = ui.button(
                    "Save to active recipe", icon="save") \
                    .props("no-caps dense color=positive") \
                    .mark("login-adapt-save")

        def _evidence():
            return {
                "logged_out_absent": bool(logged_out.value),
                "logged_in_unique_visible": bool(logged_in.value),
                "semantic_confirmed": bool(semantic.value),
                "graceful_confirmed": bool(graceful.value),
            }

        def _update_gate():
            ready = False
            state["activation_error"] = ""
            if state["proposal_current"] and not state["busy"]:
                valid, error, _data = recipes.validate_recipe(proposal_editor.value)
                if not valid:
                    state["activation_error"] = error
                else:
                    try:
                        login_proposal.activation_evidence(
                            state["analysis"], _evidence())
                        ready = True
                    except ValueError as error:
                        state["activation_error"] = str(error)
            save_btn.set_enabled(ready)
            create_btn.set_enabled(not state["busy"])

        def _set_busy(value):
            state["busy"] = value
            if value:
                proposal_editor.disable()
            else:
                proposal_editor.enable()
            _update_gate()

        def _set_proposal_text(value):
            state["expected_editor_value"] = value
            proposal_editor.value = value

        def _invalidate(reason):
            state["generation"] += 1
            state["proposal_current"] = False
            logged_out.value = False
            logged_in.value = False
            semantic.value = False
            graceful.value = False
            banner.set_text(reason)
            banner.visible = True
            _update_gate()

        def _on_editor_change(_e=None):
            expected = state["expected_editor_value"]
            if expected is not None and proposal_editor.value == expected:
                state["expected_editor_value"] = None
                return
            state["expected_editor_value"] = None
            if state["proposal_current"] or state["artifact"] is not None:
                _invalidate("Editor changed; analyze and prove again")

        def _on_marker_change(_e=None):
            if state["proposal_current"] or state["artifact"] is not None:
                _invalidate("Marker changed; create the proposal again")

        async def on_create(_e=None):
            if state["busy"]:
                return
            state["generation"] += 1
            operation = state["generation"]
            state["proposal_current"] = False
            logged_out.value = False
            logged_in.value = False
            semantic.value = False
            graceful.value = False
            _set_busy(True)
            try:
                analysis = login_adapt.analyze_legacy_login(
                    legacy_editor.value, service)
                state["analysis"] = analysis
                if not analysis.get("ok"):
                    result_label.set_text(analysis.get("reason") or "Invalid recipe")
                    result_label.classes(replace="text-sm text-rose-400")
                    return
                if not analysis["eligible"]:
                    result_label.set_text(analysis["reason"])
                    result_label.classes(replace="text-sm text-amber-300")
                    return
                settings = config.llm_settings(db)
                if not settings["url"] or not settings["model"]:
                    raise ValueError(
                        "Configure LLM base URL and model in Settings first")
                api_key = doctor.resolve_llm_api_key(
                    db, settings["key_source"])
                result = await asyncio.wait_for(
                    asyncio.to_thread(
                        login_adapt.propose_login_adaptation,
                        service,
                        legacy_editor.value,
                        llm_url=settings["url"],
                        llm_model=settings["model"],
                        llm_api_key=api_key,
                        timeout=settings["timeout"],
                    ),
                    timeout=settings["timeout"] + 5,
                )
                if operation != state["generation"]:
                    return
                if result.get("status") != "proposal":
                    message = (result.get("error")
                               or (result.get("proposal") or {}).get("explanation")
                               or analysis.get("reason")
                               or "No login adaptation proposal is available")
                    result_label.set_text(message)
                    result_label.classes(replace="text-sm text-amber-300")
                    return
                assembled = login_proposal.assemble_login_proposal(
                    legacy_editor.value,
                    service,
                    result["analysis"],
                    result["proposal"],
                    marker=marker_input.value.strip() or None,
                    evidence={"graceful_confirmed": bool(graceful.value)},
                )
                if not assembled.get("ok"):
                    result_label.set_text(assembled["error"])
                    result_label.classes(replace="text-sm text-rose-400")
                    return
                login_proposal.write_login_proposal(
                    save_path,
                    assembled,
                    evidence=_evidence(),
                    marker_input=marker_input.value.strip(),
                    legacy_text=legacy_editor.value,
                )
                if operation != state["generation"]:
                    return
                state["analysis"] = assembled["analysis"]
                state["proposal"] = assembled["proposal"]
                state["artifact"] = assembled
                state["proposal_current"] = True
                _set_proposal_text(assembled["new_text"])
                diff_editor.value = assembled["diff"]
                graceful.visible = any(
                    step.get("graceful") is True
                    for step in assembled["analysis"]["steps"].values())
                banner.set_text(
                    "Proposal saved outside the active recipe; complete "
                    "evidence and Save to activate")
                banner.visible = True
                result_label.set_text(
                    "Proposal created; the active recipe is still unchanged")
                result_label.classes(replace="text-sm text-emerald-400")
                _update_gate()
            except TimeoutError:
                result_label.set_text("Login adaptation timed out")
                result_label.classes(replace="text-sm text-rose-400")
            except (OSError, ValueError) as error:
                result_label.set_text(str(error))
                result_label.classes(replace="text-sm text-rose-400")
            finally:
                if operation == state["generation"]:
                    _set_busy(False)

        def on_save(_e=None):
            if not state["proposal_current"] or state["busy"]:
                return
            try:
                loaded, load_error, current_text, _data = recipes.load_recipe(path)
                if not loaded:
                    raise ValueError(load_error)
                if current_text != legacy_editor.value:
                    raise ValueError(
                        "Active recipe changed; reload before activating")
                artifact = login_proposal.read_login_proposal(
                    save_path, current_text)
                if proposal_editor.value != artifact["new_text"]:
                    raise ValueError("Proposal editor changed; analyze again")
                valid, error, _data = recipes.validate_recipe(proposal_editor.value)
                if not valid:
                    raise ValueError(error)
                login_proposal.activation_evidence(state["analysis"], _evidence())
                if artifact["proposal"] != state["proposal"]:
                    raise ValueError("Proposal changed; analyze again")
                saved, error = recipes.save_recipe(
                    save_path, proposal_editor.value)
                if not saved:
                    raise ValueError(error)
                login_proposal.delete_login_proposal(save_path)
                state["proposal_current"] = False
                ui.notify("Login adaptation saved for the next run", type="positive")
                ui.navigate.to(f"/recipes/{service}")
            except (OSError, ValueError) as error:
                result_label.set_text(str(error))
                result_label.classes(replace="text-sm text-rose-400")
                _update_gate()

        proposal_editor.on_value_change(_on_editor_change)
        marker_input.on_value_change(_on_marker_change)
        for checkbox in (logged_out, logged_in, semantic, graceful):
            checkbox.on_value_change(lambda _e: _update_gate())
        create_btn.on("click", on_create)
        save_btn.on("click", on_save)
        _update_gate()
