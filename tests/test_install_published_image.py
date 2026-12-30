import os
import shutil
import stat
import subprocess
from pathlib import Path
from textwrap import dedent

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "install_published_image.sh"
BW_URL = "http://127.0.0.1:8087"
SYNTHETIC_PAT = "yily_SYNTHETIC_SECRET_DO_NOT_PRINT"


def _write_script(path, body):
    path.write_text(dedent(body).lstrip(), encoding="utf-8")
    path.chmod(0o755)


def _run_installer(tmp_path, overrides=None):
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir(exist_ok=True)
    call_log = tmp_path / "calls.log"
    call_log.write_text("", encoding="utf-8")
    real_chmod = shutil.which("chmod")
    assert real_chmod is not None

    _write_script(fake_bin / "docker", """
        #!/bin/sh
        printf 'docker %s\n' "$*" >> "$CALL_LOG"
        exit 0
    """)
    _write_script(fake_bin / "curl", """
        #!/bin/sh
        out=""
        url=""
        while [ "$#" -gt 0 ]; do
            case "$1" in
                -o|--output)
                    out="$2"
                    shift 2
                    ;;
                -*) shift ;;
                *)
                    url="$1"
                    shift
                    ;;
            esac
        done
        printf 'curl %s\n' "$url" >> "$CALL_LOG"
        case "$url" in
            */_alive) exit 0 ;;
            */apps/.env.example) src="$FIXTURE_ROOT/apps/.env.example" ;;
            */docker/chromium-seccomp.json) src="$FIXTURE_ROOT/docker/chromium-seccomp.json" ;;
            */docker-compose.published.yml) src="$FIXTURE_ROOT/docker-compose.published.yml" ;;
            *) exit 22 ;;
        esac
        if [ -n "$out" ] && [ "$out" != "/dev/null" ]; then
            cp "$src" "$out"
        fi
    """)
    _write_script(fake_bin / "chown", """
        #!/bin/sh
        printf 'chown %s\n' "$*" >> "$CALL_LOG"
        exit 0
    """)
    _write_script(fake_bin / "chgrp", """
        #!/bin/sh
        printf 'chgrp %s\n' "$*" >> "$CALL_LOG"
        exit 0
    """)
    _write_script(fake_bin / "chmod", """
        #!/bin/sh
        printf 'chmod %s\n' "$*" >> "$CALL_LOG"
        exec "$REAL_CHMOD" "$@"
    """)
    _write_script(fake_bin / "sudo", """
        #!/bin/sh
        printf 'sudo %s\n' "$*" >> "$CALL_LOG"
        exec "$@"
    """)

    env = os.environ.copy()
    for key in ("APP_UID", "APP_GID", "BW_API_URL", "BC_INSTALL_REPO_RAW"):
        env.pop(key, None)
    env.update({
        "PATH": str(fake_bin) + os.pathsep + env.get("PATH", ""),
        "CALL_LOG": str(call_log),
        "FIXTURE_ROOT": str(ROOT),
        "REAL_CHMOD": real_chmod,
        "BC_INSTALL_REPO_RAW": "http://fixtures.invalid",
        "BW_API_URL": BW_URL,
    })
    if overrides:
        env.update(overrides)
    result = subprocess.run(
        ["bash", str(SCRIPT)], cwd=tmp_path, env=env,
        capture_output=True, text=True, timeout=15, check=False,
    )
    return result, call_log.read_text(encoding="utf-8")


def _assert_only_bw_url_changed(before, after):
    before_lines = before.splitlines(keepends=True)
    after_lines = after.splitlines(keepends=True)
    assert len(after_lines) == len(before_lines)
    for old, new in zip(before_lines, after_lines):
        if old.startswith("BW_API_URL="):
            assert new == f"BW_API_URL={BW_URL}\n"
        else:
            assert new == old


