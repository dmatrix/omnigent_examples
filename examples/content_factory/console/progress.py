"""Turn the session transcript tail into run-progress rows.

The console is not a chat, so this is deliberately lossy: it shows what the
supervisor *did*, one line per tool call, with assistant text folded in as
context. The goal is that when a gate appears you can see why.

Items arrive newest-first (the tail is cheaper to fetch that way) and are
reversed here, so callers render chronologically without thinking about it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

# Tool calls whose arguments are worth summarising inline. Everything else just
# shows the tool name.
_DETAIL = {
    "read_backlog": lambda a: (
        "disk dashboard" if a.get("include_artifacts") else f"next {a.get('status', 'READY')}"
    ),
    "save_artifact": lambda a: " ".join(
        part for part in (a.get("kind", ""), a.get("variant", ""), a.get("slug", "")) if part
    ),
    "read_artifact": lambda a: " ".join(
        part for part in (a.get("kind", ""), a.get("slug", "")) if part
    ),
    "update_backlog": lambda a: f"{a.get('slug', '')} -> {a.get('status', '')}",
    "publish_content": lambda a: str(a.get("slug", "")),
    "post_social": lambda a: " ".join(
        part for part in (a.get("channel", ""), a.get("slug", "")) if part
    ),
    "sys_session_send": lambda a: f"-> {a.get('agent', a.get('agent_name', '?'))}",
}

MARK_OK = "ok"
MARK_FAIL = "fail"
MARK_WAIT = "wait"
MARK_TEXT = "text"

#: A harness-level ``error`` item -- a turn that died rather than a tool that
#: returned a failure. These were previously dropped: the loop below only knew
#: ``function_call``, ``function_call_output`` and ``message``, so a turn
#: killed by, say, ``"inner executor error: Prompt is too long"`` produced an
#: utterly empty progress pane and a bare ``status failed`` elsewhere. The one
#: item that explains the failure is the one that must never be silent.
MARK_ERROR = "error"


@dataclass
class ProgressRow:
    """One line of run progress."""

    mark: str
    tool: str = ""
    detail: str = ""
    text: str = ""
    call_id: str = ""

    @property
    def is_text(self) -> bool:
        return self.mark == MARK_TEXT

    @property
    def is_error(self) -> bool:
        return self.mark == MARK_ERROR


def _as_dict(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _text_of(item: dict) -> str:
    """Pull plain text out of a message item's content blocks."""
    content = item.get("content")
    if isinstance(content, str):
        return content.strip()
    parts = []
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") in ("output_text", "text", "input_text"):
                value = block.get("text")
                if isinstance(value, str):
                    parts.append(value)
    return "\n".join(parts).strip()


def _summarise(tool: str, arguments: dict) -> str:
    formatter = _DETAIL.get(tool)
    if formatter is None:
        return ""
    try:
        return formatter(arguments).strip()
    except Exception:  # noqa: BLE001 - presentation must never break the page
        return ""


def _failed(output: Any) -> bool:
    """Whether a tool result looks like a failure.

    The factory's tools report problems in-band as ``{"error": ...}`` rather
    than raising, and ``read_artifact`` returns a plain string beginning
    ``Artifact not found`` / ``Error:``. Both are treated as failures so a
    broken step is visible instead of looking successful.
    """
    if isinstance(output, dict):
        return bool(output.get("error"))
    if isinstance(output, str):
        head = output.lstrip()[:40]
        return head.startswith("Error:") or head.startswith("Artifact not found")
    return False


