# -*- coding: utf-8 -*-
"""Canonical recipe YAML serialization (the catalog's quote style).

The recipe catalog's convention - established by the codegen helper
(``helpers/BillCollectorCreateRecipe_pw.py``) and the seeded catalog -
is: plain keys, plain scalars for the structural fields (service
name, descriptions, the schema line), and every string value inside a
method's ``arguments`` entries, nested mappings included (a ``login``
step's ``success`` locator), double-quoted.

Every recipe writer in the daemon (the capture trainer, the editor's
auto-fix actions, the doctor's step splice) serializes through
:func:`dump_recipe` so all writers emit one style and a save or
repair never re-quotes lines that already follow the convention (a
round-trip of a catalog recipe stays byte-identical).
"""

import copy

import yaml


class DoubleQuoted(str):
    """Marker: represent this string value with double quotes."""


class RecipeDumper(yaml.SafeDumper):
    """SafeDumper with the catalog's double-quoted argument style."""


def _represent_double_quoted(dumper, data):
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style='"')


RecipeDumper.add_representer(DoubleQuoted, _represent_double_quoted)


def _quote_entry_value(value):
    """One value inside an ``arguments`` entry.

    Strings become :class:`DoubleQuoted`; nested mappings and lists
    are recursed into (a ``success`` locator, a phases list)."""
    if isinstance(value, str):
        return DoubleQuoted(value)
    if isinstance(value, list):
        return [_quote_entry_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _quote_entry_value(item) for key, item in value.items()}
    return value


def quote_argument_strings(doc):
    """Deep-copy a parsed recipe document and mark every string value
    inside a method's ``arguments`` entries for double-quoting.

    Structural fields (service name, descriptions, the schema line)
    keep PyYAML's plain style - exactly like the files the codegen
    helper writes."""
    doc = copy.deepcopy(doc)

    def walk(node):
        if isinstance(node, list):
            for i, item in enumerate(node):
                node[i] = walk(item)
            return node
        if not isinstance(node, dict):
            return node
        args = node.get("arguments")
        if isinstance(args, list):
            node["arguments"] = [_quote_entry_value(entry)
                                 for entry in args]
        for key, value in node.items():
            if key != "arguments":
                node[key] = walk(value)
        return node

    return walk(doc)


def dump_recipe(doc) -> str:
    """Serialize a parsed recipe document in the catalog's style.

    The emitter flags mirror the codegen helper's output (block
    style, insertion order, unicode, default width), so a round-trip
    of a catalog recipe file is byte-identical.
    """
    return yaml.dump(quote_argument_strings(doc), Dumper=RecipeDumper,
                     sort_keys=False, allow_unicode=True,
                     default_flow_style=False)
