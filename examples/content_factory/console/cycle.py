"""Which slug to run, where it picks up, and what to tell the supervisor.

The Run control used to be a single button that always meant "pull the next
READY entry and do the whole workflow". That is the supervisor's step 1, and it
has two problems. The smaller one: you cannot choose. The larger one: once the
backlog has no READY entries left -- which is its normal condition after a few
cycles -- the button cannot do anything at all, while four DRAFTED entries sit
there needing an editor verdict.

So the control picks a **target** instead, and a target carries its own
resume point: a slug already part-way through the workflow re-enters at the
step its on-disk state has earned, rather than restarting from the outline.

Resume map, against the 13-step workflow in ``config.yaml``:

===========  ======  ===================================================
status       step    why
===========  ======  ===================================================
READY        2       nothing staged; outline, then gate 0
OUTLINED     2a      gate 0 is re-run first -- see :func:`_outlined_why`
DRAFTED      6       draft is on disk, needs an editor verdict
EDITED       6       legal-but-unused status, treated as DRAFTED
APPROVED     8       gate 1 is re-run first -- see :func:`_approved_why`
PUBLISHED    --      not resumable; excluded from the list
===========  ======  ===================================================

**Why OUTLINED does not resume at step 3.** Like ``APPROVED``, and for the same
reason: the backlog status records that gate 0 was answered once, but
``publish_gate`` keeps its approved-outline record in *session state*, so a later
session holds no proof of it and R11 denies the draft staging outright. The
resume therefore re-runs gate 0 -- an idempotent re-approve -- unless gate 0 was
already answered in THIS session, in which case it goes straight to step 3.

A DRAFTED entry whose draft is *missing* from disk falls back to step 2: the
backlog says drafted, the artifact says otherwise, and the artifact wins.

**Why APPROVED does not resume at step 9.** It looks like it should -- gate 1
already happened, so social derivation is next. But ``publish_gate``'s
``_publish_gate_approved_slugs`` record lives in **session state**, not on
disk, and no REST route exposes it (verified: the session snapshot has no
``session_state`` key). After a restart, or in any new session, the policy has
no memory of that approval, so R6 DENIES the ``social_writer`` delegation and
R7 DENIES staging the copy. Re-running the gate-1 write re-establishes the
record, and it is idempotent on disk -- the entry is already APPROVED. Since
the console cannot tell whether the record is present, it always re-runs it;
the cost is one extra approval card, and the alternative is a hard DENY.

Pure functions over plain dicts: no Streamlit, no server, no disk.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

#: Sentinel for "every resumable slug, in backlog order".
RUN_ALL = "*"

#: Statuses that are finished. Everything else is resumable.
TERMINAL = ("PUBLISHED",)


@dataclass(frozen=True)
class HumanEdit:
    """A draft the human rejected and (probably) edited by hand.

    Built from a decline receipt in ``state.declined_gates``. Its whole purpose
    is to change *one* thing about the resume instruction: the editor may judge
    the draft, but ``blog_writer`` must not rewrite it.
    """

    slug: str
    declined_at: str = ""
    reason: str = ""
    #: ``True``/``False``, or ``None`` when the console cannot tell -- which is
    #: reported as uncertainty rather than guessed either way.
    changed: bool | None = None


#: What an APPROVED slug must actually do. Spelled out step by step because the
#: supervisor skipped the whole social branch: both variants were already on
#: disk, so it treated the work as done and jumped from gate 1 to the cycle log.
#: Existing files are not evidence of approval -- staging is unguarded, and four
#: files reached disk with no human having seen any of them.
SOCIAL_SEQUENCE = (
    "Then run the social branch to completion, in this order, and do not stop "
    "part-way:\n"
    "  (a) send the re-read draft to `social_writer` (this does NOT ask -- "
    "gate 1 already signed that draft);\n"
    "  (b) stage BOTH variants with `save_artifact(kind=\"social\", "
    "slug=\"{slug}\", variant=\"x\")` and the same for `variant=\"linkedin\"`;\n"
    "  (c) call `request_social_approval(slug=\"{slug}\")` in the same turn. This "
    "is gate 2b and it is MANDATORY -- it is the only point a human reads the "
    "copy, and `post_social` is DENIED until it is approved;\n"
    "  (d) only then write the cycle log and go to gate 3.\n"
    "Do NOT skip to the cycle log or the dashboard before (c) has been answered."
)

#: Already-staged copy is the trap that caused the skip.
STAGED_ALREADY = (
    " Note: social copy for `{slug}` is ALREADY staged on disk. That is not an "
    "approval and it does not mean the step is done -- staging is unguarded, so "
    "nobody has necessarily read it. Re-read both variants with "
    "`read_artifact(kind=\"social\", slug=\"{slug}\", variant=...)`, keep them if "
    "they still fit the signed draft, and call "
    "`request_social_approval(slug=\"{slug}\")` on what is there. Re-stage only if "
    "the draft changed."
)

#: The clause that protects a hand-edited draft.
#:
#: Step 7 of the workflow sends editor feedback to ``blog_writer``, which
#: re-stages a rewritten draft. On a draft the human just edited by hand that
#: is destructive: their words are replaced by the model's. So on this route
#: the loop is cut -- the editor still judges, but a REVISE comes back to the
#: human instead of to ``blog_writer``.
NO_OVERWRITE = (
    "This draft was edited by a human after they declined gate 1, so the file "
    "on disk is the human's text and must not be rewritten. If `editor` returns "
    "REVISE or REJECT, do NOT send the feedback to `blog_writer` and do NOT "
    "re-stage the draft -- that would overwrite the human's words. Instead report "
    "the editor's verdict and its feedback verbatim, confirm the draft on disk is "
    "unchanged, and stop the cycle for this slug so the human can decide. Only a "
    "PASS continues to gate 1."
)

#: Mirrors step 9's wording, which step 6 lacks. Named explicitly because
#: "read what is on disk" is not an instruction a model reliably acts on, and
#: the stale-copy failure is silent: the human's edits simply vanish.
REREAD = (
    "Call `read_artifact(kind=\"draft\", slug=\"{slug}\")` FIRST and review the "
    "text it returns. Do not use any copy of this draft already in your context "
    "-- it is stale, and a human may have edited the file since it was staged."
)


@dataclass(frozen=True)
class Target:
    """One runnable backlog entry, and where it re-enters the workflow."""

    slug: str
    status: str
    step: int
    #: Short phrase for the dropdown, e.g. ``"editor verdict"``.
    where: str
    #: The justification handed to the supervisor, so the instruction is
    #: self-explaining rather than an unexplained step number.
    why: str

    @property
    def label(self) -> str:
        """Dropdown text: slug, status, and where it will pick up."""
        return f"{self.slug}  ·  {self.status} → step {self.step} ({self.where})"


#: What an OUTLINED slug must do, spelled out because the draft is DENIED by
#: policy until gate 0's record exists in this session.
OUTLINE_SEQUENCE = (
    " Then run the drafting branch to completion: (a) send the approved outline "
    "and the backlog entry to `blog_writer` and ask for the DRAFT; (b) stage it "
    "with `save_artifact(kind=\"draft\", slug=\"{slug}\")`; (c) write "
    "`update_backlog(slug=\"{slug}\", status=\"DRAFTED\")`; (d) re-read the draft "
    "from disk and send it to `editor`."
)


def _outlined_why(slug: str) -> str:
    return (
        f"`{slug}` is already OUTLINED on disk, so step 2a's "
        f"`request_outline_approval(slug=\"{slug}\")` is a repeat review -- run it "
        f"anyway. The publish gate records human-approved outlines in session "
        f"state, not on disk, and this session may not hold that record; without "
        f"it R11 DENIES staging the draft. Re-approving restores the record. "
        f"Call `read_artifact(kind=\"outline\", slug=\"{slug}\")` FIRST and review "
        f"the outline it returns -- a human may have edited it since it was "
        f"staged, and your copy is stale."
    )


def _approved_why(slug: str) -> str:
    return (
        f"`{slug}` is already APPROVED on disk, so step 8's "
        f"`update_backlog(slug=\"{slug}\", status=\"APPROVED\")` is a repeat write "
        f"-- run it anyway. The publish gate records human-approved slugs in "
        f"session state, not on disk, and this session may not hold that record; "
        f"without it R6 denies the social delegation and R7 denies staging the "
        f"copy. The write is idempotent, and re-approving restores the record."
    )


def _target(slug: str, status: str, *, has_draft: bool, has_social: bool,
            gate1_done: bool = False, gate0_done: bool = False,
            has_outline: bool = False) -> Target:
    if status == "READY":
        return Target(slug, status, 2,
                      "outline, then gate 0",
                      f"`{slug}` is READY with nothing staged, so run the whole "
                      f"workflow for it -- but take this slug, not whatever "
                      f"`read_backlog` would return. Ask `blog_writer` for an "
                      f"OUTLINE first, stage it, then call "
                      f"`request_outline_approval(slug=\"{slug}\")` in the same "
                      f"turn. Do not draft anything before that gate is "
                      f"approved: R11 DENIES it.")
    if status == "OUTLINED":
        if not has_outline:
            return Target(slug, status, 2,
                          "outline missing, restage",
                          f"the backlog says OUTLINED for `{slug}`, but no outline "
                          f"is on disk at `artifacts/outlines/{slug}.md`. Trust the "
                          f"disk: ask `blog_writer` for the outline again from "
                          f"step 2.")
        if gate0_done:
            # Gate 0 was answered in THIS session, so the policy's approved-
            # outline record exists and R11 will pass. Re-asking would raise a
            # card for an angle the human signed off minutes ago.
            return Target(
                slug, status, 3, "draft from the approved outline",
                f"`{slug}` is OUTLINED and its gate 0 was already approved in "
                f"this session, so the publish gate's approved-outline record "
                f"is in place. Do NOT re-raise gate 0."
                + OUTLINE_SEQUENCE.format(slug=slug))
        return Target(slug, status, 2,
                      "re-approve outline, then draft",
                      _outlined_why(slug) + OUTLINE_SEQUENCE.format(slug=slug))
    if status in ("DRAFTED", "EDITED"):
        if not has_draft:
            return Target(slug, status, 2,
                          "draft missing, restage",
                          f"the backlog says {status} for `{slug}`, but no draft is "
                          f"on disk at `artifacts/drafts/{slug}.md`. Trust the disk: "
                          f"stage the outline and draft again from step 2.")
        return Target(slug, status, 6,
                      "editor verdict",
                      f"`{slug}` has a staged draft at `artifacts/drafts/{slug}.md` "
                      f"and the backlog says {status}, so it needs an editor "
                      f"verdict next. Do not re-draft it. "
                      + REREAD.format(slug=slug))
    if status == "APPROVED":
        staged = (" Social copy is already staged, so re-stage it only if the "
                  "re-read draft has changed.") if has_social else ""
        if gate1_done:
            # Gate 1 was answered in THIS session, so the policy's approved-slug
            # record exists and R6/R7 will pass. Re-asking would raise a card
            # for a draft the human already signed off minutes ago.
            return Target(
                slug, status, 9, "social copy and its approval",
                f"`{slug}` is APPROVED and its gate 1 was already approved in this "
                f"session, so the publish gate's approved-slug record is in place. "
                f"Do NOT write APPROVED again and do NOT re-raise gate 1. "
                + REREAD.format(slug=slug) + " " + SOCIAL_SEQUENCE.format(slug=slug)
                + (STAGED_ALREADY.format(slug=slug) if has_social else ""))
        return Target(slug, status, 8, "re-approve, then social",
                      _approved_why(slug) + " " + REREAD.format(slug=slug) + " "
                      + SOCIAL_SEQUENCE.format(slug=slug)
                      + (STAGED_ALREADY.format(slug=slug) if has_social else ""))
    # An unknown status is still offered, from the top, rather than hidden.
    return Target(slug, status, 2, "unknown status, from the top",
                  f"`{slug}` has status {status}, which this console does not "
                  f"recognise. Re-read its state from disk before acting.")


def gate1_approved_from_items(items: list[dict]) -> frozenset:
    """Slugs whose gate-1 write actually succeeded in this session.

    **Why the transcript and not a console-local note.** ``publish_gate``
    records approved slugs in session state and no REST route exposes it, so
    the console cannot ask. The obvious workaround -- remember the approvals
    this console handed over -- is wrong in three ways: it forgets on restart,
    it misses approvals answered in another tab or the terminal REPL, and it
    can claim an approval the policy never recorded. The transcript has none of
    those problems. A ``update_backlog(status="APPROVED")`` call paired with a
    successful output *is* the event that made the policy write the record, so
    reading it back is the same fact from the same source.

    :param items: Raw session items, newest-first or oldest-first; order does
        not matter here because calls are matched to outputs by ``call_id``.
    """
    outputs: dict[str, object] = {}
    for item in items:
        if item.get("type") != "function_call_output":
            continue
        call_id = str(item.get("call_id") or item.get("id") or "")
        if call_id:
            outputs[call_id] = item.get("output")

    approved: set[str] = set()
    for item in items:
        if item.get("type") != "function_call":
            continue
        if str(item.get("name") or "") != "update_backlog":
            continue
        args = item.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                continue
        if not isinstance(args, dict):
            continue
        if str(args.get("status") or "").strip().upper() != "APPROVED":
            continue
        slug = str(args.get("slug") or "").strip()
        if not slug:
            continue
        call_id = str(item.get("call_id") or item.get("id") or "")
        output = outputs.get(call_id)
        if call_id and call_id not in outputs:
            continue          # still parked on the gate; not yet approved
        if _failed_output(output):
            continue          # declined or errored: the policy recorded nothing
        approved.add(slug)
    return frozenset(approved)


def _failed_output(output: object) -> bool:
    """Whether a tool output represents a failure.

    The factory's tools report problems in-band as ``{"error": ...}`` rather
    than raising, and a declined gate comes back as an error too, so a
    successful-looking row is the only thing that counts as an approval.
    """
    if isinstance(output, dict):
        return bool(output.get("error"))
    if isinstance(output, str):
        text = output.lstrip()
        if not text:
            return False
        if text[0] in "{[":
            try:
                parsed = json.loads(text)
            except ValueError:
                return False
            return bool(parsed.get("error")) if isinstance(parsed, dict) else False
        head = text[:40]
        return head.startswith("Error:") or "denied" in head.lower()
    return False


def plan(rows: list[dict], gate1_approved=frozenset(),
         gate0_approved=frozenset()) -> list[Target]:
    """Resumable targets, in backlog file order.

    :param rows: ``dashboard.build`` rows -- they already carry ``has_draft``
        and ``has_social``, so this needs no disk access of its own and cannot
        disagree with the table the operator is looking at.
    :param gate1_approved: Slugs whose gate 1 the console already saw approved
        in the current session (``state.gate1_approved``). Those skip the
        re-approval and resume at the social step instead. An empty set is
        always safe: it only costs one extra gate-1 card.
    :param gate0_approved: The same fact for gate 0, from
        :func:`gate0_approved_from_items`. Those skip the outline re-review and
        resume at drafting. Also safe empty, at the cost of one gate-0 card.
    """
    targets = []
    for row in rows:
        status = str(row.get("status") or "")
        slug = str(row.get("slug") or "")
        if not slug or status in TERMINAL:
            continue
        targets.append(_target(
            slug, status,
            has_draft=bool(row.get("has_draft")),
            has_social=bool(row.get("has_social")),
            has_outline=bool(row.get("has_outline")),
            gate1_done=slug in gate1_approved,
            gate0_done=slug in gate0_approved,
        ))
    return targets


#: The gate label the console records for a declined outline review.
OUTLINE_GATE = "GATE 0"

#: The gate label the console records for a declined social-copy review.
SOCIAL_GATE = "GATE 2b"


def outline_revision_message(slug: str, reason: str, *, edited: bool = False) -> str:
    """Instruction to revise a rejected outline.

    The blog-side twin of :func:`social_revision_message`, and it exists for the
    identical reason: a declined elicitation's content is not reliably surfaced
    to the agent, so the human's reason travels as a message instead.

    :param slug: The entry whose outline was rejected.
    :param reason: The human's words, quoted verbatim so ``blog_writer`` gets
        the actual objection rather than a paraphrase.
    :param edited: The human edited the staged outline themselves. Then
        ``blog_writer`` must not be called at all: it rewrites what it is given,
        which would destroy their words.
    """
    quoted = (f"\n\nTheir reason, verbatim:\n\n> {reason.strip()}\n"
              if reason.strip() else "\n\nThey gave no reason.\n")
    if edited:
        return (
            f"The staged outline for `{slug}` was rejected at {OUTLINE_GATE}, and "
            f"the human has since edited it themselves.{quoted}\n"
            f"Do NOT send this to `blog_writer` and do NOT re-stage it: the file "
            f"on disk is the human's text and `blog_writer` would rewrite it. "
            f"Re-read it with `read_artifact(kind=\"outline\", slug=\"{slug}\")`, "
            f"summarise what changed, then call "
            f"`request_outline_approval(slug=\"{slug}\")` again in the same turn.\n\n"
            f"Do not draft anything until that gate is approved."
        )
    return (
        f"The staged outline for `{slug}` was rejected at {OUTLINE_GATE}.{quoted}\n"
        f"Send that reason verbatim to `blog_writer` as revision instructions, "
        f"ask it for a revised OUTLINE (not a draft), re-stage it with "
        f"`save_artifact(kind=\"outline\", slug=\"{slug}\")`, then call "
        f"`request_outline_approval(slug=\"{slug}\")` again in the same turn.\n\n"
        f"Do not draft anything until that gate is approved -- R11 denies it, and "
        f"the whole point of this gate is that a wrong angle costs one outline "
        f"rather than a draft and an editor loop."
    )


def gate0_approved_from_items(items: list[dict]) -> frozenset:
    """Slugs whose gate-0 review actually succeeded in this session.

    Read from the transcript for the same reason
    :func:`gate1_approved_from_items` is: ``publish_gate`` records approved
    outlines in session state and no REST route exposes it, so the console
    cannot ask. A ``request_outline_approval`` call paired with a successful
    output *is* the event that made the policy write the record.
    """
    outputs: dict[str, object] = {}
    for item in items:
        if item.get("type") != "function_call_output":
            continue
        call_id = str(item.get("call_id") or item.get("id") or "")
        if call_id:
            outputs[call_id] = item.get("output")

    approved: set[str] = set()
    for item in items:
        if item.get("type") != "function_call":
            continue
        if str(item.get("name") or "") != "request_outline_approval":
            continue
        args = item.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                continue
        if not isinstance(args, dict):
            continue
        slug = str(args.get("slug") or "").strip()
        if not slug:
            continue
        call_id = str(item.get("call_id") or item.get("id") or "")
        output = outputs.get(call_id)
        if call_id and call_id not in outputs:
            continue          # still parked on the gate; not yet approved
        if _failed_output(output):
            continue          # declined or errored: the policy recorded nothing
        approved.add(slug)
    return frozenset(approved)


def social_revision_message(slug: str, reason: str, *, edited: bool = False) -> str:
    """Instruction to revise rejected social copy.

    Gate 2b's decline has to carry the human's reason somewhere. The resolve
    endpoint takes an optional MCP ``content`` field, but a *declined*
    elicitation's content is not reliably surfaced to the agent, so the reason
    travels as a message instead. That is the same choice gate 1's resume makes,
    and for the same reason.

    :param slug: The article whose copy was rejected.
    :param reason: The human's words, quoted verbatim so ``social_writer`` gets
        the actual objection rather than a paraphrase.
    :param edited: The human edited the staged files themselves. Then
        ``social_writer`` must not be called at all: it rewrites what it is
        given, which would destroy their words. Mirrors
        :data:`NO_OVERWRITE` on the blog side.
    """
    quoted = (f"\n\nTheir reason, verbatim:\n\n> {reason.strip()}\n"
              if reason.strip() else "\n\nThey gave no reason.\n")
    if edited:
        return (
            f"The staged social copy for `{slug}` was rejected at {SOCIAL_GATE}, and "
            f"the human has since edited the staged files themselves.{quoted}\n"
            f"Do NOT send this to `social_writer` and do NOT re-stage it: the files "
            f"on disk are the human's text and `social_writer` would rewrite them. "
            f"Re-read both variants with `read_artifact(kind=\"social\", "
            f"slug=\"{slug}\", variant=...)`, summarise what changed, then call "
            f"`request_social_approval(slug=\"{slug}\")` again in the same turn.\n\n"
            f"Do not post anything until that approval comes back."
        )
    return (
        f"The staged social copy for `{slug}` was rejected at {SOCIAL_GATE}.{quoted}\n"
        f"Revise it: send that reason verbatim to `social_writer` as revision "
        f"instructions, together with the approved draft from "
        f"`read_artifact(kind=\"draft\", slug=\"{slug}\")`. Re-stage both variants "
        f"with `save_artifact(kind=\"social\", slug=\"{slug}\", variant=...)`, then "
        f"call `request_social_approval(slug=\"{slug}\")` again in the same turn so "
        f"the human sees the new version.\n\n"
        f"Do not post anything, and do not mark the entry PUBLISHED. The article "
        f"itself stays APPROVED; only its short-form copy is in revision."
    )


def run_all_label(targets: list[Target]) -> str:
    return f"Run all {len(targets)} resumable"


def choices(targets: list[Target]) -> dict[str, str]:
    """Dropdown label -> slug (or :data:`RUN_ALL`), in menu order.

    A dict rather than two parallel lists so the selected label cannot be
    mapped back to the wrong target.
    """
    options = {target.label: target.slug for target in targets}
    if len(targets) > 1:
        options[run_all_label(targets)] = RUN_ALL
    return options


def message(target: str, targets: list[Target], token: str,
            ceiling: int | None = None,
            human_edit: HumanEdit | None = None) -> str:
    """The instruction sent to the supervisor.

    :param target: A slug, or :data:`RUN_ALL`.
    :param targets: The full plan, for ``RUN_ALL`` and for looking up a slug.
    :param token: The cycle token, echoed so a duplicate that slips past the
        console's other two guards is visible in the transcript.
    :param ceiling: ``article_ceiling``, mentioned only for a multi-slug run
        where it can actually bite.
    :param human_edit: Applied only when its slug matches ``target``. A
        ``RUN_ALL`` run ignores it rather than silently applying one slug's
        no-overwrite clause to every entry in the batch.
    """
    if target == RUN_ALL:
        return _all_message(targets, token, ceiling)

    for item in targets:
        if item.slug == target:
            edit = human_edit if (human_edit and human_edit.slug == target) else None
            return _one_message(item, token, edit)
    # Should not happen -- the dropdown is built from the same plan -- but a
    # stale selection must not become a cycle against the wrong slug.
    raise ValueError(f"{target!r} is not in the current plan")


def _one_message(item: Target, token: str,
                 human_edit: HumanEdit | None = None) -> str:
    edited = ""
    if human_edit is not None:
        edited = f"\n\n{NO_OVERWRITE}"
        if human_edit.reason:
            edited += (
                f"\n\nThe human's stated reason for declining was, verbatim:\n\n"
                f"> {human_edit.reason}\n\n"
                f"Treat that as reviewer feedback: check the edited draft against "
                f"it, and say whether it now appears addressed."
            )
        if human_edit.changed is False:
            edited += (
                "\n\nNote: the file does not appear to have changed since it was "
                "declined. Re-read it anyway, and if it is genuinely unchanged say "
                "so plainly rather than looking for differences that are not there."
            )
    return (
        f"Run the factory cycle for the backlog entry `{item.slug}` "
        f"(status {item.status}).\n\n"
        f"Begin at step {item.step} of your workflow -- {item.where}. "
        f"Reason: {item.why}{edited}\n\n"
        f"Do not call `read_backlog` to choose a different entry, and do not "
        f"start a cycle for any other slug in this turn. Everything from step "
        f"{item.step} onward is unchanged, including every approval gate.\n\n"
        f"[cycle-token: {token}]"
    )


def _all_message(targets: list[Target], token: str, ceiling: int | None) -> str:
    if not targets:
        return (
            "There is nothing to run: every backlog entry is PUBLISHED. Say so "
            f"and stop.\n\n[cycle-token: {token}]"
        )
    lines = "\n".join(
        f"{n}. `{t.slug}` -- {t.status}, begin at step {t.step} ({t.where}). {t.why}"
        for n, t in enumerate(targets, 1)
    )
    limit = ""
    if ceiling is not None and len(targets) > ceiling:
        limit = (
            f"\n\nNote: the publish gate allows at most {ceiling} distinct articles "
            f"per session, so the last {len(targets) - ceiling} will be denied at "
            f"gate 3. Work through the list in order and report which ones were "
            f"not reached -- do not try to work around the limit."
        )
    return (
        f"Run a factory cycle for each of these {len(targets)} backlog entries, "
        f"in this order:\n\n{lines}\n\n"
        f"Finish each one completely before starting the next, and do not call "
        f"`read_backlog` to pick entries of your own. If a gate is declined for "
        f"the slug you are on, leave its status as your prompt instructs, say so, "
        f"and move to the next entry rather than retrying. Report a short summary "
        f"per slug at the end.{limit}\n\n"
        f"[cycle-token: {token}]"
    )
