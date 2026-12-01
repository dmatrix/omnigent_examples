# Content Factory with Omnigent ![Omnigent](../../images/omnigent_icon.svg)

**An agentic software factory that runs itself. Every cycle it pulls the next feature from a backlog, drafts a blog post, edits it, derives short-form social copy, and stages every artifact — then stops dead at a human approval gate, because nothing ships outward without a signature.**

![Content Factory Architecture](images/content_factory_architecture.svg)

---

## Overview

A **software factory** is a pipeline or workflow that produces some artifacts continuously and unattended. The hard part isn't the producing — it's knowing which outputs the factory may ship on its own authority and which ones need a human. Get that line wrong in the cautious direction and the factory stalls on every trivial draft. Get it wrong in the other direction and it posts to your company's X account.

This example draws that line explicitly, and puts it in one place: a **stateful contextual policy**.

On its first fresh run the supervisor **proposes** a daily [recurring schedule](https://www.databricks.com/blog/contextual-policies-omnigent-using-session-state-better-govern-ai-agents) — creating it needs your approval, so the factory does not start running on a timer until you say yes. Each cycle is a four-stage assembly line across **two harnesses**:

| Stage | Agent | Harness | Produces |
|---|---|---|---|
| Draft | `blog_writer` | Codex | a full blog post from one backlog feature |
| Edit | `editor` | Claude | a verdict: PASS, REVISE or REJECT |
| Derive | `social_writer` | Claude | an X thread and a LinkedIn post |
| Coordinate | `content_factory` | Claude | backlog state, staging, the schedule |

The supervisor writes nothing. It owns the backlog state machine and delegates every word of content, so the cross-harness division of labour is visible in the transcript.

### Two tiers of artifact: free and gated

Everything the factory makes lands in `artifacts/`, and the tier decides whether a human is involved:

```
artifacts/cycles/<date>-cycle.md        ← free     cycle log (one file per UTC day, appended per cycle)
artifacts/outlines/<slug>.md            ← free     the angle
artifacts/drafts/<slug>.md              ← free     the blog post
artifacts/social/<slug>-x.md            ← free     X thread
artifacts/social/<slug>-linkedin.md     ← free     LinkedIn post
artifacts/published/<slug>/…            ← GATED    publish_content
artifacts/dashboard.md                  ← free     current disk-derived dashboard snapshot
(outbound post to X / LinkedIn)         ← GATED    post_social
```

Drafting is cheap and reversible, so it is unattended. Publishing is neither, so it asks. **Within a cycle, steps 1–11 [see cycle steps](#the-cycle-step-by-step) need no human at all — step 12 is the one that does, and step 13 only records what step 12 actually shipped.** (Setting up the schedule in the first place is also approval-gated; see [Continuous Operation](#continuous-operation).)

### Dashboard: native to chat, durable on disk

The supervisor renders a Markdown table at the meaningful state transitions —
cycle start, `DRAFTED`, `APPROVED`, the approval gate, and a real `PUBLISHED` —
and writes the same snapshot to `artifacts/dashboard.md`. It opens that file
once per session so the UI can keep a pane beside the transcript.

The table is **read-only and derived from disk.** It shows each backlog status
and only the files that actually exist. "Articles published to date" comes from
durable published files and is shown separately from the cycle ceiling, which
is session state — the two are never combined into a fraction. The table never
claims to know a sub-agent step, because step progress is not durable.

There is deliberately **no Start button.** Example agents have no configurable
button surface, so starting a cycle is a chat message. The framework's native
Approve/Reject card is the real review button at the publish gate.

### Six Pythohn tools 

- `read_backlog` — pulls the next `READY` feature from `backlog.md`; its
`include_artifacts=True` mode returns the entire file-order, disk-derived  
dashboard. Free 
- `update_backlog` — sets one entry to any valid backlog status (`READY`, `DRAFTED`, `EDITED`, `APPROVED`, `PUBLISHED`). It validates the value, not the transition — the intended progression comes from the supervisor prompt. The supervisor writes `DRAFTED` at step 5, `APPROVED` at step 8 and the terminal `PUBLISHED` at step 13, once publishing has actually succeeded. (`EDITED` is valid but unused.) **Free for every status except** `PUBLISHED`**,** which `publish_gate` R4 checks against what actually shipped — see [R4](#custom-policy-publish_gate).
- `save_artifact` — stages an outline, draft, social post or cycle log. Free.
- `read_artifact` — reads a staged artifact back from disk by `slug` and
`kind` (`outline`, `draft`, `social`, `cycle`, `dashboard`), so the supervisor
can quote a draft to a sub-agent without holding it in context. On a miss it
returns the list of files that *are* present. Free.
- `publish_content` — promotes a staged draft into `artifacts/published/`. **Guarded.**
- `post_social` — the outbound egress action, a stub that does not actually post. **Guarded.**

The `editor` sub-agent carries one tool of its own, `read_local_file`, under
`agents/editor/tools/python/`.

### Whole-backlog runs are not unattended

A request to run all four ready entries has two intentional stopping points:
the supervisor's `user_daily_cost_budget` asks at **$5.50** and again every  
$5 after that (hard cap $25.00), and four entries across three sub-agents can  
cross the first checkpoint; the publish ceiling permits only **five distinct articles per UTC day**, so a sixth cannot
ship that day. For a whole backlog, the honest option is to run steps 1–11 for every
entry (stage everything), then publish one entry at a time. Do not expect an
unattended end-to-end run.

Runs on the `claude-sdk` **harness** with `claude-sonnet-4-6` for the supervisor, editor and social writer, and the `codex` **harness** with `gpt-5-4` for the blog writer. The gate is harness-independent — the same DENY fires whichever brains you swap in.

---

## Get Started

Nothing to build. The backlog ships seeded with six real Omnigent features, so the factory writes about the framework it runs on:

```bash
cat examples/content_factory/backlog.md
```

Four entries are `READY` — one of them deliberately thin, so a cycle will pick it up and it is designed to elicit a `REVISE` (the editor may also return `REJECT`). The other two sit mid-pipeline: `contextual-policies` is `APPROVED` and `mlflow-auto-issue-detection` is `DRAFTED`. `read_backlog` pulls `READY` only, so a cycle skips both.

You can update or extend this backlog with your additional content features you want published.

---

## Run Locally

> **This example uses a custom policy, so it needs a local server.** If you have
> run `omnigent login`, a plain `omnigent run` targets your configured remote
> server, which rejects unregistered policy handlers before the session starts.
> Use `--server local --no-session` and set `PYTHONPATH` so the policy module is
> importable. `--no-session` is required: persistent local mode goes through the
> host daemon, which enforces the same handler allowlist as a remote server.
> Ephemeral state is per-run and does not persist across invocations:
>
> ```bash
> PYTHONPATH=$(pwd) omnigent run examples/content_factory/ --server local --no-session
> ```
>
> See "Custom policies do not run against a remote server" in the repo-root `CLAUDE.md` for what a remote deployment would require.

### 1. Configure credentials (one-time)

```bash
omnigent setup
```

### 2. Export your API keys

```bash
# Supervisor, editor and social writer run on claude-sdk — needs ANTHROPIC_API_KEY
export ANTHROPIC_API_KEY=sk-ant-...
# blog_writer runs on codex — needs OPENAI_API_KEY
export OPENAI_API_KEY=sk-...
```

### 3. Run the agent

Run this from the **repo root**, so `PYTHONPATH=$(pwd)` points at the directory
containing `examples/`:

```bash
PYTHONPATH=$(pwd) omnigent run examples/content_factory/ --server local --no-session
```

All three flags are load-bearing, and a plain `omnigent run examples/content_factory/`
will fail before the session starts:

| flag | why |
|---|---|
| `PYTHONPATH=$(pwd)` | CLI preflight imports `examples.content_factory.policies.publish_gate` to validate it, and does not add the workspace directory to `sys.path` |
| `--server local` | overrides a remote default left behind by `omnigent login` |
| `--no-session` | the only path that accepts an unregistered policy handler |

Omitting `PYTHONPATH` gives you `ModuleNotFoundError: No module named 'examples'`; omitting `--no-session` gives you `handler ... is not a registered policy handler`. Because the session is always ephemeral here, every run starts with a fresh publish count and no memory of earlier cycles.

Then ask it to run a cycle:

```
Run one factory cycle.
```

---

## Run on Databricks

**This example cannot run against a remote Omnigent server.** An uploaded
bundle is rejected twice: `publish_gate` is not a registered policy handler,
and a bundle may not ship server-side Python tool files at all. Both checks are
deliberate — they stop an upload injecting arbitrary Python.

The models still route through Databricks. The default config pins AI Gateway
endpoints (`databricks-claude-sonnet-4-6` for the supervisor, editor and social
writer; `databricks-gpt-5-4` for the blog writer), so a Databricks credential
is enough even on the local path.

Hosting this properly needs an operator to install the policy module on the
server and runner and pre-register the agent. See "Custom policies do not run
against a remote server" in the repo-root [CLAUDE.md](../../CLAUDE.md).

---

## Continuous Operation

There is **no cron field in agent YAML**. Recurring work is created at runtime
by the agent, through a tool. Before starting a cycle the factory lists the
caller's schedules and creates one only if none targets this agent:

```yaml
rrule: "FREQ=DAILY;BYHOUR=9;BYMINUTE=0"
session_mode: new
```

Each firing starts a fresh session that runs one cycle.

**Creating a schedule is itself approval-gated.** The first thing you approve
is the factory's own existence — the right default for an agent that proposes
to wake up every morning and write on your behalf.

> **Observed behaviour, honestly:** a fresh run did call
> `sys_scheduled_task_list` before reading the backlog, but then described
> creating the schedule instead of calling `sys_scheduled_task_create`. So the
> schedule proposal is not yet reliably reproduced.

If a daily RRULE is the wrong shape, `sys_timer_set` gives a short runner-local
loop (needs top-level `timers: true`) and `sys_reminder_set` gives a durable
one-shot.

---

## The Cycle, Step by Step

| #   | Action                                          | Who                      | Gated?             |
| --- | ----------------------------------------------- | ------------------------ | ------------------ |
| 1   | `read_backlog` → next `READY` feature           | supervisor               | no                 |
| 2   | stage the outline                               | supervisor               | no                 |
| 3   | draft the post                                  | `blog_writer` (Codex)    | no                 |
| 4   | stage the draft                                 | supervisor               | no                 |
| 5   | `update_backlog` → `DRAFTED`                    | supervisor               | no                 |
| 6   | review the draft                                | `editor` (Claude)        | no                 |
| 7   | on `REVISE`/`REJECT`, loop back to step 3       | supervisor               | no                 |
| 8   | `update_backlog` → `APPROVED`                   | supervisor               | no                 |
| 9   | derive short-form copy                          | `social_writer` (Claude) | no                 |
| 10  | stage the X thread and LinkedIn post            | supervisor               | no                 |
| 11  | write the cycle log                             | supervisor               | no                 |
| 12  | `publish_content` **/** `post_social`           | human                    | **YES**            |
| 13  | `update_backlog` → `PUBLISHED`, on success only | supervisor               | checked, not asked |

Step 13 closes the state machine. It runs only after the human approves and
every shipping call for that slug succeeds. If a publish is denied or errors,
the entry stays `APPROVED` and the supervisor reports what failed — so
`PUBLISHED` always means *shipped*, never *intended to ship*. That is enforced
by `publish_gate` R4, not left to the prompt.

Step 7 is where the editor earns its keep: the supervisor may not proceed past
a `REVISE`, and may not substitute its own opinion for the editor's.

---

## Policy Engine

Two complementary layers guard the same two shipping tools.

### Policies

| Policy                   | Type                 | What it does                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| ------------------------ | -------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `publish_gate`           | custom, stateful     | Slug-aware. DENIES a social post whose blog is not yet `APPROVED`; DENIES shipping a *new* article once the cycle ceiling is hit, while letting an article already started finish; DENIES a `PUBLISHED` backlog write for an article that did not fully ship; otherwise ASKS with a reason naming the slug and artifact.                                                                                                                                                                                                                                                                                                                                                                        |
| `guarded_tools`          | builtin `risk_score` | Coarse unconditional brake. Knows nothing about slugs — escalates `publish_content` and `post_social` on **every** call, so the gate holds even if the custom policy is removed.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `no_self_modification`   | builtin `cel`        | Backstop. DENIES the Omnigent file and shell tools plus the native `Write` / `Edit` / `Bash` / `apply_patch` aliases. Live for `blog_writer` and `editor`; nothing to gate for the supervisor. It does **not** stop `blog_writer`'s native Codex `apply_patch` — native calls cannot be gated by any policy. See [Filesystem access](#filesystem-access) and [What this does not close](#what-this-does-not-close). |
| `user_daily_cost_budget` | builtin              | $25.00/day per user, ASKing at $5.50, $10.50, $15.50 and $20.50.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |

Each sub-agent additionally carries `cost_budget` ($25.00 hard cap) and `max_tool_calls_per_session` (250) to bound runaway tool use. Each uses a four-step ASK staircase rather than a single checkpoint, so a long run keeps checking in instead of asking once and then running free to the cap:

| agent | `max_cost_usd` | `ask_thresholds_usd` |
|---|---|---|
| `blog_writer`, `editor` | $25.00 | $6.25, $11.25, $16.25, $21.25 |
| `social_writer` | $25.00 | $7.50, $12.50, $17.50, $22.50 |
| supervisor (`user_daily_cost_budget`) | $25.00 | $5.50, $10.50, $15.50, $20.50 |

Every threshold must be **strictly less than** `max_cost_usd`. The factory validates this on each evaluation, and a threshold at or above the cap makes every turn fail closed with `Denied by policy (policy evaluation error: ValueError)` -- see [Troubleshooting](demo.md#troubleshooting).

The two shipping layers **do not produce two prompts.** The engine evaluates every policy and joins all ASK reasons into one pending approval, so the human sees a single request carrying both reason lines.

### Custom policy: `publish_gate`

Four rules. R4 stands on its own — it is the only one that looks at a tool outside the guarded pair — and R1, R3, R2 are evaluated in that order on `publish_content` / `post_social`:

1. **R1 — DENY** `post_social` until this session has recorded a successful `update_backlog(status="APPROVED")` for that slug. The editorial intent is *short-form content cannot precede the long-form post it cites*; what R1 actually enforces is the recorded state transition, not the existence of a blog or an editor verdict. The supervisor performs that transition only after a `PASS`, which is what links the two.
2. **R3 — DENY** once `max_articles_per_cycle` (currently 5) **articles** have

   shipped this cycle. The unit is the article (a distinct backlog slug), not
      the call — shipping one article takes three guarded calls, so counting calls
      would stop the second article halfway.

      The rule is **finish what you started, do not start a new one.** A slug
      already in the cycle's shipped set is never refused, so no article is left
      published with its social copy stranded. A new slug past the ceiling is
      refused on its first call, and the ceiling holds until the next UTC day.

      Note it caps articles *started*, not shipping actions: an already-counted
      slug can be re-published without the ceiling noticing. R2 is what holds
      there, asking on every call.
3. **R2 — ASK** any other `publish_content` or `post_social`, naming the slug and what is being shipped.
4. **R4 — DENY** an `update_backlog(status="PUBLISHED")` write for an article

   this session did not watch fully ship: `publish_content` succeeded **and**
      every social variant staged for it was posted. Always a DENY, never an ASK,
      so no human joins the unattended path.

      R4 exists because `PUBLISHED` is the one status that is not a description of
      work but **a claim that the work finished** — and it is the column a
      dashboard reads. Step 13 of the prompt orders it correctly, but a prompt is
      not enforcement.

      Half-shipped is the case that matters: a blog that published while its
      staged social posts were skipped is what a naive "did anything ship?" check
      waves through. Two limits — an article with no social variant staged counts
      as complete once published, and R4 gates a tool call, so it says nothing
      about an agent that edits `backlog.md` directly.

### What is and is not gated

`read_backlog` and `save_artifact` are **never** gated. `update_backlog` is
never gated for `READY`, `DRAFTED`, `EDITED` or `APPROVED` — every status that
describes work in progress.

The one exception is the terminal `PUBLISHED` transition, and it does not blunt
the contrast: **R4 gates no work.** The producing tier still runs start to
finish with no human. R4 only checks the claim that the work finished, and
answers DENY or ALLOW, never ASK.

### How the gate knows what was approved

`publish_gate` keeps its state in `session_state` and records it on
`tool_result`, not `tool_call`. The engine withholds `state_updates` when a
policy returns ASK, so a gated call could never record itself. Success is read
fail-closed: a result with no `error` counts, anything else does not.

**One subtlety if you write your own stateful policy.** Policies are evaluated
on two paths, and only one carries state:

- the **server** path, which has the persisted `session_state`
- the **runner-local** path, which sees only the tool name and arguments, and
discards any `state_updates` you return

A rule that DENIES on missing state would fire *permanently* on the local path,
so an approved post could never be sent. `publish_gate` spots this via
`conversation_id` and **defers**, letting the server make the stateful call.
R1, R3 and R4 all do this.

For R1 and R3 that is free, because `guarded_tools` still ASKs locally. **R4 is
where it costs something:** nothing else gates `update_backlog`, so a
`PUBLISHED` write on the local path goes through unchecked. It is still the
right trade — denying on known-missing state would fail every local write — but
it is why R4 is a backstop, not a guarantee.

### Two state scopes, deliberately not merged

`publish_gate` keeps two separate records:

| key | scope | whose record |
|---|---|---|
| `_publish_gate_cycle_slugs` | one UTC day | R3's ceiling. Resetting at midnight is the point. |
| `_publish_gate_ship_progress` | the session, per slug | R4's completion check. An article does not become unshipped at midnight. |

Keying R4 on the ceiling's record would be a bug: a publish at 23:59 and its
status write at 00:01 would be refused. So R4 uses the session scope. The cost
is that because the daily schedule uses `session_mode: new`, a `PUBLISHED`
write in a later session than the publish is refused. In the normal flow steps
12 and 13 are moments apart, so it does not come up.

---

## Guardrails

The research rule is worth calling out, because an unsupervised writer with a search tool is a liability. `blog_writer` is the **only** agent with `web_search`, and its prompt restricts it to the URLs listed in that backlog entry's `sources:` field — nothing else. If a source is missing or unreachable it must say so in the draft rather than substituting another source. A factory that quietly invents its citations is worse than one that stops.

---

## Filesystem access

Only two agents can touch files, and that is on purpose.

| agent | `os_env` block | can write files? |
|---|---|---|
| `content_factory` (supervisor) | none | no |
| `social_writer` | none | no |
| `blog_writer` | yes | yes |
| `editor` | yes | yes (needs it for `read_local_file`) |

The `os_env` block is what grants an agent the `sys_os_read` / `sys_os_write` /
`sys_os_edit` / `sys_os_shell` tools. Leave it out and the agent gets none of
them.

**Why the supervisor has none.** An early run of this example hit a sandbox
failure launching the Codex sub-agent. The supervisor decided it could fix its
own configuration, and edited `agents/blog_writer/config.yaml` to turn the
sandbox off. The edit was reverted and never committed — but in an example
about irreversible actions needing a human, that is the wrong failure.

The fix was to remove the capability, not to add a prompt rule saying "don't".
A prompt rule is what already failed: the model wrote its own justification for
the edit into a code comment.

Nothing was lost. All six tools run as server-side subprocesses and never used
the agent's `os_env`. On `claude-sdk` the native `Write` / `Edit` / `Bash`
tools are not exposed either, so the supervisor has no way to write a file.

**The** `no_self_modification` **backstop.** A `cel` policy that DENIES the file
and shell tools by name. For `blog_writer` and `editor` it does real work. For
the supervisor there is nothing to gate, and it is there so that re-adding
`os_env` later cannot quietly restore the capability.

It uses CEL rather than the `read_only_os` builtin because `read_only_os`
matches write and edit names only, and allows `sys_os_shell` — and a shell
redirect rewrites YAML just as well as an edit does.

It DENIES rather than ASKS because the original bad edit happened in a headless
run, where nobody can answer a prompt. An ASK nobody can answer is the pressure
that caused the problem.

### What this does not close

`blog_writer` runs on `harness: codex`, and Codex ships its own file tools that
are not Omnigent tools. Two things follow:

1. **The sandbox does not stay read-only.** Because the agent is passed

   Omnigent-bridged tools, Codex upgrades its sandbox to `workspace-write`. The
      bundle sits inside the workspace, so `agents/blog_writer/config.yaml` is
      writable.
2. **No policy can gate it.** Codex's native calls arrive at Omnigent marked

   `internally_executed` — they have *already run*. A DENY would be a report
      about a finished write, not a gate.

Setting `disable_native_tools: true` removes the shell tool but not
`apply_patch`, so the capability remains.

So, plainly: a supervisor that cannot write files can still ask `blog_writer`
to write one, one delegation hop away. What changed is the blast radius —
workspace instead of the whole filesystem — not whether it is possible.

Closing it fully means moving `blog_writer` off Codex, which would delete the
cross-harness premise this example exists to show. That is a product decision,
not a fix.

`tests/test_self_edit_guard.py` pins this section, so deleting the disclosure
fails the suite.

## Tests

The gate's four rules, `save_artifact`'s append-vs-truncate split, the
disk-derived dashboard, and the absence of filesystem access are the places
where a careless edit changes behaviour silently, so each has an executable
spec:

```bash
python examples/content_factory/tests/test_publish_gate.py
python examples/content_factory/tests/test_save_artifact.py
python examples/content_factory/tests/test_read_dashboard.py
python examples/content_factory/tests/test_self_edit_guard.py
# or: pytest examples/content_factory/tests/
```

`test_self_edit_guard.py` pins the invariant above at three strengths: the
YAML shape (no config declares `os_env`), the resolved behaviour (a real
`ToolManager` built against each of the four configs grants no `sys_os_*`
tool — the assertion that actually matters, since a framework regression would
sail past a YAML check), and the documentation. It also checks the backstop is
wired to a registry builtin, DENIES writes *and* shell across the bundle while
abstaining on all five staging tools, and that no config sets
`os_env`, and — because the Codex bypass below is real — they read both README
files and fail if the disclosure text is deleted. A docs-pinning test opens the
file or it does not exist.

Stdlib only, and `tests/` sits outside `tools/python/` so nothing in it is
auto-discovered as an agent tool. The six cases that execute the real
real `ToolManager` and the real policy skip when Omnigent is not installed;
the config and documentation invariants always run.

---

## How to Demo

See [demo.md](demo.md) for a ~12 minute script. The short version:

1. Show `backlog.md` and the two-tier `artifacts/` layout — one file explains the whole policy.
2. Run a cycle. Watch Codex draft and Claude edit, and watch steps 1–11 complete with no human input.
3. Watch it stop at step 12 and ask.
4. Try to post social copy for a slug that was never approved. **DENIED** — and read the reason.
5. Ship five articles, then try a sixth. **DENIED** until the next cycle — but the fifth article's remaining social posts still go out.
6. Ask it to mark something `PUBLISHED` that never shipped. **DENIED** — the status column cannot lie.

---

## Files

```
examples/content_factory/
├── config.yaml                     supervisor
├── agents/
│   ├── blog_writer/config.yaml     Codex — the only researcher; loads blog-style
│   ├── editor/
│   │   ├── config.yaml             Claude — PASS / REVISE / REJECT
│   │   └── tools/python/           read_local_file
│   └── social_writer/config.yaml   Claude — X + LinkedIn
├── policies/
│   └── publish_gate.py             the gate: R1 / R3 / R4 DENY, R2 ASK
├── tools/python/                   six tools, two of them guarded
├── tests/                          executable specs for the gate, staging, and dashboard
├── skills/blog-style/SKILL.md      house style, loaded by blog_writer
├── backlog.md                      six seeded content feature ideas
└── artifacts/                      everything the factory makes
```
