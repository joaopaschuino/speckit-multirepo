"""Strict parsing of the multirepo-implement step settings.

One parser per setting, shared by static validation (literal values in the
workflow YAML) and execution (values produced by ``{{ ... }}`` expressions,
typically workflow inputs, which arrive as strings). A value that does not
parse is an error in both places — it never falls back to the default, so a
typo such as ``dry_run=ture`` cannot turn into a real dispatch. Unset and
blank values (an omitted workflow input) take the default.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, TypeGuard

DEFAULT_COMMAND = "speckit.multirepo.implement"

_BOOLEANS = {"true": True, "yes": True, "1": True, "false": False, "no": False, "0": False}
_INTEGER_RE = re.compile(r"[+-]?\d+")


class SettingError(ValueError):
    """A setting value that does not parse (message reads after ``'<field>'``)."""


def is_expression(value: Any) -> TypeGuard[str]:
    return isinstance(value, str) and "{{" in value


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _boolean(default: bool) -> Callable[[Any], bool]:
    def parse(value: Any) -> bool:
        if _is_blank(value):
            return default
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in _BOOLEANS:
            return _BOOLEANS[value.strip().lower()]
        raise SettingError(f"must be true or false, got {value!r}")

    return parse


def _integer(default: int | None, *, minimum: int) -> Callable[[Any], int | None]:
    kind = "a positive integer" if minimum > 0 else "a non-negative integer"

    def parse(value: Any) -> int | None:
        if _is_blank(value):
            return default
        number = value
        if isinstance(value, str) and _INTEGER_RE.fullmatch(value.strip()):
            number = int(value.strip())
        if isinstance(number, bool) or not isinstance(number, int) or number < minimum:
            raise SettingError(f"must be {kind}, got {value!r}")
        return number

    return parse


def _choice(default: str, *others: str) -> Callable[[Any], str]:
    choices = (default, *others)

    def parse(value: Any) -> str:
        if _is_blank(value):
            return default
        if isinstance(value, str) and value.strip().lower() in choices:
            return value.strip().lower()
        raise SettingError(f"must be {' or '.join(map(repr, choices))}, got {value!r}")

    return parse


def _text(default: str | None) -> Callable[[Any], str | None]:
    def parse(value: Any) -> str | None:
        if _is_blank(value):
            return default
        if not isinstance(value, str):
            raise SettingError(f"must be a string, got {type(value).__name__}")
        return value.strip()

    return parse


def _member_ids(value: Any) -> list[str] | None:
    """A list of member ids, or a comma-separated string (expression results)."""
    if _is_blank(value):
        return None
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value):
        return [item.strip() for item in value]
    raise SettingError(f"must be a list of member ids, got {value!r}")


#: Every step setting and its parser; the step accepts no other field.
SETTINGS: dict[str, Callable[[Any], Any]] = {
    "feature": _text(None),
    "repos": _member_ids,
    "command": _text(DEFAULT_COMMAND),
    "model": _text(None),
    "dispatch": _choice("cli", "external"),
    "phase": _choice("all", "bundles", "precheck"),
    "through_wave": _integer(None, minimum=0),
    "max_concurrency": _integer(1, minimum=1),
    "dispatch_timeout": _integer(3600, minimum=1),
    "verify_retries": _integer(0, minimum=0),
    "on_permission_denied": _choice("fail", "warn"),
    "idle_warning": _integer(300, minimum=1),
    "skip_completed": _boolean(True),
    "persist_feature": _boolean(False),
    "stop_on_failure": _boolean(True),
    "dry_run": _boolean(False),
    "bootstrap": _boolean(False),
    "missing": _choice("error", "skip"),
}
