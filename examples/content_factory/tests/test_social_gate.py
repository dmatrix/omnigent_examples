"""Executable spec for GATE 2b: human approval of staged social copy.

**The hole this closes.** Gate 2 (R6) approves the *delegation* to
``social_writer``, which happens before any copy exists. R7 then ALLOWs each
``save_artifact(kind="social")`` deliberately, so one article's copy does not
become three prompts. Nothing in between ever showed the human the text. The
live factory proved it: four files reached ``artifacts/social/`` with zero
approvals recorded against any of them, and the only human look at the copy
would have come at gate 3, next to the irreversible post.

Gate 2b is the social twin of gate 1. ``request_social_approval`` is a cheap,
explicit call on a *finished* artifact whose only job is to carry a verdict:
R8 ASKS on it, and R9 refuses ``post_social`` until it has been answered.

Four invariants, each a way the loop could silently fail:

* **An approved article does not imply approved copy.** R9 is a separate record
  from R1's, so a human can sign off the draft and still reject the tweet.
* **A decline records nothing.** The engine withholds ``state_updates`` from an
  unapproved call, so a rejected review leaves ``post_social`` shut, which is
  what makes the revise loop safe to retry.
* **The reason reaches ``social_writer``.** A declined elicitation's content is
  not reliably surfaced to the agent, so the console sends it as a message.
* **A human edit is never overwritten.** If the human edits the staged files,
  ``social_writer`` must not be called at all.

Run it either way::

    python examples/content_factory/tests/test_social_gate.py
    pytest examples/content_factory/tests/

Stdlib only.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

EXAMPLE_ROOT = Path(__file__).resolve().parent.parent
CONSOLE = EXAMPLE_ROOT / "console"
if str(CONSOLE) not in sys.path:
    sys.path.insert(0, str(CONSOLE))


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _stub_omnigent_schema() -> None:
    """The policy imports ``omnigent.policies.schema`` for type aliases only.

    Omnigent is installed as a uv tool, not into this repo's venv, so the
    import fails here. Same stub ``test_publish_gate.py`` uses: the names are
    annotations and never called.
    """
    try:  # pragma: no cover - depends on the environment, not the policy
        import omnigent.policies.schema  # noqa: F401
    except ImportError:
        schema = types.ModuleType("omnigent.policies.schema")
        for name in ("PolicyCallable", "PolicyEvent", "PolicyResponse"):
            setattr(schema, name, dict)
        policies = types.ModuleType("omnigent.policies")
        policies.schema = schema  # type: ignore[attr-defined]
        omnigent = types.ModuleType("omnigent")
        omnigent.policies = policies  # type: ignore[attr-defined]
        sys.modules.setdefault("omnigent", omnigent)
        sys.modules.setdefault("omnigent.policies", policies)
        sys.modules.setdefault("omnigent.policies.schema", schema)


_stub_omnigent_schema()
pg = _load(EXAMPLE_ROOT / "policies" / "publish_gate.py", "pg_social")
cycle = _load(CONSOLE / "cycle.py", "cycle_social")
gates = _load(CONSOLE / "gates.py", "gates_social")

SLUG = "contextual-policies"


class Session:
    """A minimal server-path session.

    ``context.conversation_id`` is required, not decoration: ``_state_available``
    uses it to tell "server engine, nothing approved yet" from "runner-local
    gate, no state at all". Without it every stateful rule defers and R9 never
    fires, which is exactly how this harness first gave false passes.

    Tool output reaches the policy JSON-encoded on the server path, and the tool
    name comes from ``request_data``, not ``data`` -- both mirrored from
    ``test_publish_gate.py``.
    """

    def __init__(self) -> None:
        self.policy = pg.publish_gate()
        self.state: dict[str, object] = {}
        self.context = {"conversation_id": "conv_social_test"}

    def call(self, tool: str, **arguments: object) -> dict:
        return self.policy({
            "type": "tool_call",
            "target": tool,
            "data": {"name": tool, "arguments": arguments},
            "context": self.context,
            "session_state": self.state,
        })

    def result(self, tool: str, payload: dict, **arguments: object) -> dict:
        response = self.policy({
            "type": "tool_result",
            "target": tool,
            "data": {"result": json.dumps(payload)},
            "request_data": {"name": tool, "arguments": arguments},
            "context": self.context,
            "session_state": self.state,
        })
        if response.get("result") != "ASK":
            for update in response.get("state_updates") or []:
                self.state[update["key"]] = update["value"]
        return response

    # -- the two sign-offs -------------------------------------------------
    def approve_article(self, slug: str = SLUG) -> None:
        self.result("update_backlog",
                    {"slug": slug, "old_status": "DRAFTED", "new_status": "APPROVED"},
                    slug=slug, status="APPROVED")

    def approve_copy(self, slug: str = SLUG) -> dict:
        return self.result("request_social_approval",
                           {"slug": slug, "variants": {"x": "t", "linkedin": "p"}},
                           slug=slug)

    def decline_copy(self, slug: str = SLUG) -> dict:
        """A declined call: the policy sees no successful result."""
        return self.result("request_social_approval", {"error": "declined by human"},
                           slug=slug)

    def social_approved(self) -> list[str]:
        return pg._social_approved_slugs(self.state)


# ── R8: the gate itself ────────────────────────────────────────────────────


def test_the_review_asks_once_the_article_is_approved():
    s = Session()
    s.approve_article()
    verdict = s.call("request_social_approval", slug=SLUG)
    assert verdict["result"] == "ASK"
    assert SLUG in verdict["reason"]


def test_the_review_is_denied_before_the_article_is_approved():
    """Copy cannot be signed off ahead of the post it derives from."""
    s = Session()
    verdict = s.call("request_social_approval", slug=SLUG)
    assert verdict["result"] == "DENY"
    assert "gate 1" in verdict["reason"]


def test_the_reason_tells_the_human_where_the_copy_is():
    s = Session()
    s.approve_article()
    reason = s.call("request_social_approval", slug=SLUG)["reason"]
    assert f"artifacts/social/{SLUG}-x.md" in reason
    assert f"artifacts/social/{SLUG}-linkedin.md" in reason
    assert "Nothing is posted either way" in reason


def test_the_ask_survives_the_runner_local_path():
    """``session_state`` is permanently empty on the runner, so a stateful ASK
    would vanish there. R8's ASK is stateless for the same reason R5's is."""
    policy = pg.publish_gate()
    verdict = policy({"type": "tool_call",
                      "data": {"name": "request_social_approval",
                               "arguments": {"slug": SLUG}}})
    assert verdict["result"] == "ASK"


# ── R9: posting needs the copy signed off ──────────────────────────────────


def test_an_approved_article_does_not_imply_approved_copy():
    """The whole point of a separate record."""
    s = Session()
    s.approve_article()
    verdict = s.call("post_social", slug=SLUG, channel="x")
    assert verdict["result"] == "DENY"
    assert "never approved" in verdict["reason"]
    assert "request_social_approval" in verdict["reason"]


def test_posting_opens_once_the_copy_is_approved():
    s = Session()
    s.approve_article()
    s.approve_copy()
    assert s.social_approved() == [SLUG]
    assert s.call("post_social", slug=SLUG, channel="x")["result"] == "ASK"


def test_publishing_the_article_is_not_blocked_by_the_copy_gate():
    """Gate 2b guards the tweet, not the blog post."""
    s = Session()
    s.approve_article()
    assert s.call("publish_content", slug=SLUG)["result"] == "ASK"


def test_approving_one_slugs_copy_does_not_open_another():
    s = Session()
    for slug in (SLUG, "other-slug"):
        s.approve_article(slug)
    s.approve_copy(SLUG)
    assert s.call("post_social", slug=SLUG, channel="x")["result"] == "ASK"
    assert s.call("post_social", slug="other-slug", channel="x")["result"] == "DENY"


# ── the revise loop ────────────────────────────────────────────────────────


def test_a_declined_review_records_nothing_and_keeps_posting_shut():
    """What makes the loop safe to retry: a rejection leaves no approval."""
    s = Session()
    s.approve_article()
    assert s.decline_copy() == {"result": "ALLOW"}  # no state_updates
    assert s.social_approved() == []
    assert s.call("post_social", slug=SLUG, channel="x")["result"] == "DENY"


def test_the_loop_can_be_retried_until_approved():
    s = Session()
    s.approve_article()
    for _ in range(3):
        s.decline_copy()
        assert s.call("request_social_approval", slug=SLUG)["result"] == "ASK"
    s.approve_copy()
    assert s.call("post_social", slug=SLUG, channel="x")["result"] == "ASK"


def test_approving_twice_does_not_duplicate_the_record():
    s = Session()
    s.approve_article()
    s.approve_copy()
    assert s.approve_copy() == {"result": "ALLOW"}
    assert s.social_approved() == [SLUG]


def test_the_revision_note_quotes_the_reason_and_names_the_loop():
    reason = "The X thread buries the hook in tweet 3."
    text = cycle.social_revision_message(SLUG, reason)
    assert f"> {reason}" in text
    assert "social_writer" in text
    assert "request_social_approval" in text
    assert "Do not post anything" in text


def test_a_missing_reason_still_produces_a_usable_note():
    text = cycle.social_revision_message(SLUG, "   ")
    assert "gave no reason" in text
    assert "social_writer" in text


def test_a_human_edit_forbids_social_writer_rewriting_the_copy():
    """Same rule as the blog side: social_writer rewrites what it is given."""
    text = cycle.social_revision_message(SLUG, "I rewrote it", edited=True)
    assert "Do NOT send this to `social_writer`" in text
    assert 'read_artifact(kind="social"' in text


def test_the_article_stays_approved_through_a_copy_revision():
    text = cycle.social_revision_message(SLUG, "too salesy")
    assert "stays APPROVED" in text
    assert "do not mark the entry PUBLISHED" in text


# ── the console card ───────────────────────────────────────────────────────


def _event(tool: str, **arguments):
    return {"elicitation_id": "e1", "params": {
        "message": "approval required",
        "content_preview": json.dumps({"name": tool, "arguments": arguments}),
    }}


def test_the_card_shows_both_variants(tmp_path=None):
    """Before this, every card read kind="draft", so a human approving social
    copy was shown the blog post instead of the text being approved."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        social = root / "artifacts" / "social"
        social.mkdir(parents=True)
        (social / f"{SLUG}-x.md").write_text("the thread", encoding="utf-8")
        (social / f"{SLUG}-linkedin.md").write_text("the post", encoding="utf-8")

        def artifact_path(content_root, kind, slug, variant=""):
            if kind != "social" or not variant:
                return None
            return content_root / "artifacts" / "social" / f"{slug}-{variant}.md"

        card = gates.to_card(_event("request_social_approval", slug=SLUG),
                             "conv", root, artifact_path)
        assert [d.label for d in card.reviewed] == ["x", "linkedin"]
        assert [d.text for d in card.reviewed] == ["the thread", "the post"]
        assert card.gate_label == "GATE 2b"


