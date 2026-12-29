"""App-owned catalog validation for contribution pre-push gates.

The catalog root is data only. This module is executed from the trusted
BillCollector app tree, never from a contribution clone, and performs no
network access. The recipes repository CI validator remains a separate copy;
keep its index and recipe-gate behavior in sync with this module.
"""

import argparse
import datetime
import hashlib
import json
from pathlib import Path
import sys

import yaml

from billcollector import config
from billcollector import recipes as engine_recipes
from billcollector.iso_countries import ISO_COUNTRY_CODES

PREFIX = "recipe-pw__"
REQUIRED_KEYS = (
    "service", "name", "description", "sha256",
    "version", "origin", "updated", "source",
)
ORIGINS = ("community", "maintainer")


def filename_for(service: str) -> str:
    return config.recipe_filename_for(service)


def _recipe_path(root: Path, filename: str) -> Path:
    path = root / filename
    try:
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"{filename}: recipe path escapes the catalog root")
    except (OSError, RuntimeError):
        raise ValueError(f"{filename}: invalid recipe path") from None
    return path


def check_optional_keys(entry: dict, service: str, errors: list) -> None:
    country = entry.get("country")
    if country is not None and (
            not isinstance(country, str) or country not in ISO_COUNTRY_CODES):
        errors.append(
            f"{service}: country must be an ISO 3166-1 alpha-2 code "
            f"(got {country!r})")
    verified_at = entry.get("verified_at")
    if verified_at is not None:
        try:
            datetime.datetime.strptime(verified_at, "%Y-%m-%d")
        except (TypeError, ValueError):
            errors.append(
                f"{service}: verified_at must be YYYY-MM-DD "
                f"(got {verified_at!r})")
    verified_by = entry.get("verified_by")
    if verified_by is not None and verified_by not in ORIGINS:
        errors.append(
            f"{service}: verified_by must be one of {ORIGINS} "
            f"(got {verified_by!r})")


def check_index(root: Path, errors: list) -> int:
    try:
        index = json.loads((root / "index.json").read_text(encoding="utf-8"))
        entries = index["recipes"]
        if not isinstance(entries, list):
            raise TypeError("recipes is not a list")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        errors.append(f"index.json unreadable: {exc}")
        return 0

    listed = set()
    for entry in entries:
        if not isinstance(entry, dict):
            errors.append(f"invalid index entry: {entry!r}")
            continue
        service = entry.get("service")
        if not service:
            errors.append(f"entry without a service key: {entry!r}")
            continue
        try:
            service = config.validate_service_key(service)
        except ValueError:
            errors.append("invalid service key in index entry")
            continue
        for key in REQUIRED_KEYS:
            if key not in entry:
                errors.append(f"{service}: index entry missing '{key}'")
        if entry.get("origin") not in ORIGINS:
            errors.append(f"{service}: origin must be one of {ORIGINS}")
        check_optional_keys(entry, service, errors)
        try:
            filename = filename_for(service)
            path = _recipe_path(root, filename)
        except ValueError as exc:
            errors.append(f"{service}: {exc}")
            continue
        listed.add(filename)
        if not path.exists():
            errors.append(f"{service}: {filename} is listed but missing")
            continue
        try:
            data = path.read_bytes()
        except OSError as exc:
            errors.append(f"{service}: {filename} is unreadable: {exc}")
            continue
        if hashlib.sha256(data).hexdigest() != entry.get("sha256"):
            errors.append(f"{service}: sha256 does not match the file bytes")
        try:
            document = yaml.safe_load(data)
        except (UnicodeDecodeError, yaml.YAMLError) as exc:
            errors.append(f"{service}: YAML parse error: {exc}")
            continue
        if not isinstance(document, dict):
            errors.append(f"{service}: YAML root must be an object")
            continue
        services = document.get("services")
        if not isinstance(services, list):
            errors.append(f"{service}: services must be a list")
            continue
        names = [item.get("serviceName") for item in services
                 if isinstance(item, dict)]
        if service not in names:
            errors.append(
                f"{service}: serviceName {names} does not match the service key")

    actual = {path.name for path in root.glob(f"{PREFIX}*.yaml")}
    for filename in sorted(actual - listed):
        errors.append(f"unlisted recipe file: {filename}")
    return len(entries)


def check_gate(root: Path, errors: list) -> int:
    passed = 0
    for path in sorted(root.glob(f"{PREFIX}*.yaml")):
        service = path.name[len(PREFIX):-len(".yaml")]
        try:
            path = _recipe_path(root, path.name)
            text = path.read_text(encoding="utf-8")
            ok, error, _data = engine_recipes.validate_recipe(
                text, config.RECIPE_SCHEMA)
        except (OSError, UnicodeError, ValueError) as exc:
            ok, error = False, str(exc)
        if ok:
            passed += 1
            print(f"gate pass: {service}")
            continue
        errors.append(f"{service}: {error}")
    return passed


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate a BillCollector recipes catalog using app code.")
    parser.add_argument("--root", required=True, help="catalog root to validate")
    args = parser.parse_args(argv)
    root = Path(args.root)
    errors = []
    entries = check_index(root, errors)
    passed = check_gate(root, errors)
    if errors:
        print("\n".join(errors))
        print(f"FAIL: {len(errors)} error(s); {passed} gate pass")
        return 1
    print(f"OK: {entries} recipes consistent with the index, "
          f"engine gate passed ({passed} clean)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
