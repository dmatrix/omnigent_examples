# Content Factory with Omnigent ![Omnigent](../../images/omnigent_icon.svg)

**An agentic software factory. It pulls a feature from a backlog, outlines it, drafts it, edits it and derives social copy, unattended. Then it stops at four human gates: the angle, the draft, the copy, and anything outbound.**

![Content Factory Architecture](images/content_factory_architecture.svg)

---

## The problem it solves

Producing content continuously is easy. Knowing **which outputs a factory may ship on its own authority** is the hard part. Over-gate it and it stalls on every trivial draft; under-gate it and it posts to your company's X account.

This example puts that line in one place, a **stateful contextual policy**, and makes the gates interlock rather than merely stack. Each gate guards the step whose cost it can still avoid.

| Stage | Agent | Harness | Gate |
|---|---|---|---|
| Outline | `blog_writer` | Codex | **0** the angle |
| Draft | `blog_writer` | Codex | **1** the finished article |
| Edit | `editor` | Claude | none |
| Derive social | `social_writer` | Claude | **2b** the copy |
| Ship | supervisor | Claude | **3** publishing |

The supervisor writes nothing. It owns the backlog state machine and delegates every word, so the cross-harness division of labour is visible in the transcript.

---

## The four gates

| gate | asks on | blocks |
|---|---|---|
| **0** | `request_outline_approval` | drafting, until the outline is signed |
| **1** | `update_backlog(status="APPROVED")` | deriving or staging social copy |
| **2b** | `request_social_approval` | `post_social` |
| **3** | `publish_content`, `post_social` | the irreversible step |

**Gate 0 is the cheapest.** Before it existed the first human decision arrived at gate 1, after a draft and an editor loop were already paid for, so a wrong *angle* cost the same as a wrong sentence. One slug ran **22 editor rounds and $61** without ever passing review, because nothing earlier let a human say "wrong angle, start over".

**Gate 2b exists because staging is silent.** Asking per variant would turn one article into three prompts, so staging stays free. The consequence was that nobody read the text: four social files reached `artifacts/social/` with zero approvals against them, and the only human look came at gate 3, bundled with the decision to post.

### How they interlock

Each gate records its approval on the call's **result**, so a slug in a record means *a human signed that off*, not *the model got that far*:

```
GATE 0  -> _publish_gate_outline_approved_slugs -> lets the draft be staged
GATE 1  -> _publish_gate_approved_slugs         -> lets copy be derived, staged, posted
GATE 2b -> _publish_gate_social_approved_slugs  -> lets the copy be posted
```

Decline, and the engine withholds the state update, so every downstream rule still sees the slug as unsigned and refuses. That is why no rule has to ask "was a person involved?" Keeping the three records separate is what lets you approve an angle and still reject the draft written from it.

**A card only exists if the guarded tool is called.** Asking in prose and ending the turn raises nothing and strands the cycle. A *successful return* from a guarded call means the human already approved, because the call parks until they answer. Confusing either direction is the failure mode these gates are most exposed to.

---

## Run it

```bash
omnigent setup                          # once
uv pip install -e '.[console]'          # once
./examples/content_factory/console/factory up
```

That brings up an Omnigent server, a runner, a session and a Streamlit console, then opens your browser. **It is the only route with durable state**, which is what makes the gates demonstrable at all: `publish_gate` keeps its records in `session_state`, and the server persists them. Approve a draft, restart the backend, and the policy still knows.

![content_factory operator console](images/operator_console.png)

The console's real job is that you can see what you are approving. The policy supplies only a reason string, so the console recovers the slug from the call arguments and reads the artifact off disk itself. Gate 2b is editable in place, and approving writes the box back to disk first, so what was approved and what is on disk are the same bytes.

![the gate 2b approval card](images/gate_social_copy.png)

The chat REPL still works, and is the right choice when you want to watch the transcript. It throws its state away each run, so nothing spanning two invocations can be shown:

```bash
PYTHONPATH=$(pwd) omnigent run examples/content_factory/ --server local --no-session
```

All three flags are load-bearing: `PYTHONPATH` makes the policy module importable, `--server local` overrides a remote default left by `omnigent login`, and `--no-session` is the only path that accepts an unregistered policy handler.

**Console details:** [`console/README.md`](console/README.md) · **design note:** [`docs/content_factory_console.md`](../../docs/content_factory_console.md)

### Why it cannot run on a remote server

An uploaded bundle is rejected twice: `publish_gate` is not a registered policy handler, and a bundle may not ship server-side Python tool files at all. Both checks are deliberate, since they stop an upload injecting arbitrary Python. The models still route through Databricks AI Gateway, so a Databricks credential is enough on the local path. See [CLAUDE.md](../../CLAUDE.md).

---

## The cycle

