"""Command line interface for the BillCollector daemon.

Subcommands:
- ``serve``: start the NiceGUI daemon (M1 skeleton: placeholder index only)
- ``run``: execute a single task run (sync Playwright step loop)
"""

import argparse
import logging
import sys

from . import config
from .db import Database

logger = logging.getLogger("billcollector.cli")


def _build_parser() -> argparse.ArgumentParser:
    """Build the argument parser (host default reads env, so call after load_env)."""
    parser = argparse.ArgumentParser(
        prog="billcollector",
        description="BillCollector daemon (NiceGUI + Playwright).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="run the daemon HTTP server (NiceGUI)")
    p_serve.add_argument(
        "--host",
        default=config.env("BC_UI_HOST", "127.0.0.1"),
        help="bind host (default: $BC_UI_HOST if set, else 127.0.0.1)",
    )
    p_serve.add_argument(
        "--port", type=int, default=8000, help="bind port (default: 8000)")

    p_run = sub.add_parser("run", help="execute one task run")
    p_run.add_argument("task_id", type=int, help="Task id to run")
    p_run.add_argument("--debug", action="store_true", help="run in debug mode")

    p_run.add_argument("--date-from-stdin", action="store_true",
                       help="read a one-run YYYY-MM-DD start date from stdin")
    p_run.add_argument("--manual", action="store_true",
                       help="run once in manual capture mode without changing the task's saved mode")
    p_run.add_argument("--reset-profile", action="store_true",
                       help="wipe the task's shared browser profile before launching the manual session")

    p_doctor = sub.add_parser(
        "doctor", help="propose a recipe fix for a pause context "
                       "(offline LLM, dev-side)")
    p_doctor.add_argument("service", help="service name (e.g. buhl)")
    p_doctor.add_argument("--pause",
                          help="pause-context JSON file, or a directory "
                               "(newest *_pause.json wins)")
    p_doctor.add_argument("--from-run", dest="from_run", type=int,
                          help="read Run.pause_context from the local DB "
                               "by run id")
    p_doctor.add_argument("--llm-url", dest="llm_url",
                          help="OpenAI-compatible base URL (default: "
                               "Settings, then $BC_LLM_URL)")
    p_doctor.add_argument("--llm-model", dest="llm_model",
                          help="model name (default: Settings, then "
                               "$BC_LLM_MODEL)")
    p_doctor.add_argument("--llm-api-key", dest="llm_api_key",
                          help="optional API key (default: Settings key "
                               "source; explicit empty disables auth)")
    p_doctor.add_argument("--prompt-file", dest="prompt_file",
                          help="write the prompt to this file and exit "
                               "(no LLM call)")
    p_doctor.add_argument("--llm-response", dest="llm_response",
                          help="use this file as the LLM reply instead "
                               "of calling the endpoint (offline test)")
    p_doctor.add_argument("--out",
                          help="write the proposed YAML here instead of "
                               "printing (recipe file untouched)")
    p_doctor.add_argument("--apply", action="store_true",
                          help="write the proposed YAML to the recipe "
                               "file (validated, atomic)")
    p_doctor.add_argument("--timeout", type=float, default=None,
                          help="LLM request timeout in seconds "
                               "(default: Settings, 120 s)")

    return parser


def seed_recipes_from_catalog(database) -> None:
    """The D6 startup auto-seed (Recipe Library W2).

    Installs the catalog recipe of every task service whose local recipe
    file is missing, run in the ``serve`` flow before the UI is
    registered. Never blocks startup: any failure is logged and
    swallowed (D6) - the local recipe table renders regardless of the
    catalog state. ``catalog`` is imported lazily so the ``run`` and
    ``doctor`` paths stay free of the web/requests stack."""
    try:
        from . import catalog

        catalog.seed_missing(database)
    except Exception:
        logger.warning("auto-seed at startup failed; continuing",
                       exc_info=True)


def main(argv=None) -> int:
    """CLI entry point; returns the process exit code."""
    config.load_env()
    config.ensure_dirs()
    database = Database()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s")

    args = _build_parser().parse_args(argv)

    if args.command == "serve":
        created = database.import_ini(config.INI_FILES)
        # Reset stale auto-populated recipe_file snapshots to NULL so the
        # runner's run-time (overlay-aware) resolution takes effect.
        database.reconcile_recipe_files()
        # Seed the UI password hash from BC_UI_PASSWORD on first start
        # (before any request is served; never overwrites an existing hash).
        from .ui import auth as ui_auth

        ui_auth.ensure_password(database)
        # Upgraded installs (a password is set and at least one task is
        # enabled) skip the first-start wizard; fresh installs see it
        # (M4 C2, decision 1).
        ui_auth.auto_complete_onboarding(database)
        logger.info("serve starting on %s:%d (ini import created %d task(s), "
                    "total %d)", args.host, args.port, created,
                    len(database.list_tasks()))
        # D6 startup auto-seed (Recipe Library W2): install the catalog
        # recipe of every task service whose local file is missing, before
        # the UI is registered. Never blocks startup.
        seed_recipes_from_catalog(database)
        # Lazy import: NiceGUI is only needed when actually serving.
        from .ui import app as ui_app

        ui_app.start(args.host, args.port)
        return 0

    if args.command == "run":
        # Lazy import: Playwright is only needed when actually running a task.
        from . import runner

        if args.date_from_stdin:
            return runner.run_task(args.task_id, args.debug,
                                   date_from=sys.stdin.read(11),
                                   manual=args.manual,
                                   reset_profile=args.reset_profile)
        return runner.run_task(args.task_id, args.debug, manual=args.manual,
                               reset_profile=args.reset_profile)

    if args.command == "doctor":
        # Lazy import: requests is only needed for the offline doctor.
        from . import doctor

        try:
            settings = config.llm_settings(
                database, url=args.llm_url, model=args.llm_model)
            llm_url = settings["url"]
            llm_model = settings["model"]
            if (args.llm_api_key is not None):
                llm_api_key = args.llm_api_key
            elif (llm_url and llm_model and not args.prompt_file
                  and not args.llm_response):
                llm_api_key = doctor.resolve_llm_api_key(
                    database, settings["key_source"])
            else:
                llm_api_key = None
        except ValueError as error:
            print(f"doctor: {error}", file=sys.stderr)
            return 2
        return doctor.run_doctor(
            args.service,
            pause=args.pause,
            from_run=args.from_run,
            db=database,
            llm_url=llm_url,
            llm_model=llm_model,
            llm_api_key=llm_api_key,
            prompt_file=args.prompt_file,
            llm_response=args.llm_response,
            out=args.out,
            apply=args.apply,
            timeout=(args.timeout if args.timeout is not None
                     else settings["timeout"]),
        )

    return 2  # unreachable: subcommand dispatch is exhaustive
