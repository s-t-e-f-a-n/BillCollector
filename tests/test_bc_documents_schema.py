import copy
from pathlib import Path

import jsonschema
import pytest
import yaml

from billcollector import recipes


SCHEMA_PATH = Path(__file__).resolve().parents[1] / "apps/recipes_playwright/recipe-pw-schema.yaml"
SCHEMA = yaml.safe_load(SCHEMA_PATH.read_text(encoding="utf-8"))


def valid_options():
    return {
        "documents": {
            "container": "table.invoices tbody tr",
            "fields": {
                "date": {
                    "selector": "td.date",
                    "format": "%d/%m/%Y",
                    "locale": "de_DE",
                },
                "id": "td.invoice-number",
                "link": "a.invoice-download",
            },
        },
        "intent": {
            "strategy": "all_unseen",
            "sort_by": "date",
            "limit": 20,
            "max_age_days": 90,
            "verify": {"min_candidates": 1, "require_date_parse": True},
        },
    }


def method(options=None):
    return {
        "method": "download_documents",
        "arguments": [copy.deepcopy(options or valid_options())],
    }


def document(value):
    return {
        "$schema": "recipe-pw-schema.yaml",
        "services": [{
            "serviceName": "documents",
            "steps": [
                {
                    "step": 1,
                    "methods": [{
                        "method": "goto",
                        "arguments": [{"url": "https://example.test/invoices"}],
                    }],
                },
                {"step": 2, "methods": [value]},
            ],
        }],
    }


def test_document_method_schema_accepts_minimal_and_bounded_options():
    assert "downloadDocumentsMethod" in SCHEMA["definitions"]
    jsonschema.validate(document(method()), SCHEMA)
    bounded = valid_options()
    bounded.update({"max_items": 200, "timeout_ms": 30000, "event_window_ms": 1000})
    jsonschema.validate(document(method(bounded)), SCHEMA)


def test_full_recipe_validation_accepts_download_documents():
    ok, error, _data = recipes.validate_recipe(
        yaml.safe_dump(document(method()), sort_keys=False))
    assert ok, error


@pytest.mark.parametrize("update", [
    {"limit": 0},
    {"limit": 101},
    {"sort_by": "dom"},
    {"max_age_days": 0},
])
def test_document_method_schema_rejects_invalid_intent_values(update):
    options = valid_options()
    options["intent"].update(update)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(document(method(options)), SCHEMA)


def test_document_method_schema_enforces_latest_n_condition():
    missing = valid_options()
    missing["intent"]["strategy"] = "latest_n"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(document(method(missing)), SCHEMA)
    unexpected = valid_options()
    unexpected["intent"]["latest_n"] = 2
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(document(method(unexpected)), SCHEMA)
    valid = valid_options()
    valid["intent"].update({"strategy": "latest_n", "latest_n": 3})
    jsonschema.validate(document(method(valid)), SCHEMA)


def test_full_recipe_validation_rejects_unknown_locale():
    options = valid_options()
    options["documents"]["fields"]["date"]["locale"] = "xx_XX"
    ok, _error, _data = recipes.validate_recipe(
        yaml.safe_dump(document(method(options)), sort_keys=False))
    assert not ok


@pytest.mark.parametrize("graceful", [True, False])
def test_document_method_schema_enforces_standalone_non_graceful_step(graceful):
    value = document(method())
    value["services"][0]["steps"][1]["graceful"] = graceful
    if graceful:
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(value, SCHEMA)
    else:
        jsonschema.validate(value, SCHEMA)


def test_document_method_schema_rejects_nested_collection():
    value = document(method())
    step = value["services"][0]["steps"][1]
    step["methods"] = [{"method": "expect_download", "arguments": []}]
    step["steps"] = [{"step": 2, "methods": [method()]}]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(value, SCHEMA)