def rows_from_items(items: list[dict], *, include_text: bool = True,
                    max_rows: int = 40) -> list[ProgressRow]:
    """Build chronological progress rows from a newest-first item list.

    A ``function_call`` with no matching ``function_call_output`` is still
    parked -- that is exactly the row a pending gate corresponds to, so it is
    marked as waiting rather than hidden.
    """
    ordered = list(reversed(items))

    outputs: dict[str, Any] = {}
    for item in ordered:
        if item.get("type") != "function_call_output":
            continue
        call_id = str(item.get("call_id") or item.get("id") or "")
        if call_id:
            outputs[call_id] = item.get("output")

    rows: list[ProgressRow] = []
    for item in ordered:
        kind = item.get("type")
        if kind == "function_call":
            call_id = str(item.get("call_id") or item.get("id") or "")
            tool = str(item.get("name") or "")
            arguments = _as_dict(item.get("arguments"))
            if call_id in outputs:
                mark = MARK_FAIL if _failed(outputs[call_id]) else MARK_OK
            else:
                mark = MARK_WAIT
            rows.append(
                ProgressRow(mark=mark, tool=tool,
                            detail=_summarise(tool, arguments), call_id=call_id)
            )
        elif kind == "error":
            # ``code`` is a class name ("RuntimeError") and ``message`` the
            # useful part. Rendered unconditionally -- not gated on
            # ``include_text`` -- because this is the opposite of chatter.
            rows.append(ProgressRow(
                mark=MARK_ERROR,
                tool=str(item.get("code") or "error"),
                detail=str(item.get("source") or ""),
                text=str(item.get("message") or "").strip() or "no detail given",
            ))
        elif kind == "message" and include_text:
            if item.get("role") not in (None, "assistant"):
                continue
            text = _text_of(item)
            if text:
                rows.append(ProgressRow(mark=MARK_TEXT, text=text))

    return rows[-max_rows:]


def last_error(rows: list[ProgressRow]) -> ProgressRow | None:
    """The most recent harness error, for surfacing above the pane.

    A failed turn is worth stating once at the top rather than leaving the
    operator to find it in the tail.
    """
    for row in reversed(rows):
        if row.mark == MARK_ERROR:
            return row
    return None


#: Errors whose remedy is a fresh session rather than a retry. A context
#: overflow is permanent for that session: every subsequent turn replays the
#: same oversized transcript and dies the same way, so Run Cycle will fail
#: forever until the session is replaced.
_CONTEXT_OVERFLOW = ("prompt is too long", "context length", "context_length",
                     "too many tokens", "maximum context")


#: Provider-authentication failures. The remedy is outside the console
#: entirely -- re-authenticate a CLI profile -- and crucially the session is
#: NOT broken: once the credential is refreshed the same session runs again.
#: That makes it the opposite case from a context overflow, where retrying can
#: never work, so the two must not share one "it failed" message.
_AUTH_FAILURE = (
    "auth_failed", "authentication_failed", "authentication failed",
    "unauthorized", "invalid_token", "token expired", "needs-auth",
    "re-authenticate", "status=401", "status=403",
)

#: Pulled out of the error text so the console can print the exact command
#: rather than a generic "re-authenticate" that leaves the operator guessing
#: which host and which CLI.
_AUTH_COMMAND = re.compile(
    r"((?:databricks|omnigent|gcloud|aws)\s+[a-z][\w-]*(?:\s+[a-z][\w-]*)*"
    r"(?:\s+--[\w-]+(?:[= ]\S+)?)*)")


def auth_command(row: ProgressRow | None) -> str:
    """The re-authentication command named in an auth error, if any."""
    if not is_auth_failure(row):
        return ""
    match = _AUTH_COMMAND.search(row.text)
    return match.group(1).strip().rstrip(".") if match else ""


def is_auth_failure(row: ProgressRow | None) -> bool:
    """Whether this error means "your credential expired", not "your run broke".

    Worth distinguishing because the fix is a single CLI command and the run is
    then immediately retryable -- no fresh session, nothing lost. Treating it
    like a generic failure sends the operator looking for a problem in the
    factory that is not there.
    """
    if row is None or row.mark != MARK_ERROR:
        return False
    text = f"{row.text} {row.tool} {row.detail}".lower()
    return any(needle in text for needle in _AUTH_FAILURE)


def is_context_overflow(row: ProgressRow | None) -> bool:
    """Whether this error means "this session is finished", not "try again"."""
    if row is None or row.mark != MARK_ERROR:
        return False
    text = f"{row.text} {row.tool}".lower()
    return any(needle in text for needle in _CONTEXT_OVERFLOW)


def waiting_row(rows: list[ProgressRow]) -> ProgressRow | None:
    """The parked call, if any -- the one a gate is blocking on."""
    for row in reversed(rows):
        if row.mark == MARK_WAIT:
            return row
    return None
