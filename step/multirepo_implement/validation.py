"""Input validation for every value that reaches ``subprocess`` (CWE-78).

All subprocess calls in this package use argv lists without ``shell=True``,
but their arguments come from external data (the ``workspace.yml`` manifest,
the step configuration, task files). Every such value passes through one of
the validators below immediately before the call, so a malicious manifest
cannot inject git flags, escape the workspace or smuggle shell syntax into
an executable name. Validators return the validated value or raise
:class:`UnsafeArgumentError`.

Pure module (no ``specify_cli`` imports) so it can be unit-tested directly.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Sequence
from pathlib import Path, PurePath

#: ``<scheme>://`` forms accepted as a git clone source. Anything else
#: (``git://``, ``ext::``, ``fd::`` and other remote helpers) is rejected.
ALLOWED_URL_SCHEMES = ("https", "http", "ssh", "file")

#: Shells the verification runner may execute (``<shell> -c <command>``).
ALLOWED_SHELLS = frozenset({"sh"})

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_SCHEME_RE = re.compile(r"^(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*)://(?P<rest>.*)$")
#: ``[user@]host:path`` — git's scp-like ssh syntax (``git@github.com:o/r.git``,
#: ``host:path``; the host part must look like a host, never a url scheme).
#: Everything after the first colon is the path, which may hold colons
#: (``host:/srv/team:repo.git``) but not start with one (``::x`` right after
#: the colon is the ``transport::address`` remote-helper form, e.g. ``fd::17``).
_SCP_LIKE_RE = re.compile(r"^(?:[A-Za-z0-9._-]+@)?[A-Za-z0-9][A-Za-z0-9.-]*:(?!/{2}|:)[^\s]+$")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
#: A spec-kit command name (``speckit.multirepo.implement``): no path
#: separators, whitespace or shell metacharacters.
_COMMAND_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
#: A model identifier (``claude-sonnet-4``, ``openai/gpt-4o``, ``model:tag``).
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")


class UnsafeArgumentError(ValueError):
    """A value bound for a subprocess failed validation."""


def validate_arg(value: object, *, name: str, allow_dash: bool = False) -> str:
    """Return *value* if it is a non-empty string safe as one argv element.

    Rejects non-strings, empty values, control characters (NUL, newlines)
    and — unless *allow_dash* — a leading ``-`` that the callee would parse
    as an option.
    """
    if not isinstance(value, str) or not value:
        raise UnsafeArgumentError(f"{name} must be a non-empty string, got {value!r}")
    if _CONTROL_CHARS_RE.search(value):
        raise UnsafeArgumentError(f"{name} contains control characters: {value!r}")
    if not allow_dash and value.startswith("-"):
        raise UnsafeArgumentError(f"{name} must not start with '-' (option injection): {value!r}")
    return value


def validate_git_url(url: object) -> str:
    """Return *url* if it is an allowed ``git clone`` source.

    Accepted: ``https://``, ``http://``, ``ssh://``, ``file://`` urls,
    scp-like ``[user@]host:path`` (``git@github.com:acme/repo.git``,
    ``host:acme/repo.git``) and local paths. Rejected: a leading ``-``,
    control characters, whitespace in urls, any other scheme and git
    remote-helper syntax (``ext::...``).
    """
    url = validate_arg(url, name="member url")
    match = _SCHEME_RE.match(url)
    if match:
        scheme = match.group("scheme").lower()
        if scheme not in ALLOWED_URL_SCHEMES:
            raise UnsafeArgumentError(
                f"member url scheme {scheme!r} is not allowed (allowed: "
                f"{', '.join(ALLOWED_URL_SCHEMES)}, user@host:path or a local path): {url!r}"
            )
        if not match.group("rest") or re.search(r"\s", url):
            raise UnsafeArgumentError(f"member url is malformed: {url!r}")
        return url
    if _SCP_LIKE_RE.match(url):
        return url
    if "::" in url:
        raise UnsafeArgumentError(f"git remote-helper urls are not allowed: {url!r}")
    head = re.split(r"[\\/]", url, maxsplit=1)[0]
    if ":" in head and not _WINDOWS_DRIVE_RE.match(url):
        raise UnsafeArgumentError(
            f"member url is neither an allowed url, user@host:path nor a local path: {url!r}"
        )
    return url


def validate_path_within(path: os.PathLike[str] | str, boundary: os.PathLike[str] | str, *, name: str) -> Path:
    """Resolve *path* and return it if it stays inside *boundary*.

    Symlinks and ``..`` components are resolved first, so a path that only
    escapes after normalization is rejected too.
    """
    validate_arg(str(path), name=name)
    resolved = Path(path).resolve()
    root = Path(boundary).resolve()
    if resolved == root or root not in resolved.parents:
        raise UnsafeArgumentError(f"{name} {str(path)!r} resolves outside {str(root)!r}")
    return resolved


def validate_relative_arg(value: object, *, name: str) -> str:
    """Return *value* if it is a relative path with no ``..`` component."""
    value = validate_arg(value, name=name)
    pure = PurePath(value)
    if pure.is_absolute() or _WINDOWS_DRIVE_RE.match(value) or ".." in re.split(r"[\\/]", value):
        raise UnsafeArgumentError(f"{name} must be a relative path without '..': {value!r}")
    return value


def validate_command_name(value: object) -> str:
    """Return *value* if it is a bare spec-kit command name.

    Rejects path separators, whitespace (embedded arguments) and shell
    metacharacters: the name selects a command, never a program line.
    """
    if not isinstance(value, str) or not _COMMAND_NAME_RE.match(value):
        raise UnsafeArgumentError(
            f"command must be a bare command name matching {_COMMAND_NAME_RE.pattern!r} "
            f"(no paths, spaces or shell metacharacters), got {value!r}"
        )
    return value


def validate_model_name(value: object) -> str:
    """Return *value* if it is a plain model identifier."""
    if not isinstance(value, str) or not _MODEL_NAME_RE.match(value):
        raise UnsafeArgumentError(
            f"model must match {_MODEL_NAME_RE.pattern!r} (no spaces or shell "
            f"metacharacters), got {value!r}"
        )
    return value


def validate_executable(path: object, allowed: Iterable[str]) -> str:
    """Return *path* if it is an absolute, executable file named in *allowed*."""
    path = validate_arg(path, name="executable")
    allowed = frozenset(allowed)
    candidate = Path(path)
    stem = candidate.stem if os.name == "nt" else candidate.name
    if not candidate.is_absolute() or stem not in allowed:
        raise UnsafeArgumentError(
            f"executable must be an absolute path to one of {sorted(allowed)}, got {path!r}"
        )
    if not candidate.is_file() or not os.access(candidate, os.X_OK):
        raise UnsafeArgumentError(f"executable is not an executable file: {path!r}")
    return path


def validate_shell_argv(argv: object, allowed_shells: Iterable[str] = ALLOWED_SHELLS) -> list[str]:
    """Return *argv* if it is exactly ``[<allowed shell>, "-c", <command>]``.

    The command string itself is shell code by design (``## Verification``
    commands from the member's task file); it must be non-empty, free of
    NUL/control characters other than tab/newline, and must not start with
    ``-`` (the shell would read it as an option).
    """
    if not isinstance(argv, Sequence) or isinstance(argv, (str, bytes)) or len(argv) != 3:
        raise UnsafeArgumentError(f"verification argv must be [shell, '-c', command], got {argv!r}")
    shell, flag, command = argv
    validate_executable(shell, allowed_shells)
    if flag != "-c":
        raise UnsafeArgumentError(f"verification argv[1] must be '-c', got {flag!r}")
    if not isinstance(command, str) or not command.strip():
        raise UnsafeArgumentError("verification command must be a non-empty string")
    if re.search(r"[\x00-\x08\x0b-\x1f\x7f]", command):
        raise UnsafeArgumentError(f"verification command contains control characters: {command!r}")
    if command.startswith("-"):
        raise UnsafeArgumentError(f"verification command must not start with '-': {command!r}")
    return [shell, flag, command]
