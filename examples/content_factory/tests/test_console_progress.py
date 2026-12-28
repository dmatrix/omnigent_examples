"""Executable spec for ``console/progress.py``, focused on harness errors.

One invariant above all: **a turn that died must leave a visible row.**

``rows_from_items`` originally understood three item types -- ``function_call``,
``function_call_output`` and ``message`` -- and silently discarded everything
else. The session transcript also carries ``type: "error"`` items, which is
where the harness records why a turn stopped. The result, observed live: a
session whose transcript had outgrown the model's context answered every Run
Cycle with

    {"type": "error", "code": "RuntimeError", "source": "harness",
     "message": "inner executor error: Prompt is too long"}

and the console showed an apparently empty progress pane and a bare
``status failed``. The press looked like it had done nothing at all.

Run it either way::

    python examples/content_factory/tests/test_console_progress.py
    pytest examples/content_factory/tests/

Stdlib only; no server is contacted.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

EXAMPLE_ROOT = Path(__file__).resolve().parent.parent


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


prog = _load(EXAMPLE_ROOT / "console" / "progress.py", "progress_under_test")

#: The real payload, copied from a live session.
OVERFLOW = {
    "id": "c72952048c8149f68d497fe36da1026e",
    "type": "error",
    "status": "completed",
    "source": "harness",
    "code": "RuntimeError",
    "message": "inner executor error: Prompt is too long",
}


def _desc(*items: dict) -> list[dict]:
    """Items as the API returns them: newest first."""
    return list(reversed(items))


# -- the regression --------------------------------------------------------


def test_an_error_item_produces_a_row():
    rows = prog.rows_from_items(_desc(OVERFLOW))
    assert len(rows) == 1
    assert rows[0].is_error
    assert "Prompt is too long" in rows[0].text
    assert rows[0].tool == "RuntimeError"


def test_an_error_is_never_silent_even_with_text_suppressed():
    """``include_text=False`` hides chatter; an error is the opposite of that."""
    rows = prog.rows_from_items(_desc(OVERFLOW), include_text=False)
    assert any(row.is_error for row in rows)


def test_an_error_with_no_message_still_shows_something():
    rows = prog.rows_from_items(_desc({"type": "error", "code": "Boom"}))
    assert rows[0].is_error and rows[0].text


def test_a_failed_press_is_not_an_empty_pane():
    """End to end: the exact shape the user hit."""
    rows = prog.rows_from_items(_desc(
        {"type": "message", "role": "user",
         "content": "Run one factory cycle. [cycle-token: 1796776274-27796]"},
        OVERFLOW,
    ))
    assert any(row.is_error for row in rows), "the press would look like a no-op"


# -- last_error ------------------------------------------------------------


def test_last_error_picks_the_newest():
    rows = prog.rows_from_items(_desc(
        {"type": "error", "code": "OldError", "message": "an older failure"},
        {"type": "function_call", "call_id": "c1", "name": "read_backlog",
         "arguments": {}},
        OVERFLOW,
    ))
    found = prog.last_error(rows)
    assert found is not None and "Prompt is too long" in found.text


def test_last_error_is_none_on_a_clean_run():
    rows = prog.rows_from_items(_desc(
        {"type": "function_call", "call_id": "c1", "name": "read_backlog",
         "arguments": {}},
        {"type": "function_call_output", "call_id": "c1", "output": {"ok": True}},
    ))
    assert prog.last_error(rows) is None


# -- the overflow classifier ----------------------------------------------


def test_context_overflow_is_recognised():
    """It decides whether the UI says "retry" or "this session is finished"."""
    assert prog.is_context_overflow(prog.last_error(
        prog.rows_from_items(_desc(OVERFLOW))))


def test_other_failures_are_not_called_overflow():
    for message in ("connection reset by peer",
                    "tool read_backlog raised ValueError",
                    "runner went away"):
        rows = prog.rows_from_items(_desc(
            {"type": "error", "code": "RuntimeError", "message": message}))
        assert not prog.is_context_overflow(prog.last_error(rows)), message


def test_overflow_classifier_ignores_non_errors():
    rows = prog.rows_from_items(_desc(
        {"type": "message", "role": "assistant",
         "content": "the prompt is too long for comfort"}))
    assert not prog.is_context_overflow(prog.last_error(rows))
    assert not prog.is_context_overflow(None)


# -- auth failures are a credential problem, not a broken run -------------

#: The real error, verbatim from a live run.
AUTH = {
    "type": "error",
    "source": "harness",
    "code": "claude_sdk_auth_failed",
    "message": (
        "claude_sdk_auth_failed - Claude SDK provider authentication failed "
        "(authentication_failed, status=403). Check your selected "
        "~/.databrickscfg profile; re-authenticate with databricks auth login "
        "--host https://e2-dogfood.staging.cloud.databricks.com"
    ),
}


def _err(item):
    return prog.last_error(prog.rows_from_items(_desc(item)))


def test_an_auth_failure_is_recognised():
    assert prog.is_auth_failure(_err(AUTH))


def test_an_auth_failure_is_not_a_context_overflow():
    """They need opposite advice: one is retryable the instant a token is
    refreshed, the other can never succeed in that session again."""
    assert not prog.is_context_overflow(_err(AUTH))
    assert not prog.is_auth_failure(_err(OVERFLOW))
    assert prog.is_context_overflow(_err(OVERFLOW))


def test_the_exact_remediation_command_is_extracted():
    """So the console prints the command instead of a vague "re-authenticate"
    that leaves the operator guessing which host and which CLI."""
    assert prog.auth_command(_err(AUTH)) == (
        "databricks auth login --host "
        "https://e2-dogfood.staging.cloud.databricks.com")


def test_other_credential_wordings_are_caught():
    for message in ("401 Unauthorized from provider",
                    "invalid_token: please re-authenticate",
                    "provider returned status=403",
                    "token expired 10 minutes ago",
                    "gateway reports needs-auth"):
        assert prog.is_auth_failure(_err(
            {"type": "error", "code": "E", "message": message})), message


def test_an_ordinary_failure_is_neither():
    row = _err({"type": "error", "code": "RuntimeError",
                "message": "tool read_backlog raised ValueError"})
    assert not prog.is_auth_failure(row)
    assert not prog.is_context_overflow(row)
    assert prog.auth_command(row) == ""


def test_no_command_in_the_text_degrades_gracefully():
    row = _err({"type": "error", "code": "auth_failed",
                "message": "authentication failed, status=403"})
    assert prog.is_auth_failure(row)
    assert prog.auth_command(row) == "", "no command to extract, so none claimed"


def test_the_classifiers_ignore_non_errors():
    for fn in (prog.is_auth_failure, prog.is_context_overflow):
        assert fn(None) is False
    text_row = prog.rows_from_items(_desc(
        {"type": "message", "role": "assistant",
         "content": "authentication failed is a common status=403 cause"}))
    assert not prog.is_auth_failure(prog.last_error(text_row))


# -- nothing else regressed ------------------------------------------------


def test_tool_rows_still_work_alongside_errors():
    rows = prog.rows_from_items(_desc(
        {"type": "function_call", "call_id": "c1", "name": "read_backlog",
         "arguments": {"status": "READY"}},
        {"type": "function_call_output", "call_id": "c1", "output": {"slug": "x"}},
        {"type": "function_call", "call_id": "c2", "name": "publish_content",
         "arguments": {"slug": "x"}},
        OVERFLOW,
    ))
    marks = [row.mark for row in rows]
    assert prog.MARK_OK in marks, "a completed call should still read ok"
    assert prog.MARK_WAIT in marks, "the unanswered call is still parked"
    assert prog.MARK_ERROR in marks


def test_rows_stay_chronological():
    rows = prog.rows_from_items(_desc(
        {"type": "function_call", "call_id": "c1", "name": "read_backlog",
         "arguments": {}},
        OVERFLOW,
    ))
    assert rows[0].tool == "read_backlog"
    assert rows[-1].is_error, "the failure belongs at the end, after the work"


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ok   {name}")
            except AssertionError as exc:
                failures += 1
                print(f"  FAIL {name}: {exc}")
    print(f"\n{'FAILED' if failures else 'all passed'} ({failures} failure(s))")
    raise SystemExit(1 if failures else 0)
