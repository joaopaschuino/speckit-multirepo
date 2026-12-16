"""Property-based tests for the task file grammar and the dependency waves.

Generators build documents from known parts (tasks, noise, hidden examples,
verification commands), so each property states what the parsers must
recover; Hypothesis shrinks any failure to a minimal document.
"""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from conftest import load_step_package

step = load_step_package()
tasks = step.tasks
verification = step.verification
workspace = step.workspace

task_ids = st.from_regex(r"T[0-9]{3}", fullmatch=True)

#: Lines that are never tasks (no "[ ]" right after a bullet and whitespace).
noise_lines = st.sampled_from(
    [
        "",
        "# Tasks",
        "## Notes",
        "Some paragraph text.",
        "- plain bullet",
        "- [?] not a checkbox",
        "-[ ] T999 needs a space after the bullet",
        "+ [ ] T998 plus bullets are not part of the grammar",
        "   continuation line",
    ]
)


@st.composite
def task_line(draw) -> tuple[object, str]:
    indent = draw(st.sampled_from(["", " ", "  ", "    ", "\t"]))
    bullet = draw(st.sampled_from("-*"))
    gap = draw(st.sampled_from([" ", "  ", "   ", "\t", " \t"]))
    mark = draw(st.sampled_from([" ", "x", "X"]))
    task_id = draw(task_ids)
    tail = draw(st.sampled_from(["", " implement it", "\tsplit by a tab", " fix `bug` [ ] later"]))
    return tasks.Task(id=task_id, done=mark != " "), f"{indent}{bullet}{gap}[{mark}] {task_id}{tail}"


@st.composite
def hidden_block(draw) -> str:
    """Task lines inside a fenced code block or an HTML comment."""
    body = "\n".join(line for _, line in draw(st.lists(task_line(), min_size=1, max_size=3)))
    if draw(st.booleans()):
        return f"<!--\n{body}\n-->"
    fence = draw(st.sampled_from("`~")) * draw(st.integers(3, 5))
    info = draw(st.sampled_from(["", "markdown", "bash"]))
    return f"{fence}{info}\n{body}\n{fence}"


@st.composite
def task_document(draw) -> tuple[list[object], str]:
    """A task file mixing tasks, noise and hidden examples; returns (visible tasks, text)."""
    parts = draw(
        st.lists(
            st.one_of(
                task_line().map(lambda item: ("task", item)),
                noise_lines.map(lambda line: ("noise", line)),
                hidden_block().map(lambda block: ("hidden", block)),
            ),
            max_size=12,
        )
    )
    expected = [part[1][0] for part in parts if part[0] == "task"]
    lines = [part[1][1] if part[0] == "task" else part[1] for part in parts]
    return expected, "".join(f"{line}\n" for line in lines)


def test_open_task_id_ignores_extra_spaces_after_the_bullet():
    """Regression: "-  [ ] T002" used to report the open task as "]"."""
    assert tasks.open_task_ids("-  [ ] T002 do it\n") == ["T002"]


@given(task_document())
def test_parse_tasks_recovers_exactly_the_visible_tasks(document):
    expected, text = document
    assert tasks.parse_tasks(text) == expected


@given(task_document())
def test_task_queries_agree_with_parse_tasks(document):
    expected, text = document
    assert tasks.open_task_ids(text) == [task.id for task in expected if not task.done]
    assert tasks.has_task_checkboxes(text) == bool(expected)
    assert tasks.all_tasks_done(text) == (bool(expected) and all(task.done for task in expected))


@given(st.lists(task_line(), min_size=1, max_size=4))
def test_unclosed_fence_keeps_the_tasks_after_it(items):
    text = "```bash\n" + "".join(f"{line}\n" for _, line in items)
    assert tasks.parse_tasks(text) == [task for task, _ in items]


# -- ## Verification section --------------------------------------------------

command_texts = st.from_regex(r"[a-z][a-z0-9 ./=_-]{0,20}[a-z0-9]", fullmatch=True)
check_names = st.from_regex(r"[a-z][a-z0-9-]{0,8}", fullmatch=True)


@st.composite
def verification_document(draw) -> tuple[list[tuple[str | None, str, int]], str]:
    """A task file whose Verification section lists known commands among decoys."""
    commands = draw(
        st.lists(
            st.tuples(st.none() | check_names, command_texts, st.none() | st.integers(0, 3)),
            max_size=5,
        )
    )
    lines = []
    for name, command, code in commands:
        label = f"{name}: " if name else ""
        suffix = f" → exit {code}" if code is not None else ""
        lines.append(f"- {label}`{command}`{suffix}")
        if draw(st.booleans()):
            lines.append(draw(st.sampled_from(["<!-- - decoy: `rm -rf /` -->", "```\n- decoy: `false`\n```"])))
    head = "".join(f"{line}\n" for _, line in draw(st.lists(task_line(), max_size=3)))
    text = head + "\n## Verification\n\n" + "\n".join(lines) + "\n\n## Next section\n\n- after: `ignored`\n"
    return [(name, command, code or 0) for name, command, code in commands], text


@given(verification_document())
def test_parse_verification_recovers_exactly_the_listed_commands(document):
    expected, text = document
    parsed = verification.parse_verification(text)
    assert parsed is not None
    assert [(c.command, c.expected_exit) for c in parsed] == [(cmd, code) for _, cmd, code in expected]
    for index, (command, (name, _, _)) in enumerate(zip(parsed, expected, strict=True), start=1):
        assert command.name == (name or f"check-{index}")


# -- dependency waves --------------------------------------------------------


@st.composite
def dag_and_participants(draw) -> tuple[dict[str, tuple[str, ...]], list[str]]:
    """An acyclic graph (members depend only on lower-numbered ones) and a participant subset."""
    size = draw(st.integers(1, 8))
    ids = [f"m{index}" for index in range(size)]
    graph = {
        member: tuple(draw(st.lists(st.sampled_from(ids[:index]), unique=True)) if index else ())
        for index, member in enumerate(ids)
    }
    participants = draw(st.lists(st.sampled_from(ids), unique=True))
    return graph, participants


@given(dag_and_participants())
def test_waves_place_each_participant_one_wave_after_its_latest_dependency(case):
    graph, participants = case
    waves = workspace.topological_waves(participants, graph)

    flat = [member for wave in waves for member in wave]
    assert sorted(flat) == sorted(participants)
    assert all(wave == sorted(wave) and wave for wave in waves)
    level = {member: index for index, wave in enumerate(waves) for member in wave}
    for member in participants:
        deps = [dep for dep in graph[member] if dep in level]
        assert level[member] == (1 + max(level[dep] for dep in deps) if deps else 0)


@given(dag_and_participants(), st.data())
def test_waves_reject_a_cycle_among_participants(case, data):
    graph, participants = case
    if len(participants) < 2:
        participants = list(graph)[:2] if len(graph) >= 2 else participants
    if len(participants) < 2:
        return
    first, second = data.draw(st.permutations(participants))[:2]
    cyclic = {**graph, first: (*graph[first], second), second: (*graph[second], first)}
    with pytest.raises(workspace.WorkspaceError, match="cycle"):
        workspace.topological_waves(participants, cyclic)