def test_post_social_card_shows_only_that_channel():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        social = root / "artifacts" / "social"
        social.mkdir(parents=True)
        (social / f"{SLUG}-x.md").write_text("the thread", encoding="utf-8")
        (social / f"{SLUG}-linkedin.md").write_text("the post", encoding="utf-8")

        def artifact_path(content_root, kind, slug, variant=""):
            if kind != "social" or not variant:
                return None
            return content_root / "artifacts" / "social" / f"{slug}-{variant}.md"

        card = gates.to_card(_event("post_social", slug=SLUG, channel="linkedin"),
                             "conv", root, artifact_path)
        assert [d.label for d in card.reviewed] == ["linkedin"]


def test_gate_one_still_shows_the_draft():
    """The generalisation must not regress the blog gate."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        drafts = root / "artifacts" / "drafts"
        drafts.mkdir(parents=True)
        (drafts / f"{SLUG}.md").write_text("the article", encoding="utf-8")

        def artifact_path(content_root, kind, slug, variant=""):
            if kind != "draft":
                return None
            return content_root / "artifacts" / "drafts" / f"{slug}.md"

        card = gates.to_card(
            _event("update_backlog", slug=SLUG, status="APPROVED"),
            "conv", root, artifact_path)
        assert card.draft_text == "the article"
        assert card.gate_label == "GATE 1"


# ── the card must show what is being approved ─────────────────────────────


def _social_tree(tmp):
    """A content root with a blog draft and both social variants."""
    root = Path(tmp)
    (root / "artifacts" / "social").mkdir(parents=True)
    (root / "artifacts" / "drafts").mkdir(parents=True)
    (root / "artifacts" / "drafts" / f"{SLUG}.md").write_text(
        "THE BLOG ARTICLE", encoding="utf-8")
    for variant in ("x", "linkedin"):
        (root / "artifacts" / "social" / f"{SLUG}-{variant}.md").write_text(
            f"THE {variant.upper()} COPY", encoding="utf-8")

    def artifact_path(content_root, kind, slug, variant=""):
        if kind == "draft":
            return content_root / "artifacts" / "drafts" / f"{slug}.md"
        if kind == "social" and variant:
            return content_root / "artifacts" / "social" / f"{slug}-{variant}.md"
        return None

    return root, artifact_path


def _r8_reason() -> str:
    """The policy's own wording, not a paraphrase."""
    s = Session()
    s.approve_article()
    return s.call("request_social_approval", slug=SLUG)["reason"]


