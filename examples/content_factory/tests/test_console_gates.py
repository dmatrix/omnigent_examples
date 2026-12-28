"""Executable spec for ``console/gates.py``.

No server, no Streamlit: these are pure transformations from a raw
``response.elicitation_request`` payload to a renderable card. That matters
because the framework fills ``content_preview`` three different ways and the
console must recover the slug from all of them -- it is the slug that lets the
console read the draft off disk and show you what you are approving.

Run it either way::

    python examples/content_factory/tests/test_console_gates.py
    pytest examples/content_factory/tests/

Stdlib only.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

EXAMPLE_ROOT = Path(__file__).resolve().parent.parent


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # Registered BEFORE exec: @dataclass resolves its own module out of
    # sys.modules while processing the class, so a module loaded by path and
    # left unregistered fails with AttributeError on None.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


gates = _load(EXAMPLE_ROOT / "console" / "gates.py", "gates_under_test")
cs = _load(EXAMPLE_ROOT / "content_store.py", "content_store_for_gates")

SESSION = "conv_test"


def _event(preview, message="publish_gate: approval required", **params):
    body = {"message": message, "content_preview": preview}
    body.update(params)
    return {"elicitation_id": "elicit_abc", "params": body}


# -- slug recovery from all three content_preview shapes -------------------


def test_slug_from_hook_path_preview():
    """Native-harness hook writes json.dumps({"name", "arguments"})."""
    preview = json.dumps({"name": "publish_content", "arguments": {"slug": "contextual-policies"}})
    card = gates.to_card(_event(preview), SESSION)
    assert card.tool == "publish_content"
    assert card.slug == "contextual-policies"


def test_slug_from_relay_path_preview_which_has_no_tool_name():
    """Relay path writes the raw arguments JSON, with no tool name at all."""
    preview = json.dumps({"slug": "contextual-policies", "status": "APPROVED"})
    card = gates.to_card(_event(preview, message="publish_gate: update_backlog needs approval"), SESSION)
    assert card.slug == "contextual-policies"
    # recovered from the reason text, since the preview carries no name
    assert card.tool == "update_backlog"


def test_slug_from_executor_adapter_preview():
    """Executor adapter writes tool_name(<preview>)."""
    preview = 'post_social({"slug": "alpha-beta", "channel": "x"})'
    card = gates.to_card(_event(preview), SESSION)
    assert card.tool == "post_social"
    assert card.slug == "alpha-beta"


def test_slug_from_prose_when_preview_is_useless():
    """Gate 2 names approved slugs in prose, not in the arguments."""
    message = "publish_gate: R6 - social delegation for `contextual-policies` needs approval"
    card = gates.to_card(_event("", message=message), SESSION)
    assert card.slug == "contextual-policies"


def test_prose_fallback_requires_a_hyphen_so_plain_words_are_not_slugs():
    card = gates.to_card(_event("", message="publish_gate: the `draft` needs approval"), SESSION)
    assert card.slug == ""


def test_truncated_preview_degrades_instead_of_raising():
    """content_preview is cut at 1024 chars, so it can be invalid JSON."""
    preview = '{"slug": "contextual-policies", "content": "' + "x" * 50
    card = gates.to_card(_event(preview), SESSION)
    assert card.slug == ""
    assert card.elicitation_id == "elicit_abc"


def test_arguments_given_as_a_json_string_are_decoded():
    preview = json.dumps({"name": "publish_content", "arguments": json.dumps({"slug": "alpha-one"})})
    assert gates.to_card(_event(preview), SESSION).slug == "alpha-one"


# -- gate labelling --------------------------------------------------------


def test_update_backlog_to_approved_is_gate_one():
    preview = json.dumps({"name": "update_backlog", "arguments": {"slug": "a-b", "status": "APPROVED"}})
    card = gates.to_card(_event(preview), SESSION)
    assert card.gate_label == "GATE 1"
    assert card.is_factory_gate
    assert card.title == "GATE 1 - update_backlog"


def test_publish_content_is_gate_three():
    preview = json.dumps({"name": "publish_content", "arguments": {"slug": "a-b"}})
    assert gates.to_card(_event(preview), SESSION).gate_label == "GATE 3"


def test_a_non_factory_ask_still_renders_as_a_card():
    """user_daily_cost_budget and sys_scheduled_task_create also ASK.

    A queue that only understood the three content gates would drop these and
    leave the turn parked with nothing on screen to answer.
    """
    card = gates.to_card(
        _event("", message="user_daily_cost_budget: spend reached $5.50",
               policy_name="user_daily_cost_budget"),
        SESSION,
    )
    assert card.gate_label == ""
    assert card.is_factory_gate is False
    assert card.title == "user_daily_cost_budget"
    assert card.elicitation_id == "elicit_abc"


# -- the resolve target ----------------------------------------------------


def test_resolve_target_defaults_to_the_polled_session():
    assert gates.to_card(_event(""), SESSION).session_id == SESSION


def test_a_mirrored_child_prompt_resolves_against_its_own_session():
    """Resolving against the parent would answer the wrong prompt."""
    card = gates.to_card(_event("", target_session_id="conv_child"), SESSION)
    assert card.session_id == "conv_child"


# -- the draft preview, read off disk -------------------------------------


def test_draft_is_read_from_disk_for_the_cards_slug():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        draft = cs.artifact_path(root, "draft", "contextual-policies")
        draft.parent.mkdir(parents=True)
        draft.write_text("# Real draft\n\nbody\n", encoding="utf-8")
        preview = json.dumps({"name": "publish_content", "arguments": {"slug": "contextual-policies"}})
        card = gates.to_card(_event(preview), SESSION, root, cs.artifact_path)
        assert card.draft_text.startswith("# Real draft")
        assert card.draft_path == draft


def test_a_missing_draft_leaves_the_card_renderable():
    with tempfile.TemporaryDirectory() as tmp:
        preview = json.dumps({"name": "publish_content", "arguments": {"slug": "absent-slug"}})
        card = gates.to_card(_event(preview), SESSION, Path(tmp), cs.artifact_path)
        assert card.draft_text == ""
        assert card.draft_path is None
        assert card.slug == "absent-slug"


# -- age and the auto-deny deadline ---------------------------------------


def test_age_note_shows_the_auto_deny_deadline():
    raised = datetime.now(timezone.utc) - timedelta(minutes=4)
    card = gates.to_card(_event("", raised_at=raised.isoformat()), SESSION)
    note = card.age_note()
    assert "waiting 4m" in note
    assert "auto-denies in 23h" in note


def test_a_card_past_the_timeout_says_so():
    raised = datetime.now(timezone.utc) - timedelta(seconds=gates.DEFAULT_ASK_TIMEOUT_S + 60)
    card = gates.to_card(_event("", raised_at=raised.isoformat()), SESSION)
    assert "likely already denied" in card.age_note()


def test_a_card_with_no_timestamp_does_not_invent_one():
    card = gates.to_card(_event(""), SESSION)
    assert card.raised_at is None
    assert card.age_seconds() is None
    assert card.age_note() == "waiting"


def test_a_zulu_timestamp_is_treated_as_utc():
    raised = (datetime.now(timezone.utc) - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    card = gates.to_card(_event("", raised_at=raised), SESSION)
    assert card.raised_at is not None and card.raised_at.tzinfo is not None


# -- snapshot to queue ----------------------------------------------------


def test_cards_from_snapshot_orders_oldest_first():
    now = datetime.now(timezone.utc)
    snapshot = {
        "pending_elicitations": [
            {"elicitation_id": "new", "params": {"message": "b",
             "raised_at": (now - timedelta(minutes=1)).isoformat()}},
            {"elicitation_id": "old", "params": {"message": "a",
             "raised_at": (now - timedelta(minutes=9)).isoformat()}},
        ]
    }
    assert [c.elicitation_id for c in gates.cards_from_snapshot(snapshot, SESSION)] == ["old", "new"]


def test_no_pending_elicitations_key_yields_no_cards():
    assert gates.cards_from_snapshot({}, SESSION) == []
    assert gates.cards_from_snapshot({"pending_elicitations": None}, SESSION) == []


def test_non_dict_entries_are_skipped_not_fatal():
    snapshot = {"pending_elicitations": ["junk", {"elicitation_id": "ok", "params": {}}]}
    assert [c.elicitation_id for c in gates.cards_from_snapshot(snapshot, SESSION)] == ["ok"]


if __name__ == "__main__":
    failures = 0
    for name, case in sorted(globals().items()):
        if name.startswith("test_") and callable(case):
            try:
                case()
                print(f"ok   {name}")
            except AssertionError as exc:
                failures += 1
                print(f"FAIL {name}: {exc}")
    print(f"\n{failures} failure(s)")
    sys.exit(1 if failures else 0)
