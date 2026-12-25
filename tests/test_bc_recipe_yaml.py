# -*- coding: utf-8 -*-
"""The canonical recipe YAML style (``recipe_yaml.dump_recipe``).

The catalog convention: plain keys, plain scalars for the structural
fields (service name, descriptions, the schema line), and every
string value inside a method's ``arguments`` entries - nested
mappings included (a ``login`` step's ``success`` locator) -
double-quoted. A round-trip of a catalog recipe is byte-identical,
and every daemon writer (the capture trainer, the editor's auto-fix
actions, the doctor's step splice) emits this one style.
"""

import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from billcollector import recipe_yaml  # noqa: E402


def _doc():
    return {
        "$schema": "recipe-pw-schema.yaml",
        "services": [
            {
                "serviceName": "winsim",
                "description": "",
                "steps": [
                    {
                        "step": 1,
                        "description": "Open the portal",
                        "methods": [
                            {"method": "goto",
                             "arguments": [
                                 {"url": "https://service.winsim.de/"}]},
                        ],
                    },
                    {
                        "step": 2,
                        "description": "",
                        "methods": [
                            {"method": "get_by_label",
                             "arguments": [
                                 {"text": "Servicewelt-Passwort:"}]},
                            {"method": "fill",
                             "arguments": [{"value": "{{PASSWORD}}"}]},
                        ],
                    },
                ],
            }
        ],
    }


def test_argument_strings_double_quoted():
    text = recipe_yaml.dump_recipe(_doc())
    assert '- url: "https://service.winsim.de/"' in text
    assert '- text: "Servicewelt-Passwort:"' in text
    assert '- value: "{{PASSWORD}}"' in text


def test_structural_fields_stay_plain():
    text = recipe_yaml.dump_recipe(_doc())
    assert "$schema: recipe-pw-schema.yaml" in text
    assert "- serviceName: winsim" in text
    assert "description: Open the portal" in text
    assert "description: ''" in text


def test_nested_argument_strings_double_quoted():
    # the login step's success locator (the seeded buhl recipe's shape)
    doc = {
        "services": [
            {
                "serviceName": "buhl",
                "steps": [
                    {
                        "step": 1,
                        "methods": [
                            {"method": "login",
                             "arguments": [
                                 {"success": {"role": "link",
                                              "name": "Abmelden"}}]},
                        ],
                    }
                ],
            }
        ]
    }
    text = recipe_yaml.dump_recipe(doc)
    assert 'role: "link"' in text
    assert 'name: "Abmelden"' in text


def test_round_trip_byte_stable():
    doc = _doc()
    text = recipe_yaml.dump_recipe(doc)
    assert yaml.safe_load(text) == doc
    assert recipe_yaml.dump_recipe(yaml.safe_load(text)) == text


def test_input_document_not_mutated():
    doc = _doc()
    before = yaml.safe_load(yaml.safe_dump(doc, sort_keys=False))
    recipe_yaml.dump_recipe(doc)
    assert yaml.safe_load(yaml.safe_dump(doc, sort_keys=False)) == before