def test_the_card_resolves_the_tool_from_the_reason_alone():
    """**The bug that made this look like a blog re-approval.**

    The elicitation preview carries no tool name, so the console recovers it
    from the policy's reason. R8's reason did not name its own tool, the
    recovery found nothing, and ``_review_docs`` defaulted to ``kind="draft"``
    -- so the card rendered the ARTICLE. The human was shown the blog, read it
    as a second blog approval, and approving it actually signed off the social
    copy they never saw.
    """
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root, artifact_path = _social_tree(tmp)
        event = {"elicitation_id": "e1", "params": {
            "message": _r8_reason(),
            "content_preview": json.dumps({"slug": SLUG})}}   # no "name"
        card = gates.to_card(event, "conv", root, artifact_path,
                             social_variants=("x", "linkedin"))
        assert card.tool == "request_social_approval"
        assert card.gate_label == "GATE 2b"
        assert [d.label for d in card.reviewed] == ["x", "linkedin"]
        assert not any("THE BLOG ARTICLE" in d.text for d in card.reviewed), \
            "the social gate must never render the article"


def test_an_unidentifiable_gate_shows_no_document():
    """Showing the wrong document is worse than showing none."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root, artifact_path = _social_tree(tmp)
        event = {"elicitation_id": "e2", "params": {
            "message": "some_other_policy: approve this?",
            "content_preview": json.dumps({"slug": SLUG})}}
        card = gates.to_card(event, "conv", root, artifact_path)
        assert card.reviewed == []
        assert card.draft_text == ""


def test_the_r8_reason_names_its_own_tool():
    """The console's recovery depends on it, as R2's reason already does."""
    assert "request_social_approval" in _r8_reason()


def test_phrase_recovery_survives_a_reworded_reason():
    """Belt and braces: if the tool name is edited out again, a distinctive
    phrase still resolves the card instead of blanking it."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root, artifact_path = _social_tree(tmp)
        event = {"elicitation_id": "e3", "params": {
            "message": "publish_gate: approval required for the social copy of "
                       f"'{SLUG}'. Read it as staged.",
            "content_preview": json.dumps({"slug": SLUG})}}
        card = gates.to_card(event, "conv", root, artifact_path,
                             social_variants=("x", "linkedin"))
        assert card.tool == "request_social_approval"
        assert [d.label for d in card.reviewed] == ["x", "linkedin"]


