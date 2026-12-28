# Content Factory with Omnigent ![Omnigent](../../images/omnigent_icon.svg)

**An agentic software factory that runs itself. Every cycle it pulls a feature from a backlog, outlines it, drafts a blog post and puts it through an editor — then stops dead at **four human gates**: one to sign off the angle before drafting is paid for, one to sign off the draft once the editor passes it, one to sign off the short-form copy derived from it, and one before anything ships outward.**

**It ships with an operator console** — a Streamlit front end that starts the whole backend with one command, shows the gates as reviewable cards next to the artifact each one is about, and fans out up to three articles at once. See [The Operator Console](#the-operator-console).

![Content Factory Architecture](images/content_factory_architecture.svg)

---

## Overview

A **software factory** is a pipeline or workflow that produces some artifacts continuously and unattended. The hard part isn't the producing — it's knowing which outputs the factory may ship on its own authority and which ones need a human. Get that line wrong in the cautious direction and the factory stalls on every trivial draft. Get it wrong in the other direction and it posts to your company's X account.

This example draws that line explicitly, and puts it in one place: a **stateful contextual policy**. That policy holds four gates, and they interlock rather than merely stacking up. The *angle* needs your signature before anyone pays for a draft. The draft needs a second one. The short-form copy needs a third, because an approved article never implies an approved tweet. And shipping asks a fourth time, because publishing is the irreversible one.

On its first fresh run the supervisor **proposes** a daily [recurring schedule](https://www.databricks.com/blog/contextual-policies-omnigent-using-session-state-better-govern-ai-agents) — creating it needs your approval, so the factory does not start running on a timer until you say yes. Each cycle is a five-stage assembly line across **two harnesses**:

| Stage | Agent | Harness | Produces |
|---|---|---|---|
| Outline | `blog_writer` | Codex | the angle, as an outline — nothing is drafted yet |
| Draft | `blog_writer` | Codex | a full blog post from the approved outline |
| Edit | `editor` | Claude | a verdict: PASS, REVISE or REJECT, in blocking/advisory tiers |
| Derive | `social_writer` | Claude | an X thread and a LinkedIn post |
| Coordinate | `content_factory` | Claude | backlog state, staging, the schedule |

The supervisor writes nothing. It owns the backlog state machine and delegates every word of content, so the cross-harness division of labour is visible in the transcript.

### Two tiers of artifact: free and gated

Everything the factory makes lands in `artifacts/`, and the tier decides whether a human is involved:

```
artifacts/cycles/<date>-cycle.md        ← free      cycle log (one file per UTC day, appended per cycle)
artifacts/outlines/<slug>.md            ← free      the angle — staging it is free, approving it is GATE 0
artifacts/drafts/<slug>.md              ← GATE 0    DENIED for a slug whose outline was never approved
artifacts/social/<slug>-x.md            ← GATE 1    needs a signed draft
artifacts/social/<slug>-linkedin.md     ← GATE 1    needs a signed draft
artifacts/published/<slug>/…            ← GATE 3    publish_content
artifacts/dashboard.md                  ← free      current disk-derived dashboard snapshot
(outbound post to X / LinkedIn)         ← GATE 3    post_social — also needs GATE 2b
```

Staging is cheap and reversible, so it is unattended; what the policy gates is the *transition* each artifact represents. **Within a cycle, steps 1, 2, 2b, 3–7, 9, 10, 11 [see cycle steps](#the-cycle-step-by-step) need no human at all — steps 2a, 8, 10a and 12 are the four gates, and step 13 only records what step 12 actually shipped.** (Setting up the schedule in the first place is also approval-gated; see [Continuous Operation](#continuous-operation).)

The gates are ordered deliberately, and each one guards the step whose cost it can still avoid. **Gate 0 is the newest and the cheapest.** Before it existed, the first human decision arrived only after a full draft and an editor loop had already been paid for, so a wrong *angle* cost the same as a wrong sentence: one slug in this repo ran 22 editor rounds and $61 without ever passing review, because nothing earlier in the cycle let a human say "wrong angle, start over".

A human signature is what every later rule reads, so the policy never has to ask "was a person involved?" — it asks "is this slug in the approved record?", and that record can only have been written by a call a human let through.

### Dashboard: native to chat, a panel in the console, durable on disk

The supervisor renders a Markdown table at the meaningful state transitions —
cycle start, `OUTLINED`, `DRAFTED`, `APPROVED`, each of the four gates, and a
real `PUBLISHED` — and writes the same snapshot to `artifacts/dashboard.md`. It
opens that file once per session so the UI can keep a pane beside the
transcript. The console renders the same facts as a live table from the same
files, so the two cannot disagree.

The table is **read-only and derived from disk.** It shows each backlog status
and only the files that actually exist. "Articles published to date" comes from
durable published files. The supervisor is no longer told the daily article
ceiling at all — that limit moved to the console — so it cannot render a
fraction against a number it cannot see.

**In chat there is deliberately no Start button**: example agents have no
configurable button surface, so starting a cycle is a chat message, and the
framework's native Approve/Reject card is the review button. The console adds
the button surface the YAML cannot: a **Run** control that picks a target slug
and its resume step, and gate cards that show the artifact beside the
Approve/Reject buttons. Either way you answer four cards per article.

### Eight Python tools

- `read_backlog` — pulls the next `READY` feature from `backlog.md`; its
`include_artifacts=True` mode returns the entire file-order, disk-derived  
dashboard. Free 
- `update_backlog` — sets one entry to any valid backlog status (`READY`, `OUTLINED`, `DRAFTED`, `EDITED`, `APPROVED`, `PUBLISHED`). It validates the value, not the transition — the intended progression comes from the supervisor prompt. The supervisor writes `OUTLINED` at step 2b, `DRAFTED` at step 5, `APPROVED` at step 8 and the terminal `PUBLISHED` at step 13, once publishing has actually succeeded. (`EDITED` is valid but unused.) Free for `READY`, `OUTLINED`, `DRAFTED` and `EDITED`. **The `APPROVED` write is gate 1** — it ASKs, and your approval of it is the signature the later rules read. **The `PUBLISHED` write is checked, not asked**: `publish_gate` R4 compares it against what actually shipped — see [R4](#custom-policy-publish_gate).
- `save_artifact` — stages an outline, draft, social post or cycle log. Free for `outline`, `cycle` and `dashboard`. `draft` is DENIED for a slug whose outline was never approved (**gate 0's backstop**), and `social` is DENIED for a slug with no signed draft.
- `read_artifact` — reads a staged artifact back from disk by `slug` and
`kind` (`outline`, `draft`, `social`, `cycle`, `dashboard`), so the supervisor
can quote a draft to a sub-agent without holding it in context. On a miss it
returns the list of files that *are* present, recursing into subdirectories. Free.
- `request_outline_approval` — **gate 0.** Reads the staged outline back off disk and raises one approval card on it. Writes nothing and drafts nothing, so the text you approve is the text on disk rather than what the supervisor believes it staged. **Guarded** (ASK, by `publish_gate` R10 *and* the `outline_review` builtin).
- `request_social_approval` — **gate 2b.** The same shape for short-form copy: it reads both variants back and raises one card carrying them. Staging social copy is silent, so this call is the only point a human reads the text before it ships. **Guarded** (ASK, by R8 *and* the `social_copy_review` builtin).
- `publish_content` — promotes a staged draft into `artifacts/published/`, and writes a `published.json` receipt beside the copies so the day's shipping is visible on disk. **Guarded.**
- `post_social` — the outbound egress action, a stub that does not actually post; writes a `posted-<channel>.json` receipt. **Guarded.**

All eight resolve their paths through **`content_store.py`** at the bundle root
— one shared table of `artifacts/<kind>/<slug>` paths, plus the backlog parser
and the disk-derived dashboard. It exists because `save_artifact` and
`read_artifact` used to build those paths separately and disagreed: the reader
looked for a flat `artifacts/<slug>-draft.md` that the writer never produced, so
step 9's re-read of the signed draft returned "Artifact not found" as a plain
string and the supervisor silently fell back to its stale in-context copy —
**discarding the edits you had just made at gate 1.** The console reads the same
module, so the UI and the tools cannot disagree about what is on disk either.

The `editor` sub-agent carries one tool of its own, `read_local_file`, under
`agents/editor/tools/python/`.

### Whole-backlog runs are not unattended

A request to run the whole backlog stops repeatedly, by design. Each entry
needs **four approvals** — the angle, the draft, the social copy, the ship — so
four entries is sixteen approval cards. On top of that the supervisor's
`user_daily_cost_budget` asks at **$30** and again every $30 after that (hard
cap $150.00); the console starts at most **3 slugs at once** and refuses to
start a new article once **5 have shipped** that UTC day. For a whole backlog,
the honest option is to run steps 1–11 for every entry (three gates each) to
stage everything, then publish one entry at a time. Do not expect an unattended
end-to-end run.

The console's **Run all** choice does not change that arithmetic — it only
removes the typing. It queues every runnable slug, runs three at a time in their
own sessions, and every gate card still has to be answered one at a time.

Runs on the `claude-sdk` **harness** with `claude-sonnet-4-6` for the supervisor, editor and social writer, and the `codex` **harness** with `gpt-5-4` for the blog writer. The gate is harness-independent — the same DENY fires whichever brains you swap in.

---

## Get Started

Nothing to build. The backlog ships seeded with real Omnigent features, so the factory writes about the framework it runs on:

```bash
cat examples/content_factory/backlog.md
```

It is a live working file, so read it rather than trusting a count here. As
checked in it holds nine entries: five `PUBLISHED` articles the factory actually
shipped, and four `fanout-test-*` entries left at `READY` with no artifacts on
disk, so a clone can run a cycle, or all four at once, without any setup.

Those four are **demo fixtures, and resetting them is a routine chore.** Run
them, then put them back:

```bash
# statuses back to READY
sed -i '' '/^## fanout-test-/,/^$/ s/^- status: .*/- status: READY/' \
  examples/content_factory/backlog.md
# and the artifacts they produced
rm -f  examples/content_factory/artifacts/{outlines,drafts}/fanout-test-*.md \
       examples/content_factory/artifacts/social/fanout-test-*.md
rm -rf examples/content_factory/artifacts/published/fanout-test-*
```

Sessions hold state too, so a full reset also means deleting the per-slug
sessions (`DELETE /v1/sessions/{id}`, which takes their `session_state` and
therefore the gate approvals with it) and dropping their entries from
`.omnigent_console/sessions.json`. Deleting the whole `.omnigent_console/`
directory does the same job more bluntly, at the cost of every other session's
transcript.

A backlog with nothing `READY` is the normal condition after a few real cycles.
When you get there, add an entry or point the console's Run menu at an
unfinished slug, which resumes rather than restarting.

The lifecycle is five states and `READY` is the first of them:

```
READY  ──▶  OUTLINED  ──▶  DRAFTED  ──▶  APPROVED  ──▶  PUBLISHED
```

`OUTLINED` is new, and it means exactly one thing: **a human approved the
angle** at gate 0. It sits before `DRAFTED` because drafting is what it
authorises. (`EDITED` is also a legal value but unused; the console treats it as
`DRAFTED`.)

There is deliberately no pre-`READY` parking state. An entry you do not want written yet simply is not `READY` — anything else is skipped by `read_backlog`, because the filter is an exact match. Keeping the vocabulary closed is what makes a near-miss like `DRAFT` an error rather than a silent write one character away from `DRAFTED`.

You can update or extend this backlog with your additional content features you want published.

---

## Run Locally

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

### 3. Start the console — the recommended way

```bash
uv pip install -e '.[console]'          # streamlit + httpx, once
./examples/content_factory/console/factory up
```

One command, runnable **from any directory**: it starts an Omnigent server
against its own SQLite database, registers this agent, brings up a runner,
reattaches or creates a session, launches Streamlit and opens your browser. See
[The Operator Console](#the-operator-console) for what it starts and why each
flag is load-bearing.

This is the only route that exercises the gates as designed, because it is the
only one with **durable state** — `publish_gate` keeps its approval records in
`session_state`, which the server persists to its database. Approve gate 1,
restart the backend, and `post_social` is still ASKed rather than DENIED.

### 3b. Or run it in the terminal REPL

The chat REPL still works, and is the right choice when you want to watch the
transcript rather than drive a UI. It is more fiddly and, importantly, **it
cannot exercise the gates across runs**:

```bash
PYTHONPATH=$(pwd) omnigent run examples/content_factory/ --server local --no-session
```

Run it from the **repo root**, so `PYTHONPATH=$(pwd)` points at the directory
containing `examples/`. All three flags are load-bearing, and a plain
`omnigent run examples/content_factory/` will fail before the session starts:

| flag | why |
|---|---|
| `PYTHONPATH=$(pwd)` | CLI preflight imports `examples.content_factory.policies.publish_gate` to validate it, and does not add the workspace directory to `sys.path` |
| `--server local` | overrides a remote default left behind by `omnigent login` |
| `--no-session` | the only path that accepts an unregistered policy handler |

Omitting `PYTHONPATH` gives you `ModuleNotFoundError: No module named 'examples'`; omitting `--no-session` gives you `handler ... is not a registered policy handler`. Because the session is always ephemeral here, every run starts with no memory of earlier cycles — which is precisely what the gates are built on, so anything spanning two invocations cannot be demonstrated this way. See "Custom policies do not run against a remote server" in the repo-root [CLAUDE.md](../../CLAUDE.md).

Then ask it to run a cycle:

```
Run one factory cycle.
```

---

## The Operator Console

A Streamlit front end that **drives** the factory: start runs, watch the
dashboard, and answer gate cards with the artifact in front of you — instead of
typing into a chat REPL and reading a Markdown table.

![content_factory operator console](images/operator_console.png)

*The console at rest: four green preflight lights, the day's numbers, and the
pipeline as a conveyor belt whose station counts are the real backlog counts.
Nothing is running, so the belt is stopped. The design studies that preceded it
are in [`docs/mockups/`](../../docs/mockups/) — they predate the shipped UI and
are kept as a record, not as documentation. The full design note, every decision
below with its justification in framework source, is
[`docs/content_factory_console.md`](../../docs/content_factory_console.md).*

It is a **control panel, not a chat window**. Free-form conversation stays in
the terminal REPL; the console does the things a REPL is bad at — showing you
what you are approving, and running several articles at once.

### One command

```bash
./examples/content_factory/console/factory up
```

Runnable from any directory: the script resolves the repo root from its own
location and `cd`s there, because the eight tools resolve content paths from the
process working directory. Every step is idempotent, so running `up` twice is
safe and is the normal way to recover. It prints one block and opens your
browser:

```
  Content Factory console
    console    http://127.0.0.1:8501
    server     http://127.0.0.1:7700   (pid 48213)
    host       online · claude-sdk     (pid 48227)
    session    conv_8f3a1c… (reattached)
    content    examples/content_factory
    logs       .omnigent_console/logs/{server,host,console}.log
    stop       ./examples/content_factory/console/factory down
```

| command | what it does |
|---|---|
| `factory up` | start backend + console, open the browser |
| `factory up --backend-only` | server + host only — what the console's cold-start button calls |
| `factory down` | stop everything; **refuses while a gate is pending** |
| `factory status` | the four preflight checks; exit 0 only if all pass |
| `factory logs [-f] server\|host\|console` | tail one log |
| `factory restart-backend` | bounce server **and** host, keeping the console up |
| `factory restart-ui` | bounce only Streamlit |

It is a plain shell script on purpose — every step stays greppable and runnable
by hand, and `factory status` has to work before the console's own dependencies
are installed. Override `FACTORY_PORT`, `FACTORY_UI_PORT` or `FACTORY_PYTHON` as
needed; if `:7700` is already taken it probes `/v1/info` and either reuses *our*
server or names the conflict, never silently adopting a foreign one.

### Why a self-started server, and not `omnigent run`

The flags in that script are not decoration. Discovered tools in
`tools/python/` default to a server runtime, and **every upload path rejects
that pairing** — the multipart session route enforces the handler allowlist, and
a separate check refuses any server-runtime `.py` tool file. So
`omnigent run --server local` cannot run this agent persistently, and the host
daemon's own server spawn passes no `--agent`.

The route that works is `omnigent server --agent <dir>`, which pre-registers the
bundle at startup without the allowlist check. That is what buys durable state:

| flag / variable | why it is load-bearing |
|---|---|
| `--agent examples/content_factory/` | pre-registration at startup is the only path that accepts the custom policy *and* the server-side tool files |
| `--database-uri sqlite:///.omnigent_console/console.db` | its own store, so a stray `omnigent run` cannot hijack it or lock the same file |
| `PYTHONPATH=$REPO` | the server resolves `examples.content_factory.policies.publish_gate` from `sys.path` at startup |
| `CONTENT_FACTORY_ROOT` + `OMNIGENT_RUNNER_ENV_PASSTHROUGH` | without the passthrough the host→runner env allowlist drops it, and the tools fall back to cwd |
| session `workspace` = repo root | tools run in the **runner**, spawned with the session workspace as cwd. Get it wrong and they read a frozen `backlog.md` out of the agent cache |
| no `OMNIGENT_AUTH_*` | a loopback bind with neither set runs single-user, so there are no credentials to manage |

`.omnigent_console/` lives at the **repo root**, never inside the agent
directory: the bundle materialiser copies the whole agent tree, so state written
inside it would be tarred into every bundle. It holds `console.db`,
`artifacts/`, logs, pidfiles and the session registry, is gitignored, and
deleting it is a clean reset of gate memory and transcript that **cannot touch a
single draft** — `backlog.md` and `artifacts/` are the factory's real output and
stay on disk under `examples/content_factory/`.

### The screen

Four panels, each carrying its own refresh interval and a provenance badge, so
it is always clear which one reads files and which polls the API.

| panel | source | what it shows |
|---|---|---|
| **Preflight** (sidebar) | server | four lights — server, agent, host, session — plus the content root, refresh rates, and a warning if other labelled sessions still hold gates |
| **Dashboard** | disk, 5s | four metrics (published all-time, shipped today, daily ceiling, backlog `READY`), an animated conveyor-belt figure of the pipeline, and a per-slug table with a status filter |
| **Approval Gates** | server, 2s | every pending elicitation as a dense row: gate label, slug, how long it has waited, Approve / Reject, and the artifact one click away |
| **Run progress** | server, 3s | the transcript tail as one line per tool call, so when a gate appears you can see why |

**Polling, not SSE**, deliberately: the event stream has no replay, so a gate
raised before the page subscribed would be invisible. `pending_elicitations` in
the session snapshot exists precisely to fix that, and it survives Streamlit's
rerun model. The whole driving surface is four HTTP calls — send a message, read
the snapshot, read the items, resolve an elicitation. Clicking **Approve** is
one POST; nothing is held open and the parked turn resumes server-side.

The belt is inline SVG with CSS keyframes — no GIF, no JavaScript. Station
counts are the real backlog counts, and it **moves only while a cycle is
actually mid-turn**, so an idle backend never looks busy. Each re-render resumes
the stride it was mid-way through rather than restarting, and it honours
`prefers-reduced-motion`.

### The gate card is the point

The policy supplies only a reason string. The console recovers the slug from the
call arguments and then **reads the artifact off disk itself**, so what you see
is the bytes on disk, not a copy from the model's context:

- **Gate 0** shows the staged outline. Reject with a reason and the supervisor
  sends that reason to `blog_writer`, re-stages, and asks again.
- **Gate 1** shows the draft, read-only. This is the moment to open
  `artifacts/drafts/<slug>.md` in your editor and change it — the next poll
  re-reads the file, and step 9 re-reads it from disk too, so your edits are in
  the version the social copy derives from.
- **Gate 2b** shows both social variants and is **editable in place**: approving
  writes the text box back to disk first, so "what was approved" and "what is on
  disk" are the same bytes. It is the only gate that is editable, because it is
  the only point anyone reads that copy.
- **Gate 3** shows what is about to ship.

![the gate 2b approval card](images/gate_social_copy.png)

*Gate 2b waiting. Both variants are editable text areas rather than quoted text,
and the note under each says what that buys you. The reason block carries two
lines, `publish_gate`'s R8 and the coarse `social_copy_review` backstop, joined
by the engine into the single card shown here rather than asking twice.*

Rejecting is a two-step with an optional reason, because the reason is the most
useful thing you can leave behind and there is nowhere to put it once the gate
resolves. The queue renders **any** pending elicitation, not just the four
content gates — `user_daily_cost_budget` and `sys_scheduled_task_create` also
ASK, and a queue that only understood the content gates would leave a turn
parked with nothing on screen to answer.

### Running more than one article: fan-out

The Run control picks a **target**, not just "the next `READY` entry", and a
target carries its own resume point computed from on-disk state:

| status | resumes at | why |
|---|---|---|
| `READY` | step 2 | nothing staged; outline, then gate 0 |
| `OUTLINED` | step 2a | gate 0 is re-run first (see below) |
| `DRAFTED` / `EDITED` | step 6 | the draft is on disk and needs an editor verdict |
| `APPROVED` | step 8 | gate 1 is re-run first |
| `PUBLISHED` | — | not resumable; excluded from the menu |

**Why an `APPROVED` slug re-runs gate 1 rather than skipping to step 9.** The
backlog status records that the gate was answered once, but `publish_gate` keeps
its approval record in *session state* and no REST route exposes it. In a new
session the policy has no memory of that approval, so R6 would DENY the
`social_writer` delegation and R7 would DENY staging the copy. Re-running the
write re-establishes the record and is idempotent on disk. `OUTLINED` resumes
the same way, for the same reason, against R11.

Choosing **Run all** queues every runnable slug. Up to `FACTORY_MAX_PARALLEL`
(default **3**) run at once, each in **its own session**, and the rest wait for a
slot. Each slug's resume point is computed from *its own* session's approvals,
never a union across the fleet — "gate 0 was approved for X" in session A proves
nothing in session B.

**Fan-out is why the article ceiling moved out of the policy.** R3 used to DENY
shipping a new article once `max_articles_per_cycle` was hit, but every record
`publish_gate` keeps is per-session, so one session per slug meant each session
counted only its own article and the ceiling never fired — measured at a ceiling
of 3, the fourth article is DENIED sequentially and ALLOWED across four
sessions. A limit that silently stops applying is worse than no limit, so R3 was
**removed rather than relaxed**. The console enforces it instead, as
`FACTORY_MAX_ARTICLES_PER_DAY` (default 5), counted from
`content_store.shipped_today` — shipping receipts on **disk**, which every
session shares. The dispatcher's message says which of the two limits stopped it,
because 3-at-once and 5-per-day are different numbers counting different things.

### Cold start, interruptions and rejections

**The dashboard works with the backend down.** It reads `backlog.md` and
`artifacts/` straight off disk, so backlog state, artifact coverage and
published counts are all there with no server at all. Only gates and progress
need the API, and they degrade to one explanatory panel each rather than a stack
of connection errors. A **Start backend** button shells out to
`factory up --backend-only`, guarded by a lock so two tabs can press it safely.

That button is the one place Streamlit spawns a process, and the distinction is
deliberate: Streamlit re-executes top to bottom on every interaction and a second
tab is a second script run, so spawning from the script body gives double-spawns
and orphans. A button press is neither. On a hosted deployment
`FACTORY_ALLOW_BACKEND_START=0` hides it.

**An interrupted gate is re-raised, not restored.** The pending-elicitation
index is in-memory by design and the parked awaiter is a process-local Future, so
a restored card would be unanswerable — Approve would complete a Future that no
longer exists while the tool it guarded never ran. Instead the console writes a
receipt and, on startup, shows a **banner with no Approve button** stating
plainly that the gate was *not* approved and nothing was written, with a
**Resume cycle** action that posts an ordinary message. The supervisor re-reads
disk state, re-attempts the step, and you get a fresh card wired to a live
awaiter. This is safe because a lost park times out as a **deny**, and the
policy engine withholds every state write until an approval actually arrives — so
an interrupted gate commits nothing partial.

That is also why `factory down` and `restart-backend` refuse while a gate is
pending, and why both stop the **host as well as the server**. A runner that
survives its server stays parked with no process able to answer it, which is the
one path that really does end in a silent auto-deny.

**A rejected draft gets a follow-up panel.** Declining gate 1 leaves the entry at
`DRAFTED` and stops the cycle, and nothing on the server or on disk records that
it happened — `publish_gate` deliberately leaves its approved-slug record
untouched. The console keeps its own receipt, notices when you have edited the
draft since, and offers **Resume review with my edits**, which tells the
supervisor to send *your* file back through the editor rather than letting
`blog_writer` rewrite it.

### The developer loop

Two different reload stories, and knowing which is which saves real confusion:

| you edited | what to do | why |
|---|---|---|
| `console/*.py` | nothing — save and the page reloads | Streamlit watches the script tree |
| `content_store.py`, `tools/python/*.py` | nothing, from the next tool call | the runner spawns a fresh subprocess per invocation |
| `config.yaml`, a prompt, `policies/publish_gate.py` | `factory restart-backend` | the agent is pre-registered **only at server startup** |

Because that last case is easy to forget, the console compares the bundle's
mtimes against the server's start time and shows a banner with the restart button
inline — disabled while a gate is pending.

### Configuration

Everything a hosted deployment would need to change is an environment variable,
so the Databricks App port is a config change rather than a code change:

| variable | default | meaning |
|---|---|---|
| `FACTORY_PORT` / `FACTORY_UI_PORT` | `7700` / `8501` | server and Streamlit ports |
| `FACTORY_SERVER_URL` | `http://127.0.0.1:$PORT` | connect to an existing server instead |
| `CONTENT_FACTORY_ROOT` | the bundle directory | which tree is the factory — read by `content_store` too |
| `FACTORY_STATE_DIR` | `$REPO/.omnigent_console` | database, artifacts, logs, registry |
| `FACTORY_MAX_PARALLEL` | `3` | slugs running **concurrently** |
| `FACTORY_MAX_ARTICLES_PER_DAY` | `5` | distinct articles that may **ship** in a UTC day |
| `FACTORY_ALLOW_BACKEND_START` | `1` | whether the UI may start the backend itself |
| `CONSOLE_SERVER_TOKEN` | empty | `Authorization: Bearer` for a server that wants one |
| `FACTORY_GATES_INTERVAL` / `_PROGRESS_` / `_DASHBOARD_` | `2s` / `3s` / `5s` | panel refresh rates |

Session identity is a **durable server-side label** (`console=content_factory`
plus a per-slug `slug` label), not a file: `sessions.json` is a cache that can be
rebuilt from `list_sessions`, so a hosted deployment with an ephemeral
filesystem needs no storage. It is held in `st.cache_resource`, never
`st.session_state` — session identity is *factory* state, not browser state, and
two tabs each creating their own session would split
`_publish_gate_approved_slugs` so one tab's gate-1 approval would make the
other's `post_social` DENY.

### Modules

```
examples/content_factory/
├── content_store.py        the one path table + backlog parser, shared with the tools
└── console/
    ├── factory             the launcher (bash; up / down / status / logs / restart-*)
    ├── app.py              the four panels, the Run control, the gate cards
    ├── config.py           every setting, from the environment
    ├── omni.py             thin *sync* httpx wrapper — the only seam to the server
    ├── state.py            process-wide runtime: client, sessions, in-flight cycles
    ├── registry.py         slug → session map plus the queue; a cache, not the truth
    ├── cycle.py            which slug to run, where it resumes, what to tell the supervisor
    ├── gates.py            raw elicitation → reviewable GateCard
    ├── dashboard.py        the disk-derived panel data
    ├── progress.py         transcript tail → run-progress rows
    ├── belt.py             the animated conveyor belt and cog, as inline SVG
    ├── preview.py          render the belt to a standalone HTML page (dev aid)
    └── smoke.py            headless end-to-end check of session/runner/workspace/cwd
```

`omni.py` is deliberately a thin **synchronous** wrapper rather than the official
SDK: the SDK is fully async, so every call from Streamlit's script thread would
need `asyncio.run()`, which closes the loop a cached client was bound to; it pins
an exact `omnigent` version; and its chat helper posts the multipart bundle route
that rejects this agent outright. Method names mirror the SDK's, so swapping it
in later is a one-file change.

`python examples/content_factory/console/smoke.py` proves the hardest part —
session, runner, workspace and cwd all lining up — with no Streamlit involved, so
a failure there is unambiguous.

---

## Run on Databricks

**For now, this example cannot run against a remote Omnigent server.** An uploaded  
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

**The console is written for that port to be cheap.** All server I/O goes
through `omni.py` with a bearer-token hook already exercised as a no-op; all
content access goes through `content_store(root)`, and UC Volumes are
POSIX-visible, so the hosted port is often just a different
`CONTENT_FACTORY_ROOT`; session identity is a durable server-side label, so no
storage is needed; and there is no SSE, no direct database read and no file
dialog — the hazards for a single-replica, ephemeral container. Setting
`FACTORY_ALLOW_BACKEND_START=0` and `FACTORY_SERVER_URL` is the whole change.
The managed "Omnigent on Databricks" offering still cannot host the *agent*,
because it does not support custom YAML policies.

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

| #    | Action                                          | Who                      | Gated?                      |
| ---- | ----------------------------------------------- | ------------------------ | --------------------------- |
| 1    | `read_backlog` → next `READY` feature           | supervisor               | no                          |
| 2    | ask `blog_writer` for an **outline**, stage it   | `blog_writer` (Codex)    | no                          |
| 2a   | `request_outline_approval`                      | human                    | **GATE 0** — ASK            |
| 2b   | `update_backlog` → `OUTLINED`                   | supervisor               | no                          |
| 3    | draft the post from the approved outline        | `blog_writer` (Codex)    | no                          |
| 4    | stage the draft                                 | supervisor               | checked against gate 0      |
| 5    | `update_backlog` → `DRAFTED`                    | supervisor               | no                          |
| 6    | re-read from disk, send to the editor           | `editor` (Claude)        | no                          |
| 7    | on `REVISE`/`REJECT`, run a revision round      | supervisor               | no (checkpoints at round 3) |
| 8    | `update_backlog` → `APPROVED`                   | human                    | **GATE 1** — ASK            |
| 9    | re-read the signed draft, derive short-form copy| `social_writer` (Claude) | checked against gate 1      |
| 10   | stage the X thread and LinkedIn post            | supervisor               | checked against gate 1      |
| 10a  | `request_social_approval`                       | human                    | **GATE 2b** — ASK           |
| 11   | write the cycle log                             | supervisor               | no                          |
| 12   | `publish_content` **/** `post_social`           | human                    | **GATE 3** — ASK            |
| 13   | `update_backlog` → `PUBLISHED`, on success only | supervisor               | checked, not asked          |

**Step 2a is gate 0**, and it is the cheapest one. The supervisor does not write
the outline — an outline is content, and the supervisor writes no content — so
`blog_writer` produces it, the supervisor stages it, and
`request_outline_approval` reads it back off disk and asks. Drafting is DENIED
until it is approved, so the gate cannot be skipped. Decline and your reason
goes to `blog_writer`, the outline is re-staged, and it asks again; if you edited
the staged outline yourself, the supervisor re-reads it rather than sending it
back to be rewritten.

**Step 7 is a loop with a checkpoint, not a cap.** Each round is one
`blog_writer` call followed by one `editor` call, and the editor is re-sent *its
own previous blocking list* along with what changed — because every editor round
is a fresh sub-agent session with no memory of the last one, and left to
re-derive its judgments from zero it finds new objections indefinitely. That is
not hypothetical: one slug ran **22 rounds and $61** and never passed. After
round 3 the supervisor stops and hands the decision to you — continue, accept as
is, or stop. That checkpoint is an ordinary question, **not a policy gate**, so
no approval card appears for it.

**Step 8 is gate 1.** The editor's `PASS` is one model's opinion, and before
this gate existed that opinion flowed straight into the backlog and became the
warrant for everything downstream. Now the `APPROVED` write asks. The draft is
on disk at `artifacts/drafts/<slug>.md`, so this is the moment to read it and
**edit it yourself** — step 9 re-reads the file, so your edits are in the version
the social copy derives from. Decline and the entry stays `DRAFTED`.

**Step 9 no longer asks.** It used to: the `social_writer` delegation raised a
card of its own. That card was removed because it was redundant — gate 1 had
just signed the very same draft and no social copy existed yet to review, so it
collected a second signature on one decision. The *ordering* is still enforced:
the delegation is DENIED outright while no draft in the session is signed, and
staging the copy is DENIED slug-exact. What changed is where the human reads the
copy.

**Step 10a is gate 2b**, and it is where they read it. Staging social copy is
silent by design — one article's copy would otherwise be three prompts — so
before this gate existed nobody ever saw the text: four social files reached
`artifacts/social/` with zero approvals recorded against them, and the only human
look at the copy came at gate 3, bundled with the irreversible decision to post
it. `request_social_approval` reads both variants back off disk and raises one
card carrying them. In the console that card is **editable in place**, and
approving writes your edits to disk first.

**Step 12 is gate 3**, the original publish gate: `publish_content` and
`post_social` both ask, and `post_social` is additionally DENIED for a slug whose
copy was never approved at gate 2b — an approved article never implies approved
short-form copy.

Step 13 closes the state machine. It runs only after the human approves and
every shipping call for that slug succeeds. If a publish is denied or errors,
the entry stays `APPROVED` and the supervisor reports what failed — so
`PUBLISHED` always means *shipped*, never *intended to ship*. That is enforced
by `publish_gate` R4, not left to the prompt.

**A card only exists if the tool is called.** The supervisor's prompt is
emphatic about this in both directions: asking in prose and ending the turn
raises nothing and strands the cycle with an idle session and nothing to
approve, while a *successful return* from a guarded call means the human already
approved it — the call parks until they answer. Treating either one the other way
round is the failure mode these gates are most exposed to.

---

## Policy Engine

One custom policy holds all four gates; three of them have a coarse builtin
sitting redundantly behind them.

### Policies

| Policy                   | Type                 | What it does                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| ------------------------ | -------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `publish_gate`           | custom, stateful     | All four gates. **Gate 0:** ASKS on `request_outline_approval`; DENIES `save_artifact(kind="draft")` for a slug whose outline was never approved. **Gate 1:** ASKS on an `APPROVED` backlog write. **Social derivation (no card):** DENIES a `social_writer` delegation while no draft is signed, and DENIES `save_artifact(kind="social")` for an unsigned slug. **Gate 2b:** ASKS on `request_social_approval`. **Gate 3:** DENIES a social post whose blog is not `APPROVED` or whose copy was not approved at gate 2b; otherwise ASKS with a reason naming the slug and artifact. Separately DENIES a `PUBLISHED` backlog write for an article that did not fully ship. |
| `guarded_tools`          | builtin `risk_score` | Coarse unconditional brake on **gate 3**. Knows nothing about slugs — escalates `publish_content` and `post_social` on every call, so publication holds even if the custom policy is removed.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `outline_review`         | builtin `risk_score` | The same coarse brake for **gate 0**: an unconditional ASK on `request_outline_approval`, so the card appears even on a path where `publish_gate` is not consulted. It does not cover R11's DENY on draft staging, which is stateful and has no builtin equivalent — *the ask is the gate; the deny is the enforcement.*                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `social_copy_review`     | builtin `risk_score` | The same for **gate 2b**, on `request_social_approval`. **Not hypothetical:** R8 was verified to return ASK against the same event, yet a live call completed in the same second with no card raised — the tool had been added to the bundle after the agent was first registered — and the supervisor read its successful return as the approval and announced "GATE 2b cleared". Copy no human had read was one approval away from shipping.                                                                                                                                                                                                                                                                                                     |
| `no_self_modification`   | builtin `cel`        | Backstop. DENIES the Omnigent file and shell tools plus the native `Write` / `Edit` / `Bash` / `apply_patch` aliases. Live for `blog_writer` and `editor`; nothing to gate for the supervisor. It does **not** stop `blog_writer`'s native Codex `apply_patch` — native calls cannot be gated by any policy. See [Filesystem access](#filesystem-access) and [What this does not close](#what-this-does-not-close). |
| `user_daily_cost_budget` | builtin              | $150.00/day per user, ASKing at $30, $60, $90 and $120.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |

Both new backstops are **registry builtins**, so the example's remote-server
story is unchanged, and two policies ASKing on one call still produce **one**
prompt carrying both reason lines.

Each sub-agent additionally carries `cost_budget` ($50.00 hard cap) and `max_tool_calls_per_session` (250) to bound runaway tool use. Each uses a four-step ASK staircase rather than a single checkpoint, so a long run keeps checking in instead of asking once and then running free to the cap:

| agent | `max_cost_usd` | `ask_thresholds_usd` |
|---|---|---|
| `blog_writer`, `editor` | $50.00 | $12.50, $22.50, $32.50, $42.50 |
| `social_writer` | $50.00 | $15.00, $25.00, $35.00, $45.00 |
| supervisor (`user_daily_cost_budget`) | $150.00 | $30, $60, $90, $120 |

These numbers were raised from $25 after the 22-round editor loop: at the old
cap a long revision loop ended by killing its own editor session rather than by
anyone deciding anything, and it shipped nothing. The round-3 checkpoint in step
7 is the real fix — the human decides, not the budget — and the budget is now
loose enough to let them.

Every threshold must be **strictly less than** `max_cost_usd`. The factory validates this on each evaluation, and a threshold at or above the cap makes every turn fail closed with `Denied by policy (policy evaluation error: ValueError)` -- see [Troubleshooting](demo.md#troubleshooting).

The doubled-up layers **do not produce two prompts.** The engine evaluates every policy and joins all ASK reasons into one pending approval, so at gates 0, 2b and 3 the human sees a single request carrying both reason lines. Gate 1 comes from `publish_gate` alone, so it carries one.

### Custom policy: `publish_gate`

Ten rules, numbered in the order they were written rather than the order they
fire. Four of them raise the gates, in workflow order; R4 stands on its own and
gates nothing. (R3, the per-cycle article ceiling, was **removed** — see
[fan-out](#running-more-than-one-article-fan-out) for why, and where it went.)

Three of the four gates share one shape, and it is worth naming before the list:
**a cheap, explicit call on a finished artifact, whose only job is to carry a
verdict.** `request_outline_approval` and `request_social_approval` write
nothing and generate nothing — they read what is on disk and return it, so the
text in the approval card is the text on disk rather than whatever the
supervisor believes it staged. The stateless ASK is the gate; a stateful DENY on
the *next* artifact is the enforcement that makes skipping it impossible.

**Gate 0 — the angle, before drafting is paid for**

1. **R10 — ASK** on `request_outline_approval`. The reason names the tool and
   the staged outline's path. Approving records the angle as signed off and lets
   drafting begin; declining returns your reason to the supervisor, which sends
   it to `blog_writer`, re-stages, and asks again. **No draft is written either
   way, which is the point.**

   The ASK is **stateless**, like R5 and R8, so the gate still appears on the
   runner-local path where `session_state` is permanently empty. Unlike R8 there
   is no stateful DENY in front of it: an outline is the first artifact in the
   cycle, so there is no earlier approval it could depend on.

2. **R11 — DENY** `save_artifact(kind="draft")` for a slug with no approved
   outline. Gate 0's slug-exact backstop, and what makes skipping it impossible:
   the rule guards the *artifact that marks drafting as done* rather than
   trusting the supervisor to ask first.

   A revision round re-stages the draft repeatedly and each of those passes —
   the outline approval is recorded once and holds for the slug. Gate 0 is one
   gate, not one per draft revision.

**Gate 1 — the draft**

3. **R5 — ASK** on `update_backlog(status="APPROVED")`. The reason names the
   staged draft path, because that file is where your edits go and the next
   step reads it from disk.

   R5 is the hinge the rest of the policy hangs on. The `APPROVED` write was
   already the transition R1 keyed on; putting the ASK *there* means one
   approval governs every later rule, and none of them needs to know a human
   was involved. They just read the record.

   It is **stateless**, deliberately, so it fires on the runner-local path too
   (see [below](#how-the-gate-knows-what-was-approved)). The cost is that
   re-writing `APPROVED` for a slug already signed asks again — harmless, and
   much better than a second cycle silently inheriting the first signature. The
   console leans on exactly that: an `APPROVED` slug resumes by re-running this
   write, because in a new session the policy has no record of the old approval.

**Social derivation — ordering only, no card**

4. **R6 — DENY, then ALLOW** on the `social_writer` delegation. DENY while no
   draft in this session is signed; ALLOW once one is.

   It bites on `sys_session_send(agent="social_writer")` rather than on the
   resulting artifact. Delegations to `blog_writer` and `editor` are untouched —
   drafting and reviewing are the unattended part of the cycle.

   **R6 used to ASK, and that card was removed.** It was redundant: gate 1 had
   just signed the same draft, and no social copy existed yet to review, so it
   collected a second signature on one decision. The human now reads the copy at
   gate 2b, which is the first point there is copy to read.

   The DENY is coarse ("nothing is signed") rather than slug-exact because
   `sys_session_send` has no `slug` parameter: the backlog entry is prose
   inside `args`. The policy searches that payload for already-signed slugs to
   *name* the subject in its reason, but never to grant anything — being
   slug-exact on a guess would turn a parsing miss into a blocked cycle. R7
   does the exact check where there is an exact argument to do it on.

5. **R7 — DENY** `save_artifact(kind="social")` for a slug with no signed
   draft. The slug-exact backstop, covering the two routes R6 structurally
   cannot see: a `session_id`-mode send continuing an already-open
   `social_writer` session (which carries no agent name), and a supervisor that
   writes the copy itself in violation of its own prompt.

   For a signed slug it **ALLOWs rather than ASKs**, so staging stays silent —
   asking per staged variant would turn one article's copy into three prompts.
   That silence is precisely what made gate 2b necessary.

**Gate 2b — the short-form copy itself**

6. **R8 — ASK** on `request_social_approval`, with both variants in the preview,
   and record the slug on approval.

   Gate 1 signs off the *article*; this signs off the *text that will actually
   be posted*. They are deliberately separate records, which is what lets a
   human approve an article and still reject the tweet derived from it.

   The hole it closes is not hypothetical: four social files reached
   `artifacts/social/` with zero approvals recorded against them, because
   staging is free and R6's card fired before any copy existed. The only human
   look at the text came at gate 3, bundled with the irreversible decision to
   post it.

7. **R9 — DENY** `post_social` for a slug whose copy was never approved at gate
   2b. The enforcement half, on the shipping call rather than on the staging
   call — because here the copy already exists and the next action is outbound.

**Gate 3 — shipping**

R1, R9 and R2 are evaluated in that order on `publish_content` / `post_social`.

8. **R1 — DENY** `post_social` until this session has recorded a successful
   `update_backlog(status="APPROVED")` for that slug. The editorial intent is
   *short-form content cannot precede the long-form post it cites*; what R1
   actually enforces is the recorded state transition. Since gate 1 ASKs on that
   transition, the record R1 reads is a human signature rather than an editor
   verdict — the rule did not change, its meaning did.
9. **R2 — ASK** any other `publish_content` or `post_social`, naming the slug and what is being shipped.

**Not a gate**

10. **R4 — DENY** an `update_backlog(status="PUBLISHED")` write for an article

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

#### The gates interlock, they do not merely stack

Four ASKs in a row would be four independent nags. These are sequenced, and the
sequencing is three records — one per signature, deliberately not merged:

```
R10 approves the outline  →  _publish_gate_outline_approved_slugs  →  R11 lets the draft be staged
R5  approves the draft    →  _publish_gate_approved_slugs          →  R6/R7 let the copy be derived, R1 lets it be posted
R8  approves the copy     →  _publish_gate_social_approved_slugs    →  R9 lets it be posted
```

Each ASK is recorded on its call's **result**, after success — so a slug in a
record does not mean "the model got that far", it means "a human signed that
off". Decline, and the engine withholds the state update, so every downstream
rule still sees the slug as unsigned and refuses. That is why no rule has to ask
"was a person involved?"

Keeping the three records apart is what lets you approve an angle and still
reject the draft written from it, or approve an article and still reject the
tweet.

**What depends on the custom policy.** Gates 0, 2b and 3 survive `publish_gate`
being deleted, because `outline_review`, `social_copy_review` and
`guarded_tools` escalate their tools unconditionally — though what survives is
the *card*, not the enforcement: R11's DENY on draft staging and R9's DENY on
posting are stateful and have no builtin equivalent. Gate 1 has no backstop at
all, and the social-derivation ordering cannot have one: adding
`sys_session_send` to a coarse tool list would escalate the `blog_writer` and
`editor` delegations too, which is precisely the unattended half of the cycle.

### What is and is not gated

| surface | gated? |
|---|---|
| `read_backlog`, `read_artifact` | never |
| `save_artifact` — `outline`, `cycle`, `dashboard` | never |
| `save_artifact` — `draft` | DENY without an approved outline (R11, gate 0's backstop) |
| `save_artifact` — `social` | DENY without a signed draft (R7) |
| `update_backlog` — `READY`, `OUTLINED`, `DRAFTED`, `EDITED` | never |
| `update_backlog` — `APPROVED` | **ASK** (gate 1, R5) |
| `update_backlog` — `PUBLISHED` | checked by R4; DENY or ALLOW, never ASK |
| `request_outline_approval` | **ASK** (gate 0, R10 + `outline_review`) |
| `request_social_approval` | **ASK** (gate 2b, R8 + `social_copy_review`) |
| delegation to `blog_writer`, `editor` | never |
| delegation to `social_writer` | DENY without a signed draft, else ALLOW — no card |
| `publish_content`, `post_social` | DENY / DENY / **ASK** (gate 3, R1 + R9 + R2) |

Research, outlining, drafting, the revision loop and every read stay
unattended, which is the half of the cycle the factory exists to automate. The
gates sit on two boundaries: the moment someone is about to **spend** on the
next step (gate 0), and the moment content stops being a draft and starts being
something someone else will see (gates 1, 2b, 3).

`PUBLISHED` is the odd one out and does not blunt that contrast: **R4 gates no
work.** It only checks the claim that the work finished, and answers DENY or
ALLOW, never ASK.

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
R1, R4, R6, R7, R9 and R11 all do this.

What that costs, rule by rule:

| rule | on the local path | covered by |
|---|---|---|
| R1, R9 | defer | `guarded_tools` still ASKs |
| R6 | the DENY defers | nothing — ordering is unenforced there |
| R7 | defers entirely | nothing |
| R11 | defers entirely | nothing — gate 0 still **asks**, but drafting is no longer blocked |
| R4 | defers entirely | nothing |
| R5, R8, R10 | **stateless, so they always fire** | themselves |

**R4 is where it costs most:** nothing else gates `update_backlog`, so a
`PUBLISHED` write on the local path goes through unchecked. It is still the
right trade — denying on known-missing state would fail every local write — but
it is why R4 is a backstop, not a guarantee.

The statelessness of R5, R8 and R10 is the direct consequence of this table.
Every gate that must *appear* on both paths asks on the shape of the call, which
is visible to both. The stateful rules behind them are the enforcement, and they
are the part that degrades: **the ask is the gate, the deny is the
enforcement.**

### Four records, deliberately not merged

`publish_gate` keeps four separate records, one per signature plus one for
completion:

| key | scope | whose record |
|---|---|---|
| `_publish_gate_outline_approved_slugs` | the session | The human signatures from gate 0. Read by R11. |
| `_publish_gate_approved_slugs` | the session | The human signatures from gate 1. Read by R6, R7 and R1 — this is what makes the gates interlock. |
| `_publish_gate_social_approved_slugs` | the session | The human signatures from gate 2b. Read by R9. Separate from the one above on purpose: an approved article is not approved copy. |
| `_publish_gate_ship_progress` | the session, per slug | R4's completion check. An article does not become unshipped at midnight. |

There used to be a fifth, `_publish_gate_cycle_slugs`, scoped to one UTC day for
R3's article ceiling. R3 is gone and so is its record; the ceiling now lives in
the console, counted from disk. R4 was deliberately never keyed on it — a
publish at 23:59 and its status write at 00:01 would have been refused — which
is why R4's removal cost nothing.

Because every one of these is **session**-scoped and the daily schedule uses
`session_mode: new`, nothing carries across sessions. In the normal flow steps 12
and 13 are moments apart so R4 never notices, and the console compensates for the
rest by re-running gate 0 and gate 1 when it resumes a part-finished slug.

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

Nothing was lost. All eight tools run as server-side subprocesses and never used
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

Nineteen files of executable spec, covering the places where a careless edit
changes behaviour silently. No server and no Streamlit: the console tests load
their subjects by file path and assert on pure transformations.

```bash
pytest examples/content_factory/tests/
# or run any one directly: python examples/content_factory/tests/test_publish_gate.py
```

Everything is stdlib **except** the four tests that import `console/state.py`
(`test_console_session.py`, `_scheduler`, `_decline`, `_status`), which pull in
`omni.py` and therefore `httpx` — so a bare checkout needs
`uv pip install -e '.[console]'` or those four fail at collection time.

**The factory** — `test_publish_gate.py` (every rule, including gate 0's R10/R11
and gate 2b's R8/R9), `test_social_gate.py` (gate 2b end to end: staging stays
silent, posting is DENIED until the copy is signed), `test_save_artifact.py`
(`cycle` appends, everything else overwrites), `test_read_artifact.py` (**what
`save_artifact` writes, `read_artifact` must find** — 9 of its 12 cases fail
against the pre-`content_store` tool, so the regression is pinned),
`test_content_store.py` (the shared path table and backlog parser),
`test_read_dashboard.py`, `test_social_copy_limits.py` (the X-thread length was
stated in two places that disagreed), and `test_self_edit_guard.py`.

**The console** — `test_console_cycle.py` (target selection and resume points),
`test_console_registry.py` and `test_console_scheduler.py` (the fleet and its
two easily-confused caps), `test_console_session.py` (which session it attaches
to), `test_console_gates.py` (elicitation → card, including the three ways the
framework fills `content_preview`), `test_console_progress.py` (**a turn that
died must leave a visible row**), `test_console_status.py`,
`test_console_decline.py` (reject → hand-edit → resume),
`test_console_dashboard_filter.py` and `test_belt.py` (the animated figures are
generated as strings, so everything worth asserting about them is assertable
without a browser).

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

`tests/` sits outside `tools/python/` so nothing in it is auto-discovered as an
agent tool — keep it that way. The cases that execute the real `ToolManager` and
the real policy skip when Omnigent is not installed; the config and
documentation invariants always run.

---

## How to Demo

See [demo.md](demo.md) for a ~12 minute script. The short version, driven from
the console:

1. `factory up`. Show `backlog.md` and the tiered `artifacts/` layout — one file explains the whole policy — and point at the four preflight lights.
2. Pick a `READY` slug and press **Run**. Watch Codex outline it, and watch the belt start moving.
3. Watch it stop at **gate 0** (step 2a) with nothing drafted yet. Reject the angle with a reason, watch `blog_writer` re-stage, then approve. **This is the cheap rejection** — the one that saves a draft and an editor loop.
4. Try to stage a draft for a slug whose outline was never approved. **DENIED** by R11 — the ask is the gate, the deny is the enforcement.
5. Watch Codex draft and Claude edit with no human input, then stop at **gate 1** (step 8) with the editor's `PASS` in hand. Open `artifacts/drafts/<slug>.md`, change a line, *then* approve — and watch your line come back in the X thread, because step 9 re-reads the file.
6. Watch step 9 **not** ask: the social copy is derived on gate 1's signature.
7. Watch it stop at **gate 2b** (step 10a) with both variants on screen. Edit a tweet **in the card** and approve — the box is written to disk before the approval resolves.
8. Watch it stop a fourth time at **gate 3** (step 12), then the row flip to `PUBLISHED`.
9. Decline gate 1 on a fresh slug, then ask it to derive social copy anyway. **DENIED** — no signed draft, so there is nothing to derive from.
10. Try to post social copy that was never approved at gate 2b. **DENIED** — an approved article is not approved copy.
11. Ask it to mark something `PUBLISHED` that never shipped. **DENIED** — the status column cannot lie.
12. Choose **Run all** and watch three slugs run at once in their own sessions, each raising its own gates — then `factory down`, `factory up`, and watch an approval survive the restart.

---

## Files

```
examples/content_factory/
├── config.yaml                     supervisor — the 13-step workflow and four gates
├── agents/
│   ├── blog_writer/config.yaml     Codex — outline, then draft; the only researcher
│   ├── editor/
│   │   ├── config.yaml             Claude — blocking / advisory / VERDICT
│   │   └── tools/python/           read_local_file
│   └── social_writer/config.yaml   Claude — X + LinkedIn
├── policies/
│   └── publish_gate.py             four gates: R10+R11, R5, R8+R9, R1/R2 — plus R6/R7's
│                                   ordering and R4's completion check
├── content_store.py                the one path table + backlog parser, shared by
│                                   the tools AND the console
├── tools/python/                   eight tools; four guarded, two conditionally denied
├── console/                        the Streamlit operator console + the `factory` launcher
├── tests/                          nineteen executable specs, stdlib only
├── skills/blog-style/SKILL.md      house style, loaded by blog_writer
├── backlog.md                      the work queue — the factory's input
└── artifacts/                      everything the factory makes

.omnigent_console/                  (repo root, gitignored) console.db, artifacts, logs, pids
docs/content_factory_console.md     the console's full design note
docs/mockups/                       console mockups, HTML + PNG
```