| # | Action | Who | Gated? |
|---|---|---|---|
| 1 | `read_backlog` to the next `READY` feature | supervisor | no |
| 2 | ask `blog_writer` for an outline, stage it | `blog_writer` | no |
| 2a | `request_outline_approval` | human | **GATE 0** |
| 2b | `update_backlog` to `OUTLINED` | supervisor | no |
| 3-4 | draft from the approved outline, stage it | `blog_writer` | checked vs gate 0 |
| 5 | `update_backlog` to `DRAFTED` | supervisor | no |
| 6-7 | editor verdict, then revision rounds | `editor` | no |
| 8 | `update_backlog` to `APPROVED` | human | **GATE 1** |
| 9-10 | re-read the signed draft, derive and stage copy | `social_writer` | checked vs gate 1 |
| 10a | `request_social_approval` | human | **GATE 2b** |
| 11 | write the cycle log | supervisor | no |
| 12 | `publish_content` / `post_social` | human | **GATE 3** |
| 13 | `update_backlog` to `PUBLISHED`, on success only | supervisor | checked, not asked |

**Step 7 checkpoints, it does not cap.** Each round is one `blog_writer` call then one `editor` call, and the editor is re-sent its own previous blocking list, because every editor round is a fresh sub-agent session with no memory of the last one. Left to re-derive its judgments from zero it finds new objections indefinitely, which is how one slug reached 22 rounds. After round 3 the supervisor hands the decision to you, as an ordinary question rather than a policy gate, so no card appears.

**Step 8 is where you edit.** The draft sits at `artifacts/drafts/<slug>.md`, and step 9 re-reads it from disk, so your edits land in the version the social copy derives from.

**Step 13 closes the state machine.** It runs only after every shipping call for that slug succeeds, so `PUBLISHED` always means *shipped*, never *intended to ship*. R4 enforces that, not the prompt.

---

## Policies