# ── failing open on a name is the worst default for a gate ────────────────


def test_namespaced_tool_names_still_reach_their_rule():
    """Every rule compares the tool name to a bare constant, so a harness
    prefix made the whole policy degrade to ALLOW -- the one direction a gate
    must never fail."""
    s = Session()
    s.approve_article()
    for prefix in ("mcp__omnigent__", "functions.", "tool:"):
        verdict = s.call(f"{prefix}request_social_approval", slug=SLUG)
        assert verdict["result"] == "ASK", f"{prefix} fell through to {verdict}"


def test_namespaced_post_social_is_still_denied_without_approved_copy():
    s = Session()
    s.approve_article()
    verdict = s.call("mcp__omnigent__post_social", slug=SLUG, channel="x")
    assert verdict["result"] == "DENY"


def test_bare_names_are_left_alone():
    for name in ("post_social", "update_backlog", "save_artifact",
                 "request_social_approval"):
        assert pg._bare_tool(name) == name


def test_an_unrecognised_prefix_does_not_mangle_the_name():
    """Better to miss a rule than to invent a tool name."""
    assert pg._bare_tool("weird-wrapper/post_social") == "weird-wrapper/post_social"
    assert pg._bare_tool("  post_social  ") == "post_social"


# ── the unconditional backstop ────────────────────────────────────────────