def test_installer_shell_syntax():
    result = subprocess.run(
        ["bash", "-n", str(SCRIPT)], capture_output=True, text=True,
        timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr


def test_fresh_install_sets_permissions_and_preserves_example(tmp_path):
    result, calls = _run_installer(tmp_path)
    assert result.returncode == 0, result.stderr
    env_file = tmp_path / "apps" / ".env"
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o640
    example = (ROOT / "apps" / ".env.example").read_text(encoding="utf-8")
    _assert_only_bw_url_changed(example, env_file.read_text(encoding="utf-8"))
    assert "# YILY_READ_TOKEN=yily_<read-only-pat>" in env_file.read_text(encoding="utf-8")
    assert "chgrp 1000 apps/.env" in calls
    assert "chmod 0640 apps/.env" in calls
    assert "docker compose up -d" in calls


def test_configured_rerun_preserves_bytes_and_hides_pat(tmp_path):
    apps = tmp_path / "apps"
    apps.mkdir()
    env_file = apps / ".env"
    original = (
        "BW_API_URL=http://vault.invalid:8087\n"
        f"YILY_READ_TOKEN={SYNTHETIC_PAT}\n"
        "CUSTOM_SETTING=keep-me\n"
    ).encode()
    env_file.write_bytes(original)
    env_file.chmod(0o644)

    first, _ = _run_installer(tmp_path)
    second, calls = _run_installer(tmp_path)
    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert env_file.read_bytes() == original
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o640
    assert SYNTHETIC_PAT not in first.stdout + first.stderr + second.stdout + second.stderr
    assert "chgrp 1000 apps/.env" in calls
    assert "chmod 0640 apps/.env" in calls


def test_placeholder_completion_changes_only_bw_url(tmp_path):
    apps = tmp_path / "apps"
    apps.mkdir()
    env_file = apps / ".env"
    original = (ROOT / "apps" / ".env.example").read_text(encoding="utf-8") + "CUSTOM_SETTING=keep-me\n"
    env_file.write_text(original, encoding="utf-8")

    result, _ = _run_installer(tmp_path)
    assert result.returncode == 0, result.stderr
    _assert_only_bw_url_changed(original, env_file.read_text(encoding="utf-8"))
    assert "CUSTOM_SETTING=keep-me\n" in env_file.read_text(encoding="utf-8")


@pytest.mark.parametrize("overrides", [
    {"APP_UID": "1001", "APP_GID": "1000"},
    {"APP_UID": "1000", "APP_GID": "1001"},
    {"APP_UID": "1001", "APP_GID": "1001"},
])
def test_nondefault_published_identity_is_rejected(tmp_path, overrides):
    result, calls = _run_installer(tmp_path, overrides)
    assert result.returncode == 1
    assert "published image runs as 1000:1000" in result.stderr
    assert not (tmp_path / "apps" / ".env").exists()
    assert "docker compose up" not in calls


@pytest.mark.parametrize("kind", ["symlink", "broken-symlink", "directory", "fifo"])
def test_invalid_config_file_types_are_rejected_before_modification(tmp_path, kind):
    apps = tmp_path / "apps"
    apps.mkdir()
    env_file = apps / ".env"
    target = tmp_path / "target.env"
    if kind == "symlink":
        target.write_text(f"YILY_READ_TOKEN={SYNTHETIC_PAT}\n", encoding="utf-8")
        target.chmod(0o644)
        env_file.symlink_to(target)
    elif kind == "broken-symlink":
        env_file.symlink_to(tmp_path / "missing.env")
    elif kind == "directory":
        env_file.mkdir()
    else:
        os.mkfifo(env_file)

    result, calls = _run_installer(tmp_path)
    assert result.returncode == 1
    assert "must be a regular file" in result.stderr
    assert "chgrp " not in calls
    assert "chmod " not in calls
    if kind == "symlink":
        assert target.read_text(encoding="utf-8") == f"YILY_READ_TOKEN={SYNTHETIC_PAT}\n"
        assert stat.S_IMODE(target.stat().st_mode) == 0o644
    elif kind == "broken-symlink":
        assert env_file.is_symlink()
        assert not (tmp_path / "missing.env").exists()
    elif kind == "directory":
        assert env_file.is_dir()
    else:
        assert stat.S_ISFIFO(env_file.stat().st_mode)


def test_compose_mounts_env_read_only_without_yily_environment():
    for name in ("docker-compose.yml", "docker-compose.published.yml"):
        document = yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))
        service = document["services"]["billcollector"]
        assert "./apps/.env:/apps/.env:ro" in service["volumes"]
        environment = service.get("environment", {})
        assert not any(key.startswith("YILY_") for key in environment)
        if name == "docker-compose.published.yml":
            assert "user" not in service
        else:
            assert service["build"]["args"]["APP_UID"] == "${APP_UID:-1000}"
            assert service["build"]["args"]["APP_GID"] == "${APP_GID:-1000}"