| policy | type | what it does |
|---|---|---|
| `publish_gate` | custom, stateful | All four gates plus R4's completion check. Ten rules, each one's reasoning in [`policies/publish_gate.py`](policies/publish_gate.py) |
| `outline_review` | builtin `risk_score` | Coarse unconditional ASK behind gate 0 |
| `social_copy_review` | builtin `risk_score` | Coarse unconditional ASK behind gate 2b |
| `guarded_tools` | builtin `risk_score` | Coarse unconditional ASK behind gate 3 |
| `no_self_modification` | builtin `cel` | DENIES the file and shell tools. See [Filesystem access](#filesystem-access) |
| `user_daily_cost_budget` | builtin | $150/day per user, asking at $30, $60, $90 and $120 |

Each sub-agent also carries `cost_budget` ($50 cap) and `max_tool_calls_per_session` (250), each with a four-step ASK staircase so a long run keeps checking in instead of running free to the cap. Every threshold must be **strictly less than** the cap, or the policy fails closed on every turn.

**Why three gates are doubled up.** Not belt-and-braces. R8 was verified to return ASK against the same event, yet a live `request_social_approval` call completed in the same second with no card raised, and the supervisor read its successful return as the approval and announced "GATE 2b cleared". The tool had been added to the bundle after the agent was first registered. Two policies asking on one call still produce **one** prompt carrying both reason lines.

**What survives deleting `publish_gate`:** the *cards* at gates 0, 2b and 3, because the builtins are unconditional. Not the enforcement. The DENY rules are stateful with no builtin equivalent, and gate 1 has no backstop at all. **The ask is the gate; the deny is the enforcement.**

### The ceiling that moved out of the policy

R3 used to DENY shipping a new article past a per-cycle limit. It could not survive one session per slug: every record this policy keeps is per-session, so each session counted only its own article. Measured at a ceiling of 3, the fourth article is DENIED sequentially and **ALLOWED across four sessions**. A limit that silently stops applying is worse than no limit, so R3 was deleted, and the console enforces it by counting shipping receipts on disk, which every session shares.

---

## Tools and artifacts

Eight tools, auto-discovered from `tools/python/`. `read_backlog`, `read_artifact` and most `save_artifact` kinds are free. `request_outline_approval`, `request_social_approval`, `publish_content` and `post_social` are guarded. `save_artifact(kind="draft")` and `(kind="social")` are DENIED for an unsigned slug.

All eight resolve paths through **`content_store.py`**, which exists because `save_artifact` and `read_artifact` each carried their own copy of the path convention and silently disagreed. The reader looked for a flat `artifacts/<slug>-draft.md` the writer never produced, so step 9's re-read returned `"Artifact not found"` as a plain string, and the supervisor fell back to its stale in-context copy, **discarding the edits you had just made at gate 1.** The console reads the same module, so the UI and the tools cannot disagree either.

```
artifacts/outlines/<slug>.md              staging is free, approving it is GATE 0
artifacts/drafts/<slug>.md                DENIED without an approved outline
artifacts/social/<slug>-{x,linkedin}.md   DENIED without a signed draft
artifacts/published/<slug>/...            GATE 3, plus the receipts the console counts
artifacts/cycles/<date>-cycle.md          free
```

---

## Guardrails

`blog_writer` is the **only** agent with `web_search`, and its prompt restricts it to the URLs in that backlog entry's `sources:` field. If a source is missing or unreachable it must say so in the draft rather than substituting another. A factory that quietly invents its citations is worse than one that stops.

## Filesystem access

Only `blog_writer` and `editor` declare `os_env`, which is what grants the `sys_os_*` tools. The supervisor and `social_writer` have none.

**Why the supervisor has none.** An early run hit a sandbox failure launching the Codex sub-agent, and the supervisor decided it could fix its own configuration: it edited `agents/blog_writer/config.yaml` to turn the sandbox off, and wrote its own justification into a code comment. In an example about irreversible actions needing a human, that is the wrong failure. The fix was to remove the capability rather than add a prompt rule saying "don't", because a prompt rule is exactly what had just failed.

Nothing was lost. All eight tools run as server-side subprocesses and never used the agent's `os_env`, and on `claude-sdk` the native `Write` / `Edit` / `Bash` tools are not exposed either.

`no_self_modification` is the backstop. It uses CEL rather than the `read_only_os` builtin because that builtin matches write and edit names only and allows `sys_os_shell`, and a shell redirect rewrites YAML just as well as an edit does. It DENIES rather than ASKS because the original bad edit happened in a headless run, where nobody can answer a prompt.

### What this does not close

`blog_writer` runs on `harness: codex`, which ships its own file tools that are not Omnigent tools. Two things follow.

**The sandbox does not stay read-only.** Because the agent is passed Omnigent-bridged tools, Codex upgrades its sandbox to `workspace-write`, and the bundle sits inside the workspace, so `agents/blog_writer/config.yaml` is writable.

**No policy can gate it.** Codex's native calls arrive marked `internally_executed`, meaning they have *already run*. A DENY would be a report about a finished write, not a gate. Setting `disable_native_tools: true` removes the shell tool but not `apply_patch`, so the capability remains.

So, plainly: a supervisor that cannot write files can still ask `blog_writer` to write one, one delegation hop away. What changed is the blast radius, workspace instead of the whole filesystem, not whether it is possible. Closing it fully means moving `blog_writer` off Codex, which deletes the cross-harness premise this example exists to show. That is a product decision, not a fix.

`tests/test_self_edit_guard.py` pins this section, so deleting the disclosure fails the suite.

---

## Continuous operation

There is **no cron field in agent YAML**. Recurring work is created at runtime, through a tool, and the factory creates a daily schedule only if none already targets this agent:

```yaml
rrule: "FREQ=DAILY;BYHOUR=9;BYMINUTE=0"
session_mode: new
```

**Creating a schedule is itself approval-gated.** The first thing you approve is the factory's own existence, which is the right default for an agent proposing to wake up every morning and write on your behalf.

> **Observed behaviour, honestly:** a fresh run did call `sys_scheduled_task_list` before reading the backlog, but then described creating the schedule instead of calling `sys_scheduled_task_create`. So the schedule proposal is **not yet reliably reproduced**.

---

## The backlog

```bash
cat examples/content_factory/backlog.md
```

Five states, and `READY` is the first:

```
READY -> OUTLINED -> DRAFTED -> APPROVED -> PUBLISHED
```

`OUTLINED` means exactly one thing: **a human approved the angle** at gate 0. There is deliberately no pre-`READY` parking state, because `read_backlog` filters on an exact match, which is what makes a near-miss like `DRAFT` an error rather than a silent write.

As checked in: five `PUBLISHED` articles the factory shipped, and four `fanout-test-*` entries at `READY` with no artifacts, so a clone can run one cycle, or all four at once, with no setup. Those four are demo fixtures. Put them back after a run:

```bash
sed -i '' '/^## fanout-test-/,/^$/ s/^- status: .*/- status: READY/' \
  examples/content_factory/backlog.md
rm -f  examples/content_factory/artifacts/{outlines,drafts}/fanout-test-*.md \
       examples/content_factory/artifacts/social/fanout-test-*.md
rm -rf examples/content_factory/artifacts/published/fanout-test-*
```

Sessions hold the gate approvals, so a full reset also means deleting the per-slug sessions (`DELETE /v1/sessions/{id}` takes their `session_state` with them) and dropping them from `.omnigent_console/sessions.json`.

**A whole-backlog run is not unattended.** Four entries is sixteen approval cards. The console's **Run all** removes the typing, not the judgment: three slugs run at once, each in its own session, and every card is still answered one at a time.

---

## Tests, demo, files

```bash
pytest examples/content_factory/tests/
```

Nineteen files covering the gate rules, the shared path table, the console's pure logic and the invariants above. [`tests/README.md`](tests/README.md) says what each pins; [`demo.md`](demo.md) is a ~12 minute script.

```
config.yaml           supervisor: the 13-step workflow and four gates
agents/               blog_writer (Codex), editor, social_writer (Claude)
policies/             publish_gate.py, ten rules
content_store.py      one path table, shared by the tools AND the console
console/              Streamlit operator console + the `factory` launcher
tools/python/         eight tools
tests/                nineteen executable specs
skills/blog-style/    house style, loaded by blog_writer
backlog.md            the work queue, the factory's input
artifacts/            everything the factory makes
```

Config reference: [`README_YAML_CONFIG.md`](README_YAML_CONFIG.md).