def test_the_review_call_has_a_registry_backstop():
    """R8 was loaded and verified to ASK, yet a live call completed with no
    card. A coarse builtin brake on the same tool means the gate holds even
    when publish_gate is not consulted -- the same argument guarded_tools
    already makes for gate 3."""
    import yaml
    cfg = yaml.safe_load((EXAMPLE_ROOT / "config.yaml").read_text(encoding="utf-8"))
    policies = cfg["guardrails"]["policies"]
    brake = next((p for p in policies.values()
                  if "request_social_approval" in
                  (p.get("function", {}).get("arguments", {}).get("guarded_tools") or [])),
                 None)
    assert brake is not None, "no unconditional brake on request_social_approval"
    args = brake["function"]["arguments"]
    assert args["escalate_action"] == "ASK"
    assert args["threshold"] == 0, "a non-zero threshold would let early calls through"
    # Must stay a registry builtin or the example cannot run on a remote server.
    assert brake["function"]["path"].startswith("omnigent.policies.builtins.")


def test_gate_three_keeps_its_own_brake():
    """The new brake must not have displaced the shipping one."""
    import yaml
    cfg = yaml.safe_load((EXAMPLE_ROOT / "config.yaml").read_text(encoding="utf-8"))
    tools = set()
    for p in cfg["guardrails"]["policies"].values():
        tools |= set(p.get("function", {}).get("arguments", {}).get("guarded_tools") or [])
    assert {"publish_content", "post_social", "request_social_approval"} <= tools


# ── the prompt must actually call it ───────────────────────────────────────


def test_the_prompt_tells_the_supervisor_to_call_the_tool():
    """A gate only exists if the tool is called. Gate 3 once said "STOP ...
    ask the human", which raised no card and stranded the cycle with an idle
    session and nothing to approve."""
    text = (EXAMPLE_ROOT / "config.yaml").read_text(encoding="utf-8")
    assert "request_social_approval(slug=<slug>)" in text
    step12 = text.split("12. GATE 3", 1)[1].split("13.", 1)[0]
    assert "in the same turn" in step12
    assert "Do NOT end the turn" in step12


def test_the_prompt_documents_the_revise_loop():
    text = (EXAMPLE_ROOT / "config.yaml").read_text(encoding="utf-8")
    # Split on the numbered-list marker, not a bare "11.": step 10a's own prose
    # says "skip to step 11.", which would truncate the block being checked.
    step10a = text.split("10a. GATE 2b", 1)[1].split("\n  11. ", 1)[0]
    assert "DECLINES" in step10a
    assert "social_writer" in step10a
    assert "again" in step10a
    assert "do not send them to `social_writer`" in step10a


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


# ══ gate 0: the outline review card ════════════════════════════════════════


def test_the_outline_card_shows_the_outline_not_the_draft():
    """The same bug R8's note records, one gate earlier.

    Every card used to read ``kind="draft"``. At gate 0 a draft does not exist
    yet, so defaulting to one would show either nothing or -- worse -- a draft
    left over from a previous cycle, and the human would sign off an angle they
    were never shown.
    """
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        outlines = root / "artifacts" / "outlines"
        drafts = root / "artifacts" / "drafts"
        outlines.mkdir(parents=True)
        drafts.mkdir(parents=True)
        (outlines / f"{SLUG}.md").write_text("## the angle", encoding="utf-8")
        (drafts / f"{SLUG}.md").write_text("a stale draft", encoding="utf-8")

        def artifact_path(content_root, kind, slug, variant=""):
            if kind == "outline":
                return content_root / "artifacts" / "outlines" / f"{slug}.md"
            if kind == "draft":
                return content_root / "artifacts" / "drafts" / f"{slug}.md"
            return None

        card = gates.to_card(_event("request_outline_approval", slug=SLUG),
                             "conv", root, artifact_path)
        assert card.gate_label == "GATE 0"
        assert [d.text for d in card.reviewed] == ["## the angle"]
        assert "a stale draft" not in [d.text for d in card.reviewed]
