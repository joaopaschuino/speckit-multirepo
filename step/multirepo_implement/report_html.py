"""Render the implementation step's executive verification summary."""

import re
from datetime import UTC, datetime
from html import escape
from pathlib import Path

from .contract import CheckResult, MemberResult
from .verification import VERIFICATION_DIR

_STYLE = """
body{font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;margin:2rem auto;max-width:960px;color:#1f2328;padding:0 1rem}
h1{font-size:1.5rem;margin:0 0 .25rem}h2{font-size:1.1rem;margin:2rem 0 .5rem;border-bottom:1px solid #d0d7de;padding-bottom:.25rem}
.meta{color:#59636e}.badge{display:inline-block;padding:.1rem .55rem;border-radius:1rem;font-weight:600;font-size:.85rem}
.ok{background:#dafbe1;color:#116329}.fail{background:#ffebe9;color:#a40e26}.warn{background:#fff8c5;color:#7d4e00}.neutral{background:#eaeef2;color:#424a53}
table{border-collapse:collapse;width:100%}th,td{border:1px solid #d0d7de;padding:.4rem .6rem;text-align:left;vertical-align:top}th{background:#f6f8fa}
.member{border:1px solid #d0d7de;border-left:4px solid #cf222e;border-radius:6px;padding:.5rem 1rem;margin:.75rem 0}
pre{background:#f6f8fa;padding:.5rem;border-radius:4px;white-space:pre-wrap;margin:.25rem 0 .75rem}
footer{margin-top:2rem;color:#59636e;font-size:.85rem}code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
"""


def _check_details(check: CheckResult, feedback: str) -> str:
    if check["timed_out"]:
        feedback_status = status = "timed out"
    else:
        feedback_status = f"exit {check['exit_code']}, expected {check['expected_exit']}"
        status = f"expected exit {check['expected_exit']} · got {check['exit_code']}"
    heading = f"## {check['name']} — {feedback_status}\n\nCommand: `{check['command']}`"
    section = re.search(rf"^{re.escape(heading)}\n\n```text\n(.*?)\n```$", feedback, re.M | re.S)
    tail = section[1] if section else check["log_tail"]
    lines = [line.strip() for line in tail.splitlines() if line.strip()]
    errors = [line for line in lines if re.search(r"\b(error|fail\w*|fatal|exception)\b", line, re.I)]
    context = escape("\n".join((errors or lines)[-2:]))
    details = f"<p><strong>{escape(check['name'])}</strong> — {escape(status)}</p>"
    return details + (f"<pre>{context}</pre>" if context else "")


def _badge(status: str, color: str) -> str:
    return f'<span class="badge {escape(color)}">{escape(status)}</span>'


def _row(repo: str, status: str, color: str, attempts: int | None, checks: list[CheckResult]) -> str:
    failed_names = ", ".join(check["name"] for check in checks) or "—"
    count = "—" if attempts is None else str(attempts)
    return (
        f"<tr><td>{escape(repo)}</td><td>{_badge(status, color)}</td>"
        f"<td>{escape(count)}</td><td>{escape(failed_names)}</td></tr>"
    )


def _attention(repo: str, details: str) -> str:
    return f'<div class="member"><h3>{escape(repo)}</h3>{details}</div>'


def write_report_html(
    report_path: Path,
    feature_dir: Path,
    results: list[MemberResult],
    waves: list[list[str]],
    stopped_after_wave: int | None,
    run_id: str | None,
) -> Path:
    feature = escape(feature_dir.name)
    timestamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M")
    run = f" · run <code>{escape(run_id)}</code>" if run_id else ""
    verified = 0
    rows: list[str] = []
    attention: list[str] = []
    sources = [f"{VERIFICATION_DIR}/report.md"]
    if (events_path := report_path.with_name("events.jsonl")).is_file():
        sources.append(f"{VERIFICATION_DIR}/{events_path.name}")
    for result in results:
        repo = result["repo"]
        status = result["status"]
        verification = result.get("verification")
        checks = [c for c in verification["commands"] if c["status"] != "passed"] if verification else []
        verified += int(verification is not None and verification["status"] == "verified")
        label = f"{status} · {verification['status']}" if verification else status
        color = (
            "fail" if status == "failed" else
            "warn" if status in ("missing", "not-ready") else
            "ok" if verification and verification["status"] == "verified" else
            "neutral"
        )
        rows.append(_row(repo, label, color, result.get("attempts", 0), checks))

        log_path = report_path.with_name(f"{repo}.log")
        feedback_path = report_path.with_name(f"{repo}.feedback.md")
        sources.extend(f"{VERIFICATION_DIR}/{p.name}" for p in (log_path, feedback_path) if p.is_file())
        if (dispatch_log := result.get("dispatch_log")) and (dispatch_path := Path(dispatch_log)).is_file():
            sources.append(f"{VERIFICATION_DIR}/{dispatch_path.name}")
        if checks:
            try:
                feedback = feedback_path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                feedback = ""
            attention.append(_attention(repo, "".join(_check_details(check, feedback) for check in checks)))
        elif status in ("failed", "missing", "not-ready"):
            reason = result.get("error") or result.get("reason")
            if not reason:
                reason = "timed out" if result.get("timed_out") else f"exit {result['exit_code']}"
            attention.append(_attention(repo, f"<p>{escape(reason)}</p>"))

    if stopped_after_wave is not None:
        reason = escape(f"stopped after wave {stopped_after_wave + 1} failed")
        for wave in waves[stopped_after_wave + 1:]:
            for repo in wave:
                rows.append(_row(repo, "not dispatched", "warn", None, []))
                attention.append(_attention(repo, f"<p>{reason}</p>"))

    failed = any(result["status"] == "failed" for result in results)
    badge = _badge("failed", "fail") if failed else _badge("completed", "ok")
    sources.append("tasks.md")
    if run_id:
        sources.append(f"specify workflow status {run_id}")
    footer = " · ".join(f"<code>{escape(source)}</code>" for source in sources)
    html = (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        f"<title>Verification — {feature}</title><style>{_STYLE}</style></head><body>\n"
        f'<header><h1>{feature}</h1><p class="meta">{escape(timestamp)} UTC{run}</p>'
        f"<p>Implementation: {badge} <strong>{escape(f'{verified}/{len(rows)}')} members verified</strong></p></header>\n"
        "<h2>Summary</h2>\n<table><tr><th>Member</th><th>Status</th><th>Attempts</th><th>Failed checks</th></tr>\n"
        + "\n".join(rows) + "</table>\n"
        "<h2>Requires attention</h2>\n"
        + ("\n".join(attention) or "<p>Nothing requires attention.</p>") + "\n"
        f"<footer><p>Sources (relative to the feature directory): {footer}</p></footer>\n</body></html>\n"
    )
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(html, encoding="utf-8")
    return report_path
