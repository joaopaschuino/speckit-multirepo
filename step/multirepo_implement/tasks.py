"""The member task file grammar, in one place.

A member task file (``<feature>/tasks/<member>.md``) lists its work as
Markdown checkboxes::

    - [ ] T001 open task
    - [X] T002 done task

and may carry YAML front matter (``ready: false``) and a ``## Verification``
section (see :mod:`.verification`). Checkboxes inside HTML comments and fenced
code blocks are examples, not tasks. Every reader of a task file goes through
this module, so "how many tasks are open" has a single answer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import yaml

_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})(?P<info>[^\n]*)")
_CHECKBOX_RE = re.compile(r"^\s*[-*]\s+\[(?P<mark>[ xX])\](?P<rest>.*)$")
_FRONT_MATTER_RE = re.compile(r"\A---[ \t]*\r?\n(?P<body>.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


@dataclass(frozen=True)
class Task:
    """One checkbox: its id (first word after the box, ``""`` if none) and state."""

    id: str
    done: bool


def strip_examples(text: str) -> str:
    """*text* without HTML comments and fenced code blocks."""
    return _strip_fences(_COMMENT_RE.sub("", text))


def _fence_opener(line: str) -> re.Match[str] | None:
    """Match a fence opener, or None for a line that merely looks like one.

    CommonMark: fences are indented at most 3 spaces, and the info string of
    a backtick fence may not contain a backtick — so a paragraph starting
    with an inline ```code``` span does not open a block.
    """
    match = _FENCE_OPEN_RE.match(line)
    if match is None:
        return None
    if match.group("fence")[0] == "`" and "`" in match.group("info"):
        return None
    return match


def _strip_fences(text: str) -> str:
    """Drop fenced code blocks (CommonMark-style) from *text*.

    A block opens with 3+ backticks or tildes and closes only on a line made
    of the same character, at least as long as the opener — so a ````
    block can contain ``` fences. An unclosed block is kept as text: hiding
    the rest of the file could hide real tasks.
    """
    out: list[str] = []
    pending: list[str] = []
    fence: str | None = None
    for line in text.splitlines(keepends=True):
        match = _FENCE_OPEN_RE.match(line)
        if fence is None:
            opener = _fence_opener(line)
            if opener:
                fence = opener.group("fence")
                pending = [line]
            else:
                out.append(line)
            continue
        pending.append(line)
        if (
            match
            and line.strip() == match.group("fence")
            and match.group("fence")[0] == fence[0]
            and len(match.group("fence")) >= len(fence)
        ):
            fence = None
            pending = []
    out.extend(pending)
    return "".join(out)


def task_lines(text: str) -> list[str]:
    """Lines of a task file outside HTML comments and fenced code blocks.

    Checkboxes inside those are examples, not tasks.
    """
    return strip_examples(text).splitlines()


def parse_tasks(text: str) -> list[Task]:
    """Every checkbox task of a task file, in order."""
    tasks: list[Task] = []
    for line in task_lines(text):
        match = _CHECKBOX_RE.match(line)
        if match is None:
            continue
        words = match.group("rest").split(maxsplit=1)
        tasks.append(Task(id=words[0] if words else "", done=match.group("mark") != " "))
    return tasks


def has_task_checkboxes(text: str) -> bool:
    """True when the task file lists at least one ``- [ ]``/``- [x]`` task."""
    return bool(parse_tasks(text))


def open_task_ids(text: str) -> list[str]:
    """Ids of the open (``- [ ]``) tasks, in order."""
    return [task.id for task in parse_tasks(text) if not task.done]


def all_tasks_done(text: str) -> bool:
    """True when the file lists tasks and every one is checked."""
    tasks = parse_tasks(text)
    return bool(tasks) and all(task.done for task in tasks)


def is_marked_ready(text: str) -> bool:
    """False when the task file's YAML front matter sets ``ready: false``."""
    match = _FRONT_MATTER_RE.match(text)
    if match is None:
        return True
    try:
        data = yaml.safe_load(match.group("body"))
    except yaml.YAMLError:
        return True
    if not isinstance(data, dict):
        return True
    ready = data.get("ready", True)
    if isinstance(ready, str):
        return ready.strip().lower() not in ("false", "no", "0")
    return ready is not False
