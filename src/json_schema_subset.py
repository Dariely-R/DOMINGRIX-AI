"""Strict, dependency-free validator for the JSON Schema subset used by the dossier schemas.

``jsonschema`` is not installed in this environment and adding it requires explicit
approval (DOSSIER_SPEC §13.1 / §15). This module implements exactly the draft 2020-12
keywords that ``docs/dossier/*.schema.json`` use. It is fail-closed: a schema that
contains any keyword outside the supported set raises ``SchemaDefinitionError`` instead
of being silently ignored, so the validator can never "pass" a rule it does not check.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

SUPPORTED_KEYWORDS = frozenset({
    # annotations (no validation effect)
    "$schema", "$id", "$defs", "title", "description",
    # validation
    "$ref", "type", "enum", "const", "properties", "required", "additionalProperties",
    "propertyNames", "items", "minItems", "maxItems", "minimum", "maximum", "pattern",
    "allOf", "anyOf", "oneOf", "not", "if", "then", "else",
})

_TYPE_CHECKS = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}


class SchemaDefinitionError(Exception):
    """The schema itself uses something this validator does not implement."""


class SchemaValidationError(Exception):
    """The instance does not satisfy the schema."""

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__(f"{len(errors)} schema error(s): " + "; ".join(errors[:5]))


def _json_equal(a: Any, b: Any) -> bool:
    # JSON equality: bool is not a number, 1 == 1.0.
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    return a == b


class SchemaRegistry:
    """Holds named schemas so cross-file ``$ref`` (``dossier.schema.json#/...``) resolve."""

    def __init__(self, schemas: Mapping[str, Mapping[str, Any]]):
        self._schemas = dict(schemas)
        for name, schema in self._schemas.items():
            _check_keywords(schema, f"{name}#")

    @classmethod
    def from_directory(cls, directory: Path) -> "SchemaRegistry":
        schemas = {}
        for path in sorted(Path(directory).glob("*.schema.json")):
            schemas[path.name] = json.loads(path.read_text(encoding="utf-8"))
        return cls(schemas)

    def resolve(self, ref: str, current_doc: str) -> tuple[Mapping[str, Any], str]:
        doc_name, _, fragment = ref.partition("#")
        doc_name = doc_name or current_doc
        if doc_name not in self._schemas:
            raise SchemaDefinitionError(f"Unknown schema document in $ref: {ref!r}")
        node: Any = self._schemas[doc_name]
        if fragment:
            if not fragment.startswith("/"):
                raise SchemaDefinitionError(f"Unsupported $ref fragment: {ref!r}")
            for part in fragment.lstrip("/").split("/"):
                if not isinstance(node, dict) or part not in node:
                    raise SchemaDefinitionError(f"Unresolvable $ref: {ref!r}")
                node = node[part]
        return node, doc_name

    def validate(self, instance: Any, schema_name: str) -> None:
        errors: list[str] = []
        _validate(instance, self._schemas[schema_name], "$", schema_name, self, errors)
        if errors:
            raise SchemaValidationError(errors)

    def errors(self, instance: Any, schema_name: str) -> list[str]:
        errors: list[str] = []
        _validate(instance, self._schemas[schema_name], "$", schema_name, self, errors)
        return errors


def _check_keywords(schema: Any, where: str) -> None:
    if isinstance(schema, bool):
        return
    if not isinstance(schema, dict):
        raise SchemaDefinitionError(f"Schema node at {where} is not an object")
    unknown = set(schema) - SUPPORTED_KEYWORDS
    if unknown:
        raise SchemaDefinitionError(f"Unsupported keyword(s) {sorted(unknown)} at {where}")
    for key in ("properties", "$defs"):
        for name, sub in (schema.get(key) or {}).items():
            _check_keywords(sub, f"{where}/{key}/{name}")
    for key in ("items", "additionalProperties", "propertyNames", "not", "if", "then", "else"):
        if key in schema and not isinstance(schema[key], bool):
            _check_keywords(schema[key], f"{where}/{key}")
    for key in ("allOf", "anyOf", "oneOf"):
        for idx, sub in enumerate(schema.get(key, [])):
            _check_keywords(sub, f"{where}/{key}/{idx}")


def _validate(inst: Any, schema: Any, path: str, doc: str, reg: SchemaRegistry, errors: list[str]) -> None:
    if schema is True:
        return
    if schema is False:
        errors.append(f"{path}: not allowed")
        return
    if "$ref" in schema:
        target, target_doc = reg.resolve(schema["$ref"], doc)
        _validate(inst, target, path, target_doc, reg, errors)

    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_TYPE_CHECKS[t](inst) for t in types):
            errors.append(f"{path}: expected type {types}, got {type(inst).__name__}")
            return
    if "enum" in schema and not any(_json_equal(inst, e) for e in schema["enum"]):
        errors.append(f"{path}: {inst!r} not in enum {schema['enum']}")
    if "const" in schema and not _json_equal(inst, schema["const"]):
        errors.append(f"{path}: {inst!r} != const {schema['const']!r}")

    if isinstance(inst, dict):
        props = schema.get("properties", {})
        for name in schema.get("required", []):
            if name not in inst:
                errors.append(f"{path}: missing required property {name!r}")
        for name, value in inst.items():
            if name in props:
                _validate(value, props[name], f"{path}.{name}", doc, reg, errors)
            elif "additionalProperties" in schema:
                _validate(value, schema["additionalProperties"], f"{path}.{name}", doc, reg, errors)
            if "propertyNames" in schema:
                _validate(name, schema["propertyNames"], f"{path}[key {name!r}]", doc, reg, errors)
    if isinstance(inst, list):
        if "minItems" in schema and len(inst) < schema["minItems"]:
            errors.append(f"{path}: {len(inst)} items < minItems {schema['minItems']}")
        if "maxItems" in schema and len(inst) > schema["maxItems"]:
            errors.append(f"{path}: {len(inst)} items > maxItems {schema['maxItems']}")
        if "items" in schema:
            for idx, item in enumerate(inst):
                _validate(item, schema["items"], f"{path}[{idx}]", doc, reg, errors)
    if _TYPE_CHECKS["number"](inst):
        if "minimum" in schema and inst < schema["minimum"]:
            errors.append(f"{path}: {inst} < minimum {schema['minimum']}")
        if "maximum" in schema and inst > schema["maximum"]:
            errors.append(f"{path}: {inst} > maximum {schema['maximum']}")
    if isinstance(inst, str) and "pattern" in schema and not re.search(schema["pattern"], inst):
        errors.append(f"{path}: {inst!r} does not match {schema['pattern']!r}")

    for sub in schema.get("allOf", []):
        _validate(inst, sub, path, doc, reg, errors)
    if "anyOf" in schema:
        if not any(not _sub_errors(inst, s, path, doc, reg) for s in schema["anyOf"]):
            errors.append(f"{path}: matches none of anyOf")
    if "oneOf" in schema:
        n = sum(1 for s in schema["oneOf"] if not _sub_errors(inst, s, path, doc, reg))
        if n != 1:
            errors.append(f"{path}: matches {n} of oneOf (exactly 1 required)")
    if "not" in schema and not _sub_errors(inst, schema["not"], path, doc, reg):
        errors.append(f"{path}: must not match 'not' schema")
    if "if" in schema:
        if not _sub_errors(inst, schema["if"], path, doc, reg):
            if "then" in schema:
                _validate(inst, schema["then"], path, doc, reg, errors)
        elif "else" in schema:
            _validate(inst, schema["else"], path, doc, reg, errors)


def _sub_errors(inst: Any, schema: Any, path: str, doc: str, reg: SchemaRegistry) -> list[str]:
    errs: list[str] = []
    _validate(inst, schema, path, doc, reg, errs)
    return errs
