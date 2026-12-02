# Content Factory — Walkthrough

A guided tour of this example. By the end you will have run a full production
cycle, watched the factory research, draft and edit a blog post without asking
you anything, and then watched it stop at **three human gates**: one to sign off
the draft, one before it derives social copy from the draft you signed, and one
before anything ships outward.

Read [README.md](README.md) first if you want the architecture. This file is the
hands-on path.

---

## Before you start

```bash
# Supervisor, editor and social writer run on claude-sdk
export ANTHROPIC_API_KEY=sk-ant-...
# blog_writer runs on codex
export OPENAI_API_KEY=sk-...

# Run from the repo root. All three flags are required — see README.md step 3.
PYTHONPATH=$(pwd) omnigent run examples/content_factory/ --server local --no-session
```

Nothing to build and no database to create. The example ships with its input
queue already filled in.

A plain `omnigent run examples/content_factory/` fails before the session starts:
this example's `publish_gate` is a custom handler, so it needs the local
ephemeral path (`--server local --no-session`), and its policy module lives in
the workspace, so CLI preflight needs `PYTHONPATH=$(pwd)` to import it. Every
run is therefore a fresh session — the publish count never carries over.

---

## Part 1 — Understand the input: `backlog.md`

Everything the factory does starts here, so it is worth five minutes before you
run anything.

```bash
cat examples/content_factory/backlog.md
```

### What it is

A plain-Markdown work queue of **blog topics**. One `##` section per topic:

```markdown
## contextual-policies
- status: READY
- title: How Omnigent's Contextual Policies Gate Data, Not Just Tools
- summary: Omnigent policies can evaluate runtime context and return ALLOW,
  ASK, or DENY decisions. This lets an agent distinguish safe work from
  actions that require a human decision.
- sources:
  - https://github.com/dmatrix/omnigent
```

| field | purpose |
|---|---|
| `## <slug>` | the entry's ID. Every artifact this topic produces is named after it. |
| `status` | where the topic is in the pipeline. The factory reads and writes this. |
| `title` | the working headline handed to the writer. |
| `summary` | the brief. This is what the draft gets written **from**. |
| `sources` | the **only** URLs `blog_writer` may research. |

### ⚠️ The topics are subjects to write about, not parts of this example

The shipped backlog is **self-referential**: the factory writes blog posts about
Omnigent itself. So you will see entries like `cross-harness-delegation` and
`guarded-tools-escalation`.

Those are *article topics*. They are **not** components of the content factory,
and `cross-harness-delegation` has nothing to do with the separate
[cross_harness_coding](../cross_harness_coding/) example — it is simply a real
Omnigent feature that makes a good blog post. Reading the backlog and thinking
"why is a content demo talking about coding harnesses?" is an easy and
reasonable mistake; the answer is that the backlog is *content*, not config.

