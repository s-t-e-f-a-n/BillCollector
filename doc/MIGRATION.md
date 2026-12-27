# Migrating to the Daemon

## Migrating from Cron to the Daemon

You are running BillCollector with cron (`BillCollector.sh` in the crontab) and want to move to the daemon:

1. **Import the tasks.** Your INI file is already known to the daemon: on its first start the `[Playwright]` sections of `bc_default.ini`/`bc_test.ini` are imported as tasks (each (service, user) pair, initially disabled with a default monthly cron). If the daemon already started, press **Import from INI** in the onboarding wizard, or add a task from the dashboard **Add task** dialog.
2. **Set the schedules.** Open each task's **Edit** dialog on the Dashboard, set its cron (a 5-field crontab expression, e.g., `0 6 1,15 * *` for the 1st and 15th at 06:00), and enable it.
3. **Verify one run.** Press **Run now** for the task, watch the session page until the run reaches `success`, and check the document on the Downloads page and in the consumer folder.
4. **Stop the cron entry.** Comment out or delete the crontab line that calls `BillCollector.sh`. **Rollback = re-enable the cron entry**: the legacy path keeps working unchanged.

During the overlap period both paths can coexist safely against themselves: the legacy wrapper holds the shared `apps/.bc.lock` run lock (an overlapping cron start is rejected), and the daemon serializes its own runs per task. Just don't let both run the same (service, user) pair at the same time - they share the download folder and the same database.

## Legacy Batch Mode (Deprecated)

> **Deprecated** — the cron-driven batch mode (this section) is superseded by the [daemon](CONFIGURATION.md#daemon-mode): per-task scheduling, live supervision, and pause-and-step-in. `BillCollector.sh` keeps working unchanged as the rollback path for the daemon; new setups should use the [Quick Start](QUICKSTART.md), and existing cron setups should follow [Migrating from Cron to the Daemon](#migrating-from-cron-to-the-daemon).

### The BillCollector Installation and Docker Deployment

1. Download this git repository to a folder in your local docker environment assuming a Linux bash terminal, e.g., `git clone https://github.com/s-t-e-f-a-n/BillCollector.git`.

2. [Configure BillCollector](CONFIGURATION.md) needs to be done. After each change in configuration proceed again with step 4.

3. Create a `.env` file in the repository folder from the template `.env.example` and set `CONSUMER_DIR` to your `Paperless-ngx` instance's consumption folder and `DB_DIR` to the database folder inside it (the installation script reads both; the soft links are created automatically).

4. On your Linux console enter `./install_docker-image.sh` which builds the docker image `billcollector:latest` and sets the soft links to the inbox of your `Paperless-ngx` to let BillCollector collect bills periodically. The image runs as a non-root user (UID/GID 1000, overridable at build time with the `APP_UID`/`APP_GID` build args).

5. Let your server's cron call your BillCollector periodically (e.g., bi-monthly) by calling `</path/to/your/billcollector-git-clone-folder/BillCollector.sh bc_default.ini>`.

The wrapper's call format is `<ini> [debug]`: the ini is the list of web services to run, and `debug` (or `True`/`1`) runs Chromium headed with per-step logging instead of headless. `BillCollector.sh` holds an exclusive `flock` on `apps/.bc.lock` for the whole run, so an overlapping cron start is rejected, and it runs the same `billcollector:latest` image the daemon uses (`docker run … python3 ./BillCollector.py <ini> [debug]`, with `apps/.env` mounted read-only).