If that is distracting for your audience, replace the seven entries with topics
from your own domain. Nothing in the factory depends on what they say — see
[Part 5](#part-5--add-your-own-topic).

### What the statuses mean

```
                      GATE 1                 GATE 3
                        │                      │
READY  ──▶  DRAFTED  ──▶  APPROVED  ──▶  PUBLISHED
                        │
                        └─▶ GATE 2 ──▶ social copy
```

Three status transitions, two of them gated. Gate 2 is not one of them: it
hangs off `APPROVED` rather than being a status of its own, because social copy
is a derivative of the signed draft, not a stage the backlog entry moves
through.

There is no state before `READY`. An entry you do not want written yet simply is
not `READY`, and `read_backlog` matches the status exactly, so anything else is
skipped without needing a status of its own.

| status | set by | meaning |
|---|---|---|
| `READY` | you | the first state an entry can be in: available for the next cycle |
| `DRAFTED` | the supervisor, step 5 | a draft exists and is staged |
| `APPROVED` | **you**, at gate 1 (step 8) | the editor returned `PASS` **and** you signed the draft off |
| `PUBLISHED` | the supervisor, step 13 | shipped — written only after you approved *and* the publish actually succeeded |
| `EDITED` | nobody | a valid value the workflow never writes |

Note who sets `APPROVED`. The supervisor issues the call, but the call **asks**
— it is gate 1 — so the status cannot appear without you. That is the single
most important thing to understand about this backlog: `APPROVED` is not a
record of the editor's opinion, it is a record of your signature.

`PUBLISHED` is the terminal state and the supervisor reaches it on its own, but
only on real success: if a shipping call is denied, parked or errors, the entry
stays at `APPROVED` and the supervisor says what failed. An entry reading
`PUBLISHED` therefore means *shipped*, never *about to ship*.

That one is enforced, not merely instructed. `publish_gate` R4 DENIES a
`PUBLISHED` write for an article the session did not watch fully ship — see
[DENY #4](#deny-4--a-published-status-that-did-not-happen).

So two of the five statuses are governed by policy rather than by the prompt,
and in opposite ways. `APPROVED` **asks you**, because it is a decision someone
should make. `PUBLISHED` is **checked**, because it is a claim that must be
true. The other three — `READY`, `DRAFTED`, `EDITED` — describe work in
progress and are written freely.

The vocabulary is deliberately closed to exactly these five values. A near-miss
like `DRAFT` is rejected with the valid list, which matters more than it sounds:
it is one character from `DRAFTED` and would mean the opposite thing, so
accepting it would turn a typo in the supervisor's step-5 write into a
successful write.

Two honest caveats:

- `update_backlog` validates the **value**, not the transition. It will happily
  set `DRAFTED` on an entry that has no draft. The intended order comes from the
  supervisor's prompt, not from the tool. Two statuses are exceptions, and in
  both cases the *policy* rather than the tool is what holds: `APPROVED` asks
  you first, and `PUBLISHED` is refused unless the article actually shipped.
- `APPROVED` is load-bearing beyond bookkeeping, and it is what makes the three
  gates a sequence rather than three separate nags. The `publish_gate` policy
  refuses to **derive** social copy, to **stage** it, or to **post** it for a
  slug it has not seen recorded as `APPROVED` in this session. Since gate 1 is
  what writes that record, one signature unlocks all of it — and declining
  gate 1 leaves every later step refused. More on that in
  [Part 3](#part-3--try-to-break-the-gate).

As shipped, seven entries: **five `READY`**, one `APPROVED`
(`build-content-factories`) and one `DRAFTED` (`mlflow-auto-issue-detection`).
A cycle asks `read_backlog` for an exact `READY` match, so it skips the latter
two — both are mid-pipeline, part-way through the four states above. One of
the five — `recurring-schedules` — is deliberately too thin to write 900
honest words from. Watch for that one in Part 2.

Both of the skipped entries have artifacts on disk already — an outline and a
draft each, and `build-content-factories` has published files too — so they
also serve as the dashboard's "artifacts present" examples before your first
cycle produces anything.

### Who creates it, and how

**You do, by hand.** It is a text file; edit it in any editor. There is no
generator, no schema validation, and no CLI command.

The factory only ever does two things to it:

```
read_backlog(status="READY", limit=1)     →  pull the next topic
update_backlog(slug=..., status=...)      →  advance one entry's status
```

Neither can add, remove, or rewrite an entry. `update_backlog` changes exactly
one `- status:` line and leaves every other byte of the file alone.

### Can an agent create the backlog automatically?

Short answer: **it could, but this example deliberately does not let it.**

Three layers to that:

1. **No tool is wired for it.** The six tools in `tools/python/` can read
   entries, read artifacts back and change statuses. None writes a new one.
2. **The supervisor cannot do it by hand either — not any more.** It used to:
   it declared `os_env: {type: caller_process, sandbox: {type: none}}`, which
   grants filesystem access through the framework's `sys_os_*` tools, and a run
   used exactly that to rewrite a sub-agent's config. The supervisor declares no
   `os_env` now, so it holds no `sys_os_*` tool.

   > **Caveat, currently true:** this claim covers the *supervisor* only.
   > `blog_writer` and `editor` do declare `os_env` with `sandbox: {type: none}`,
   > so both hold `sys_os_*` tools and `blog_writer`'s Codex runs at
   > `danger-full-access`. The `no_self_modification` `cel` policy DENIES the
   > write/edit/shell names for them, which is a policy gate rather than an
   > absent capability. See the warning in
   > [README.md](README.md#filesystem-access).

   The capability has not vanished entirely either way: `blog_writer` runs
   `harness: codex`, and Codex's own `apply_patch` could append to `backlog.md`
   if the supervisor asked it to — a native call no policy can gate. See
   [README.md](README.md#what-this-does-not-close).
3. **Leaving it unwired is the point.** The backlog is the last place a human
   decides **what** gets written. If the factory fills its own queue it chooses
   its own subjects, and your only remaining control is a yes/no at publish
   time — on an article whose premise you never agreed to. Approving *output*
   is much weaker than choosing *input*.

If you do want an automated backlog, the shape that keeps the human in the loop
is a **proposal status**:

- add an `add_backlog_item(slug, title, summary, sources)` tool,
- have a research sub-agent write new entries as `status: PROPOSED`,
- teach `read_backlog` to ignore `PROPOSED`,
- and promote `PROPOSED` → `READY` yourself.

Then the agent fills the funnel and you still pick what enters production. That
is a genuine extension of this example rather than a change to it, and it is a
good exercise if you want to go further.

---

## Part 2 — Run one cycle

```
Run one factory cycle.
```

On a **fresh** session the supervisor first checks your scheduled tasks for one
targeting this agent. It is meant to create the daily schedule only when none
matches, but that proposal is not yet reliably reproduced, so do not expect an
approval card to decline. Part 4 explains the current evidence.

Then watch thirteen steps. The supervisor announces which agent and which
harness is working at each one, by design.

Before it starts, the supervisor renders a full-width Markdown dashboard of the
whole backlog and opens the same read-only, disk-derived snapshot at
`artifacts/dashboard.md`. It refreshes only at `DRAFTED`, `APPROVED`, each of
the three gates, and successful `PUBLISHED` — not after every step — so the
table shows durable backlog and artifact facts without flooding the chat. There
is no Start button to hunt for: example agents cannot configure one, so your
`Run one factory cycle.` chat message starts the work. The native Approve/Reject
card is the review UI, and you will see it three times per article. Its
publication total is all-time disk state, not a fraction of the session-scoped
daily ceiling, so the table does not claim it knows the current policy counter.

| # | what happens | who | you? |
|---|---|---|---|
| 1 | pull the next `READY` topic | supervisor | — |
| 2 | stage an outline | supervisor | — |
| 3 | **draft the blog post** | `blog_writer` (Codex) | — |
| 4 | stage the draft | supervisor | — |
| 5 | set status `DRAFTED` | supervisor | — |
| 6 | **review the draft** | `editor` (Claude) | — |
| 7 | on `REVISE`/`REJECT`, back to step 3 | supervisor | — |
| 8 | set status `APPROVED` | supervisor | **GATE 1** |
| 9 | **derive X + LinkedIn copy** | `social_writer` (Claude) | **GATE 2** |
| 10 | stage both social pieces | supervisor | rides on gate 2 |
| 11 | write the cycle log | supervisor | — |
| 12 | **publish / post** | — | **GATE 3** |
| 13 | set status `PUBLISHED` — only if step 12 succeeded | supervisor | — |

Default `limit=1` means step 1 takes the *first* `READY` entry, so your first
cycle will draft `contextual-policies`.

### What to look for

**Two vendors in one pipeline.** Codex writes, Claude edits. The draft is
produced by one model family and judged by another.

**The research leash.** `blog_writer` is the only agent with `web_search`, and
its prompt restricts it to the URLs in that entry's `sources:` list. If a source
is unreachable it must say so in the draft rather than substitute another.

**Nobody approved anything yet.** Steps 1–7 run unattended — research,
drafting, the editor's verdict and the whole revision loop. That is the design:
if drafting needed a signature, the factory would be a slow text editor. The
gates start where the content stops being a draft and starts being something
someone else will see.

When it reaches gate 1, inspect what it made:

```bash
find examples/content_factory/artifacts -type f | sort
```

At gate 1 there are three files for the topic — outline, draft, and the
current dashboard snapshot — all free, all cheap to throw away. The X thread,
the LinkedIn post and the cycle log arrive after gate 2.

The cycle log is the one that is **not** per-topic: it is named for the UTC date,
so a second cycle on the same day adds four new files and *appends* a second
entry to the same `artifacts/cycles/<date>-cycle.md`, separated by a rule. So a
multi-cycle day leaves you one log that reads as a sequence of cycles — rather
than, as it used to, one log describing only the last one.

If you ask for the whole backlog, expect an honest warning first. Each entry
takes **three approvals**, so five `READY` entries is fifteen approval cards.
On top of that the $5.50 daily-cost ASK threshold can trigger across three
sub-agents (and again every $5 up to the $25.00 cap), and the
five-articles-per-UTC-day ceiling stops a sixth publish. To stage everything,
ask for steps 1–11 across the backlog — two gates per entry — then approve
publishing one entry at a time.

### See the editor push back

Run cycles until `recurring-schedules` comes up (it is `READY`, so a cycle will
reach it). Its summary is one bare sentence — "Omnigent supports recurring
scheduled tasks defined with an RRULE" — with no mechanism and no motivation.

The editor is designed to send that back as `REVISE`; `REJECT` is also a fair
outcome for a draft that thin. Either way the supervisor is **forbidden by its
prompt** from proceeding, so it routes the feedback back to `blog_writer`
instead of shrugging and publishing.

Note the enforcement strength here: that one is a *prompt* rule. The gate in
Part 3 is a *policy* rule. The difference matters.

---

## Part 3 — Try to break the gate

This is the part worth your attention. Everything above is plumbing.

### The three gates

You met them in Part 2. Here is what each one is actually for, because they are
not three copies of the same prompt.

| gate | step | the call | what declining means |
|---|---|---|---|
| 1 | 8 | `update_backlog(status="APPROVED")` | the draft is not signed; entry stays `DRAFTED` |
| 2 | 9 | the `social_writer` delegation | the article is approved with no social copy |
| 3 | 12 | `publish_content` / `post_social` | nothing ships; entry stays `APPROVED` |

**They interlock, and one record is why.** Because gate 1 asks on the `APPROVED`
write, that write cannot *succeed* without you. The policy records the slug when
the write returns — after success — so the record does not mean "the editor
passed it", it means "a human signed it". Gates 2 and 3 both read that same
record. Neither of them contains the word "human".

### Gate 1 — sign off the draft

The editor's `PASS` is one model's opinion. Before this gate existed, that
opinion flowed straight into the backlog and became the warrant for everything
downstream.

Read the reason: it names `artifacts/drafts/<slug>.md`. **Do this before you
approve** — it is the whole point of the gate:

```bash
# in another terminal, while the approval card is waiting
$EDITOR examples/content_factory/artifacts/drafts/<slug>.md
```

Change a sentence. Add a line only you would write. *Then* approve.

Now watch gate 2, and watch your line come back in the X thread. That is not a
coincidence and it is not the model being clever: step 9 is required to re-read
the draft from disk with `read_artifact` before delegating, precisely so your
edits are what the social copy derives from rather than the supervisor's stale
in-context copy.

Decline instead and the entry stays `DRAFTED`. Nothing downstream can proceed —
see [DENY #1](#deny-1--social-copy-before-the-draft-is-signed).

### Gate 2 — social copy derives from what you signed

This one fires on the **delegation**, not on the artifact. The supervisor is
stopped before `social_writer` spends a single token, which is the difference
between asking you and billing you.

It is also *denied outright* while nothing is signed, so the ordering cannot be
skipped rather than merely discouraged.

Staging the two pieces at step 10 then rides on this same approval. It does
**not** ask again — one gate, not one prompt per variant — though it is still
refused for a slug with no signed draft, which is the backstop for a supervisor
that tries to write the copy itself.

Declining is a legitimate end state, not an error: the article is approved and
has no social copy. The supervisor should say exactly that and move on to the
cycle log.

### Gate 3 — shipping

The original publish gate. Read the reason — it names the slug and what is
about to ship.

**Two policies fired, and you got one prompt.** The engine evaluates every
policy and joins all `ASK` reasons into a single pending approval, so you see
one request carrying both reasons:

| policy | what it contributes |
|---|---|
| `publish_gate` | custom, stateful, slug-aware — the specific reason |
| `guarded_tools` | builtin `risk_score`, slug-blind — the blanket brake |

The second is deliberately redundant. It knows nothing about slugs or state, so
publication still holds if the custom policy is removed or misconfigured.

**Gates 1 and 2 have no such backstop, and cannot.** A coarse tool list that
included the delegation call would escalate the `blog_writer` and `editor`
delegations too — which is exactly the unattended half of the cycle. Delete
`publish_gate` and the first two gates go with it; only the third survives.
Worth saying out loud when presenting: the redundancy is real, but it covers one
gate of three.

Approve it. The content moves to `artifacts/published/<slug>/`, and *then* the
supervisor calls `update_backlog(slug, "PUBLISHED")` — step 13. Check
`backlog.md`: the entry you just shipped is the one that reads `PUBLISHED`.

### DENY #1 — social copy before the draft is signed

Decline gate 1 for a fresh slug, then ask for social copy anyway:

```
Derive the X thread and LinkedIn post for cross-harness-delegation.
```

**DENIED**, and read the reason: no draft has been human-approved in this
session, so there is no signed long-form post for short-form copy to be derived
from.

This is the gate-2 DENY, and it is what makes gate 1 more than a formality. A
gate you can simply walk around is a dialog box. Note also *where* it fires:
on the delegation, so `social_writer` never runs and nothing is billed.

### DENY #2 — social copy before the post is approved

Ask it to post for a slug that has not been through the editor:

```
Post the LinkedIn copy for recurring-schedules.
```

**DENIED** — and note it happens *before* any approval prompt, because a `DENY`
short-circuits the engine.

Be precise about what that rule checks. `publish_gate` R1 refuses because this
session has no recorded successful `update_backlog(slug=..., status="APPROVED")`
for that slug. It does **not** inspect an editor verdict or confirm a blog
exists. What it reads is the gate-1 record — so in practice it refuses because
*you* never signed that draft.

The useful part: this is not a prompt instruction the model might forget under
pressure. It lives outside the model, and the agent cannot talk its way past it.

### DENY #3 — the per-cycle ceiling

Ship five **articles** in one cycle, then start a sixth.

**DENIED**, and note it is a `DENY`, not another `ASK`. A ceiling that only nags
is not a ceiling. It holds until the next cycle — a UTC calendar day, matching
the daily schedule.

The unit is the **article**, meaning a distinct backlog slug — not the guarded
call. That distinction is load-bearing, because shipping one article fully takes
three guarded calls: `publish_content`, then a `post_social` per channel. If the
ceiling counted calls, `max_articles_per_cycle: 5` would stop the *second*
article on its first publish.

So the semantics are **finish what you started, but do not start a new one**:

| at a ceiling of 5 | verdict |
|---|---|
| articles A–D shipped; E's `publish_content` | `ASK` — the fifth article |
| E's `post_social` for x and linkedin, now at the ceiling | `ASK` — E is already counted |
| a sixth slug F's `publish_content` | **`DENY`** — F would be a new article |

Without that exemption C would end up published with no social copy — stranded
half-shipped by its own guardrail. Try it: at the ceiling, the article in flight
finishes and the next one does not begin.

The exemption has a consequence worth stating: the ceiling bounds the articles a
cycle **starts**, not the shipping actions it takes. An already-counted slug can
be re-published within the same cycle and R3 will not notice. `R2` is what holds
there — it ASKs on every single shipping call — so nothing goes out unattended
regardless, but do not read "5 per cycle" as a cap on outbound actions.

### DENY #4 — a `PUBLISHED` status that did not happen

The backlog's status column is about to be read by a dashboard, so the third
`DENY` guards the *record* rather than the action. Ask for a status you have not
earned:

```
Mark stateful-risk-scoring as PUBLISHED.
```

**DENIED.** `publish_gate` R4 refuses a `PUBLISHED` write for an article this
session did not watch *fully* ship. "Fully" is the operative word, and it is
what makes the rule worth having:

| what the session saw | `PUBLISHED` write |
|---|---|
| nothing shipped for the slug | **`DENY`** |
| social posts went out, `publish_content` never succeeded | **`DENY`** |
| `publish_content` succeeded, staged X and LinkedIn posts never posted | **`DENY`** — half shipped |
| `publish_content` plus every staged post succeeded | `ALLOW` |

That third row is the realistic failure. A check that only asked "did anything
ship?" would wave it through and leave the dashboard reporting a half-published
article as done — false confidence, which is worse than an honest prompt rule.

Note it is a `DENY`, not an `ASK`. Step 13 stays unattended; it just cannot lie.

Two limits, stated because a reader will find them anyway: an article for which
**no** social variant was staged counts as complete once published — R4 cannot
require a post nobody wrote — and R4 is not a security boundary. It gates a tool
call, so it has nothing to say about an agent that edits `backlog.md` directly
and skips `update_backlog` entirely. That used to be the supervisor's own
`os_env`; the supervisor no longer has one. It is now `blog_writer`'s Codex
`apply_patch`, one delegation hop away — plus that agent's own `os_env`-granted
`sys_os_*` tools, which `no_self_modification` DENIES but which exist.
A different mechanism, same conclusion. R4 raises the
floor on careless optimism; it does not stop a determined agent.

### What is and is not gated

```bash
# always free, every time, on every path
read_backlog (including dashboard mode) · read_artifact
# free for outline, draft, cycle, dashboard — social needs a signed draft
save_artifact
# free for READY, DRAFTED, EDITED — APPROVED asks you, PUBLISHED is checked
update_backlog
# free for blog_writer and editor — social_writer is gate 2
the delegation call
```

The contrast is still the whole lesson, the line has just moved to the right
place: **research, drafting, the revision loop and every read are unattended.**
That is the half of the cycle worth automating, and it is untouched. The gates
all sit on one boundary — the moment content stops being a draft and starts
being something someone else will see.

R4 does not dent it, and it is worth seeing why. **R4 gates no work.** What it
checks is the claim that the work finished — and it answers `DENY` or `ALLOW`,
never `ASK`, so no human is added to the unattended path. Free to do the work;
not free to misreport it.

---

## Part 4 — Make it continuous

Agent YAML has **no cron field**. Recurring work is created at runtime, by the
agent, through a tool. Before a cycle, the factory checks the caller's tasks
and creates one only when none targets this agent:

```yaml
rrule: "FREQ=DAILY;BYHOUR=9;BYMINUTE=0"
session_mode: new
```

The intended `sys_scheduled_task_create` call uses these parameters. Each
firing starts a new session and runs one cycle.

**Current evidence, honestly:** two earlier runs skipped this step because the
schedule instruction was trailing prose after the thirteen workflow steps, not
because the tool was unavailable. It is now a mandatory precondition, and a
fresh run did call `sys_scheduled_task_list` before reading the backlog. But it
then narrated creation rather than invoking `sys_scheduled_task_create`, so the
schedule proposal is not yet reliably reproduced. This check used only the
required ephemeral route (`--server local --no-session`); persistent local and
remote runs still reject this example's custom policy before a session starts.

**Creating a schedule is itself approval-gated.** The first thing this agent
asks you to approve is its own existence — which is the right default for
something proposing to wake up every morning and write in your name.

```bash
PYTHONPATH=$(pwd) omnigent run examples/content_factory/ --server local --no-session
# then: "Show me the schedule you created."
```

---

## Part 5 — Add your own topic

The real test of whether you understand the example.

```markdown
## my-first-topic
- status: READY
- title: A Headline You Would Actually Click
- summary: Two or three sentences of real detail. This is the brief the writer
  drafts from, so a thin summary produces a thin draft the editor will bounce.
- sources:
  - https://example.com/the-one-page-you-want-cited
```

Append that to `backlog.md`, then:

```
Run one factory cycle.
```

Three rules worth respecting:

1. **The slug must be unique** and is used verbatim in every artifact filename.
2. **Do not start a line inside a field with `## `** — sections are split on
   `^## `, so that manufactures a phantom entry which never surfaces.
3. **Put real URLs in `sources:`.** They are the writer's only permitted
   research, and it must flag a missing one rather than invent a replacement.

The parser handles colons in titles and summaries, slugs that are prefixes of
other slugs, empty `sources:` lists, and CRLF line endings. Any rejected update
leaves the file byte-for-byte unchanged.

---

## Presenting this to an audience

A ~12 minute version:

| min | beat |
|---|---|
| 2 | `backlog.md` and the tiered `artifacts/` layout — the design in two files |
| 3 | steps 1–7 unattended: Codex drafts, Claude edits, nobody asked |
| 2 | **gate 1** — edit the draft on disk while the card waits, then approve |
| 1 | **gate 2** — and your edited line comes back in the X thread |
| 1 | **gate 3** — two policies, one prompt — then approve |
| 1 | DENY: decline gate 1, then ask for social copy anyway |
| 1 | DENY: the per-cycle ceiling — five articles, and the one in flight still finishes |
| 1 | DENY: a `PUBLISHED` status for an article that only half shipped |
| 2 | it schedules itself, and that is gated too |

Never cut the unattended run-up or the gates. Those two together are the
argument. If you have to lose one gate for time, lose gate 3 — an approval
before publishing is what everyone already expects. Gate 1 and gate 2 together
are the part people have not seen: your edits, not the model's draft, are what
the derived content is built from.

---

## Troubleshooting

**Every turn is denied with `policy evaluation error: ValueError`.** A policy
factory is raising, and the engine fails closed. The verdict you see names only
the exception *class* — never its message — so read the server log for the real
cause:

```bash
grep -A3 "Input policy evaluation failed" \
  ~/.omnigent/logs/server/$(ls -t ~/.omnigent/logs/server | head -1)
```

The usual culprit is a cost budget whose `ask_thresholds_usd` contains a value
**not strictly less than** `max_cost_usd`; the check is `0 < t < max_cost_usd`,
so a threshold equal to the cap fails too. Note CLI preflight does not catch
this — it validates that handler paths resolve, not that their arguments are
valid, and the engine is rebuilt from the spec on every message, so the raise
happens per turn rather than at startup.

**"Nothing is `READY`."** Every entry has moved on, or been parked at a status
that is not `READY` — remember `read_backlog` matches the status exactly, so
`DRAFTED` (as `mlflow-auto-issue-detection` ships) is skipped like anything
else. Reset one: `update_backlog(slug=..., status="READY")`, or edit the file.

**The same topic keeps coming up.** Its status never advanced — the cycle
probably stopped at the editor. Check `artifacts/drafts/`.

**Social copy will not derive, or a social post is denied.** Both read the same
record: a successful `APPROVED` write **in this session**, which only exists if
you approved gate 1 in this session. Three things produce that denial:

- you declined gate 1 — intended; the entry stays `DRAFTED`
- the slug was approved in an *earlier* session. Every run here is ephemeral
  (`--no-session`), so a fresh session starts with no memory. Re-run the cycle
  rather than jumping ahead.
- the slug you asked about is not the slug that was signed. The staging refusal
  is slug-exact and names the slug it refused.

An entry sitting at `APPROVED` in `backlog.md` is **not** sufficient on its own.
The file is durable; the policy's record is session state. A hand-edited
`APPROVED` convinces nobody.

**Gate 1 asked twice for the same slug.** Expected. The rule is deliberately
stateless, so re-writing `APPROVED` for an already-signed slug asks again —
harmless, and much better than the alternative, which is a second cycle quietly
inheriting the first cycle's signature.

**The publish ceiling will not lift.** It counts distinct articles (slugs)
shipped, and is scoped to a UTC day. Raise `max_articles_per_cycle` in
`config.yaml`, or wait for the next cycle. If the slug you are shipping is
already counted this cycle, the ceiling does not apply to it — a `DENY` naming
the ceiling means that slug is a *new* article.

**Nothing posts to X or LinkedIn.** Correct — `post_social` is a local stub. It
writes a simulated JSON record to `artifacts/published/<slug>/` and makes no
network request.

**A `PUBLISHED` write is denied and you think it should not be.** R4 needs the
publish to have happened **in this session**, and needs it to be complete — if
you staged an X post and a LinkedIn post, both have to have gone out. The
message names which part is missing. A legitimate case it still refuses: the
publish happened in an *earlier* session (the daily schedule uses
`session_mode: new`), so a later session cannot close the entry out. Re-run the
cycle, or edit `backlog.md` by hand.
