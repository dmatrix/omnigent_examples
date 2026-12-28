# content_factory: a Streamlit front end that drives the factory

## Context

The goal: **run the whole content factory from a Streamlit UI** — start content runs, watch
the dashboard update, and attend to approval gate cards — instead of typing into a chat
REPL and reading a Markdown table.

`docs/content_factory_console_plan.md` (91 lines, still in the working tree, never
committed) concluded the opposite: *"use what exists, build nothing."* It is wrong, and this
plan replaces it. Worse, it prescribed `--server local --no-session`, which gives a
throwaway database — so `publish_gate`'s R1/R3/R4 rules can never be exercised across runs.
It recommended the one mode that defeats the gates the example exists to demonstrate.

**Decisions taken with the user:**

| Decision | Choice |
|---|---|
| Hosting | Local now, structured so a Databricks App port is a config change |
| State | Persistent — publish counts, gate decisions, backlog status survive across runs |
| UI role | Operator console, not a chat: Run Cycle, dashboard, gate queue, artifact viewer, progress pane |
| Bug scope | Fix the `read_artifact` path bug (blocking). Leave the `os_env` discrepancy alone |
| Ceiling | Derive "shipped today" from disk receipts; never render it as policy state |

---

# Part 0 — Launching the factory

**The console is the entry point.** One command starts everything; you never bring up a
server by hand, and you never remember a `PYTHONPATH=` incantation. This replaces the
`PYTHONPATH=$(pwd) omnigent run examples/content_factory/ --server local --no-session`
recipe in CLAUDE.md, which is both fiddly and (per Part 2) the wrong runtime.

```bash
./examples/content_factory/console/factory up
```

That's it. Run it **from anywhere** — the script resolves the repo root from its own
location (`REPO=$(cd "$(dirname "$0")/../../.." && pwd)`) and `cd`s there, because the tools
resolve content paths from the process cwd. A repo-root `make console` alias wraps the same
script for muscle memory.

It prints one block and opens your browser:

```
  Content Factory console
    console    http://127.0.0.1:8501
    server     http://127.0.0.1:7700   (pid 48213)
    host       online · claude-sdk     (pid 48227)
    session    conv_8f3a1c… (reattached · 1 approved slug in gate memory)
    content    examples/content_factory  ·  7 backlog entries, 2 published
    logs       .omnigent_console/logs/{server,host,console}.log
    stop       ./examples/content_factory/console/factory down
```

## What `factory up` does, in order

Every step is idempotent — running `up` twice is safe and is the normal way to recover.

| # | Step | Detail |
|---|---|---|
| 1 | **Preconditions** | `omnigent` on PATH; Python ≥3.10; `streamlit` importable. A missing dep prints the exact install line (`uv pip install -e '.[console]'`) and exits non-zero — never a traceback. |
| 2 | **Env** | Exports `PYTHONPATH=$REPO` (so `examples.content_factory.policies.publish_gate` resolves), `CONTENT_FACTORY_ROOT`, and `OMNIGENT_RUNNER_ENV_PASSTHROUGH=CONTENT_FACTORY_ROOT`. Deliberately does **not** set `OMNIGENT_AUTH_*` — see Part 2. |
| 3 | **State dir** | `mkdir -p .omnigent_console/{logs}`. At the repo root, never under the agent dir, because `materialize_bundle` copytrees the whole agent directory into the bundle. |
| 4 | **Port probe** | If `:7700` is taken, `GET /v1/info` + `/v1/agents`. Ours (serves `content_factory`) → reuse it, skip to 7. Someone else's → exit with the conflict named and `FACTORY_PORT=7701 factory up` suggested. Never silently adopt a foreign server. |
| 5 | **Server** | `nohup omnigent server --host 127.0.0.1 --port $PORT --database-uri sqlite:///$STATE/console.db --artifact-location $STATE/artifacts --agent examples/content_factory/`, pid to `$STATE/server.pid`. Polls `/v1/info` for 30s; on timeout, tails `server.log` and exits. |
| 6 | **Host (runner)** | `omnigent host --background --non-interactive --no-open --server http://127.0.0.1:$PORT`, then polls `/v1/hosts` until one is online with `claude-sdk` launchable. |
| 7 | **Session** | Reattach by label `console=content_factory`, else create with `workspace=$REPO`. Gate memory survives because it is persisted in `console.db`. |
| 8 | **Console** | `streamlit run …/console/app.py --server.port 8501 --server.headless true`, pid to `$STATE/console.pid`, then open the browser. |

## What `console.db` holds

`--database-uri sqlite:///$STATE/console.db` points the Omnigent server at its own store.
Because `--conversation-database-uri` is left unset, it runs in **single-DB mode** —
`conv_uri = conversation_storage_location or storage_location`
(`stores/conversation_store/sqlalchemy_store.py:1071`) — so conversation tables land in the
same file rather than a second one.

Four things in it are load-bearing for the console:

| Table / column | Why the console needs it |
|---|---|
| `omnigent_conversation_metadata.session_state` (`db_models.py:783`) | **`publish_gate`'s memory** — `_publish_gate_approved_slugs`, `_publish_gate_cycle_slugs`, `_publish_gate_ship_progress`. This is the single reason persistence works at all. |
| `conversations` + `conversation_labels` | the session row and the `console=content_factory` label the console reattaches by on restart |
| `conversation_items` | the transcript the Run-progress pane reads via `GET /v1/sessions/{id}/items` |
| `agents` | the `content_factory` row written at startup by `_preregister_agent`, which `resolve_agent("content_factory")` then looks up |

Also in there, and useful: `hosts` (runner registration), `user_daily_cost` (so the
`user_daily_cost_budget` policy's $25/day accounting survives a restart rather than resetting
to zero), `scheduled_tasks` (the daily `FREQ=DAILY;BYHOUR=9` schedule the supervisor prompt
mandates), plus `session_permissions`, `policies` and `files`.
`omnigent_conversation_metadata.pending_elicitation_count` (`:803`) is only the sidebar badge
integer — never the elicitation payload.

**What it deliberately does not hold: the factory's content.** `backlog.md` and everything
under `artifacts/` stay on disk in `examples/content_factory/`. `console.db` holds
conversation and policy state only. That split is why the dashboard renders with the backend
down, and why deleting `.omnigent_console/` is a clean reset of gate memory and transcript
that cannot touch a single draft.

**Why a dedicated file rather than the default.** The default is a machine-global
`<data-dir>/chat.db` that `omnigent run` also uses. Passing an explicit `--database-uri`
(together with `--port`) makes `_is_canonical_local_server` False (`cli.py:4932-4938`), so the
console's server is neither hijacked by a stray `omnigent run` nor sharing one SQLite file
with it — the latter being a real `database is locked` risk, since read-modify-write paths
take `BEGIN IMMEDIATE` on SQLite.
## The cold-start screen — the console starts the backend too

You may open the console with nothing running: after a reboot, after `factory down`, or
because you started Streamlit yourself. The console must still be useful, so it is:

![cold start](mockups/content_factory_console_coldstart.png)

Two things this screen settles:

- **The dashboard works with the backend down.** It reads `backlog.md` and `artifacts/`
  straight off disk, so backlog state, artifact coverage and published counts are all there
  at a glance with no server at all. Only the gate queue and run progress need the API, and
  they degrade to one explanatory panel each rather than a stack of connection errors.
- **"Start backend" is a button.** It shells out to `factory up --backend-only`, streaming
  progress into the page. The card names the three things it will start and why, so the
  mechanism stays legible rather than magic.

**This is the one place Streamlit spawns a process, and the exception is deliberate.** My
earlier draft said "connect-only" and that was too strict to match the goal. The distinction
that matters is *user-initiated* versus *script-body*: Streamlit re-executes top-to-bottom
on every interaction and a second browser tab is a second script run, so spawning from the
script body gives double-spawns and orphans. A button press is neither. It is guarded by:

- an `flock` on `$STATE/factory.lock`, so two tabs pressing it race safely
- the same idempotent `up` path, so a second press reuses a healthy server
- the port probe in step 4, so it can never adopt a foreign server

## The rest of the surface

```bash
factory up              # start everything, open the console   ← the one you use
factory up --backend-only   # server + host, no Streamlit (what the button calls)
factory down            # stop console, host, server; refuses if a gate is pending
factory down --force    # stop anyway (abandons that gate unapproved — see below)
factory status          # the four preflight checks, exit 0 only if all pass
factory logs -f server  # tail server | host | console
factory restart-backend # down + up for the backend only, keeping the console open
```

`factory down` **refuses while a gate is pending**, and this is a correctness guard, not
politeness. The pending-elicitation payload index is in-memory only
(`runtime/pending_elicitations.py`) and the parked Future lives on the runner, so stopping
the backend loses the card. Nothing is silently approved — the write is withheld until an
approval arrives — but the cycle is interrupted mid-gate and has to be resumed. See
*Interrupted gates* below for what is persisted and how resuming works. The console greys
out its own restart affordance for the same reason.

## The developer loop

Two different reload stories, and knowing which is which saves real confusion:

| You edited | What to do | Why |
|---|---|---|
| `console/*.py` (UI code) | nothing — save and the page reloads | Streamlit watches the script tree |
| `content_store.py`, `tools/python/*.py` | nothing for the next tool call | the runner spawns a fresh subprocess per invocation |
| `config.yaml`, a prompt, `policies/publish_gate.py` | `factory restart-backend` | `_preregister_agent` runs **only at server startup** (`cli.py:1631`) |

Because that last case is easy to forget, the console compares the agent bundle's mtimes
against the server's start time and shows a banner — *"config.yaml changed on disk since the
server started; restart the backend to pick it up"* — with the restart button inline
(disabled while a gate is pending).

Everything the backend writes is under `.omnigent_console/` (gitignored): `console.db`,
`artifacts/`, `session.json`, `logs/`, pidfiles. Deleting that directory is a full reset —
it discards gate memory and the transcript, but never touches `backlog.md` or `artifacts/`,
which are the factory's real output.

## Interrupted gates: restore the knowledge, re-raise the gate

A gate can be open when the backend goes down — a crash, a `down --force`, a laptop sleep.
The useful thing to carry across the restart is *that you were mid-approval and on which
slug*, not the card itself.

**Why not persist and restore the card.** The pending index is in-memory by design, not by
omission. From `runtime/pending_elicitations.py`:

> The index is the *sidebar's* view of pending state — it lives alongside the underlying
> parked awaiter (a runner-side Future or a server-side `_harness_elicitation_registry`
> Future) and **shares its lifecycle**: when the Omnigent process dies, both the index and
> every parked awaiter die together, so the index cannot diverge from the underlying state
> into "phantom" pending rows.

The registry holds `asyncio.Future` objects (`server/_elicitation_registry.py:21`), which are
process-local, and nothing in the tree rehydrates them. Only the *count* is persisted, via
`set_count_persist_hook`, so replicas holding the live tunnel show the right badge. A restored
card would therefore be unanswerable: Approve would try to complete a Future that no longer
exists, while the tool it guarded never ran. That is the phantom row the design prevents, and
re-adding it would mean a UI that reports an approval that did not happen.

**Two facts make the alternative safe.** A lost park times out stamping
`reason: "unanswered"` (`runner/pending_approvals.py:369`) — fail-closed, a deny, never an
approve. And `PolicyEngine.apply_state_updates` withholds every write until
`approved=True` (`engine.py:539-571`), so an interrupted gate commits **nothing partial**:
`_publish_gate_approved_slugs` is untouched, the ceiling is untouched, ship progress is
untouched. The factory's gate memory cannot be corrupted by a lost card — the approval simply
did not happen.

**So: persist a receipt, re-raise the gate.**

1. **On shutdown** (and on startup, if the process died without one), write
   `.omnigent_console/interrupted_gate.json` — `{slug, gate, tool, reason, stopped_at}`. Cheap,
   and the elicitation id goes in for the log only, never to be resolved against.
2. **On startup**, render it as a **banner, not a card** — visually distinct, with no
   Approve/Reject, stating plainly that it was *not* approved:

   > ⓘ A **GATE 1** approval for `contextual-policies` was open when the backend stopped at
   > 14:62 UTC. It was **not** approved, and nothing was written. &nbsp; **[ Resume cycle ]**

3. **Resume posts an ordinary message** to the reattached session — "continue the cycle for
   `contextual-policies`". The supervisor re-reads disk state, re-attempts the guarded call,
   `publish_gate` re-evaluates deterministically, and you get a **fresh elicitation with a
   live awaiter**. A real gate, not a restored one.

This is strictly better than restoring the card: you lose nothing that mattered (everything
the cycle had already earned is in `console.db`), you re-approve one gate instead of
re-running a cycle, and the button you click is always wired to something real.

**Corollary for the launcher.** `restart-backend` must stop the **host as well as the
server**, never the server alone. A runner that survives its server stays parked for up to
`ask_timeout` (86,400s default) with no process able to answer it — the one path that really
does end in a silent auto-deny. Stopping both means the park dies with them and the receipt
takes over. Both `down` and `restart-backend` still refuse while a gate is pending unless
forced.

> **To verify in step B:** whether a runner survives its server's restart at all, or exits
> with the broken tunnel. If it exits cleanly, the orphaned-park risk is theoretical and the
> receipt is purely a convenience; if it survives, stopping the host is load-bearing. Either
> way the design above holds — this only changes how severe the `--force` warning needs to be.
## When it goes wrong

| Symptom | Cause | Fix |
|---|---|---|
| `port 7700 in use by another server` | a non-factory Omnigent server, or a stale one | `factory status`; then `FACTORY_PORT=7701 factory up` |
| server exits immediately, log says `ModuleNotFoundError: No module named 'examples'` | `PYTHONPATH` lost | `factory up` sets it; this means the server was started by hand |
| host never comes online | daemon bound to a different server | `omnigent host stop`, then `factory up` |
| tools write to the wrong tree / read a stale `backlog.md` | session `workspace` wrong, or tools resolving from an agent-cache copy | `factory status` prints the session workspace; it must be the repo root |
| `Run Cycle` greyed out | a gate is pending, or a cycle is in flight | answer the gate; the button re-enables |
| gate card vanished and the turn denied | the server was restarted with a gate open | avoid `down --force` while a gate is pending |
---

# Part 1 — What you'll be looking at and clicking

## The screen

![content_factory operator console](mockups/content_factory_console.png)

*Rendered mockup — [`mockups/content_factory_console.html`](mockups/content_factory_console.html),
styled to Streamlit's default light theme and populated with the factory's real state on
2026-12-07: the seven live `backlog.md` entries and the actual 12,627-byte
`artifacts/drafts/contextual-policies.md` in the gate-1 preview. Open the HTML in a browser
to inspect it; regenerate the PNG with the command in `mockups/README.md`.*

Three things the mockup settles that a wireframe leaves vague:

- **The gate card is the visual centre** — amber left border, the draft in a bordered pane
  that fades out at the clip, Approve in primary red, auto-deny countdown pushed right. It
  demands attention without reading as an alarm.
- **The metrics are self-qualifying.** "Shipped today" carries *from disk receipts* and
  "Daily ceiling" carries *configured, not live policy state* as permanent subtitles, so
  neither can be misread as the policy's own counter — the same rule the supervisor prompt
  holds itself to.
- **Every panel declares its provenance** (`⟳ 5s · from disk` vs `⟳ 2s · from server`), so
  it is always clear which panel reads files and which polls the API.

The original wireframe, kept for text-only views:

```
┌─ Content Factory ─────────────────────────────────── [Run Cycle] ─┐
│ ● server ● agent ● host ● session          (preflight, 4 lights)  │
├───────────────────────────────────────────────────────────────────┤
│ DASHBOARD                                      refresh 5s        │
│  slug                      status     artifacts        last ship │
│  build-content-factories   PUBLISHED  o d s p ✓        Nov 28    │
│  mlflow-auto-issue-detect  PUBLISHED  o d s p ✓        Dec 4     │
│  contextual-policies       DRAFTED    o d              —         │
│  stateful-risk-scoring     READY      —                —         │
│  Shipped today (receipts): 0   ·   Daily ceiling (config): 5     │
├───────────────────────────────────────────────────────────────────┤
│ GATES AWAITING YOU (1)                          refresh 2s       │
│  ⚠ GATE 1 · update_backlog → APPROVED · contextual-policies      │
│    publish_gate: human approval required before APPROVED…        │
│    ┌ artifacts/drafts/contextual-policies.md ──────────┐         │
│    │ # Contextual policies that travel with the data   │         │
│    │ Policies in Omnigent are not a firewall…          │  (full  │
│    │ …                                                 │  text,  │
│    └───────────────────────────────────────────────────┘ scroll) │
│    waiting 4m (auto-denies in 23h 56m)                           │
│    [ Approve ]   [ Reject ]   [ open draft in editor ]           │
├───────────────────────────────────────────────────────────────────┤
│ RUN PROGRESS                                    refresh 3s       │
│  ✓ read_backlog → contextual-policies                            │
│  ✓ save_artifact(outline)                                        │
│  ✓ sys_session_send → blog_writer                                │
│  ✓ save_artifact(draft)                                          │
│  ⏸ update_backlog(APPROVED) — waiting on GATE 1                   │
└───────────────────────────────────────────────────────────────────┘
```

Four panels: **preflight lights**, **dashboard** (from disk), **gate queue** (from the
server), **run progress** (from the server). One button. The artifact viewer opens in an
`st.dialog`.

## How one cycle actually flows

This is the whole mechanism, end to end. Every arrow is a plain HTTP call.

| # | You do | Streamlit does | Omnigent does |
|---|---|---|---|
| 1 | click **Run Cycle** | `POST /v1/sessions/{id}/events` `{"type":"message","data":{"role":"user","content":[{"type":"input_text","text":"Run one factory cycle. [cycle-token: a3f…]"}]}}` | returns `202 {"queued":true}`; runner picks up the turn |
| 2 | — | progress fragment polls `GET /v1/sessions/{id}/items?order=desc&limit=40` every 3s | supervisor calls `read_backlog`, `save_artifact`, delegates to `blog_writer`, `editor` |
| 3 | — | gate fragment polls `GET /v1/sessions/{id}?include_items=false` every 2s | `publish_gate` returns ASK on `update_backlog(APPROVED)`; the turn **parks** |
| 4 | see the card | snapshot now has `pending_elicitations[0]`; Streamlit pulls the slug out of `content_preview`, reads `artifacts/drafts/<slug>.md` off disk, renders it | nothing — waiting on you |
| 5 | edit the draft in your editor if you want | next poll re-reads the file, so the preview updates live | nothing |
| 6 | click **Approve** | `POST /v1/sessions/{id}/elicitations/{eid}/resolve` `{"action":"accept"}` | the parked call resumes; `publish_gate` commits `_publish_gate_approved_slugs` |
| 7 | — | polling continues | supervisor re-reads the draft, delegates to `social_writer`, stages social copy |
| 8 | approve gates 2 and 3 the same way | same two calls | `publish_content` + `post_social` run; `update_backlog(PUBLISHED)` passes R4 |
| 9 | see the row flip | dashboard fragment re-reads `backlog.md` and `artifacts/` | — |

Clicking Approve is one POST. Nothing is held open, nothing is streamed, and the turn
resumes on the server side. That's why this works from Streamlit at all.

## The code that does it

The entire driving surface is four calls. `console/omni.py`:

```python
class Omni:                                     # thin sync wrapper over httpx.Client
    def send(self, sid, text):                  # start/continue a cycle
        return self._post(f"/v1/sessions/{sid}/events", json={
            "type": "message",
            "data": {"role": "user",
                     "content": [{"type": "input_text", "text": text}]}})

    def snapshot(self, sid):                    # gates + status
        return self._get(f"/v1/sessions/{sid}", params={"include_items": False})

    def items(self, sid, limit=40):             # run progress
        return self._get(f"/v1/sessions/{sid}/items",
                         params={"order": "desc", "limit": limit})

    def resolve(self, sid, eid, action):        # approve / reject
        return self._post(f"/v1/sessions/{sid}/elicitations/{eid}/resolve",
                          json={"action": action})      # "accept" | "decline"
```

`console/app.py` — the Run button and the three auto-refreshing panels:

```python
rt = get_runtime()            # @st.cache_resource: httpx client, agent_id, session_id, lock

if st.button("Run Cycle", disabled=not rt.can_start()):
    with rt.lock:
        if rt.in_flight and rt.in_flight.age() < 900:
            st.warning("A cycle is already running.")
        else:
            token = uuid4().hex
            rt.in_flight = InFlight(token)
            rt.omni.send(rt.session_id, f"Run one factory cycle. [cycle-token: {token}]")

@st.fragment(run_every="5s")
def dashboard():
    snap = content_store.dashboard_snapshot(CONTENT_ROOT)      # pure disk read
    st.dataframe(to_rows(snap))
    st.caption(f"Shipped today (receipts): {len(content_store.shipped_today(CONTENT_ROOT))}"
               f"  ·  Daily ceiling (config): {snap.get('article_ceiling')}")

@st.fragment(run_every="2s")
def gate_queue():
    for e in rt.omni.snapshot(rt.session_id).get("pending_elicitations", []):
        card = gates.to_card(e, CONTENT_ROOT)     # slug, reason, draft text, age
        with st.container(border=True):
            st.markdown(f"**{card.title}** · `{card.slug or '—'}`")
            st.caption(card.reason)
            if card.draft_text:
                st.text_area("draft", card.draft_text, height=320, disabled=True)
            st.caption(card.age_note)             # "waiting 4m (auto-denies in 23h 56m)"
            a, r = st.columns(2)
            if a.button("Approve", key=f"a{card.eid}"):
                rt.omni.resolve(card.target_sid, card.eid, "accept"); st.rerun()
            if r.button("Reject", key=f"r{card.eid}"):
                rt.omni.resolve(card.target_sid, card.eid, "decline"); st.rerun()

@st.fragment(run_every="3s")
def progress():
    for row in progress_rows(rt.omni.items(rt.session_id)):   # reversed to chronological
        st.markdown(f"{row.mark} `{row.tool}` {row.detail}")
```

`console/gates.py` — turning a raw elicitation into a card with a real draft preview:

```python
def to_card(ev, root):
    p = ev.get("params", ev)
    slug = _slug_from_preview(p.get("content_preview")) or _slug_from_reason(p.get("message"))
    draft = None
    if slug:
        path = content_store.artifact_path(root, "draft", slug)   # artifacts/drafts/<slug>.md
        if path.is_file():
            draft = path.read_text()
    return GateCard(eid=ev["elicitation_id"], slug=slug, draft_text=draft,
                    reason=p.get("message", ""), title=_title_for(p),
                    target_sid=p.get("target_session_id") or SESSION_ID, ...)

def _slug_from_preview(preview):      # content_preview is json.dumps(tool_arguments)[:1024]
    try:    return json.loads(preview).get("slug")
    except Exception: return None
```

That's it. The rest of the plan is the plumbing needed to make those four calls reach an
Omnigent server that will actually run this agent — which turns out to be the hard part.

---

# Part 2 — Why the plumbing is non-obvious

content_factory uses a custom policy and six auto-discovered `tools/python/*.py` files.
Discovered tools default to `ToolRuntime.SERVER` (`omnigent/spec/types.py:1187`). Every
*upload* path rejects that pairing:

- `POST /v1/sessions` multipart hard-codes `enforce_handler_allowlist=True`
  (`server/routes/sessions/routes_core.py:2184`)
- `_reject_uploaded_callable_tools` refuses any `SERVER`-runtime `.py` tool
  (`server/bundles.py:38-67`)

So `omnigent run --server local` cannot run this agent, and the host daemon's own server
spawn passes no `--agent` (`host/local_server.py:846-865`), so the daemon-managed server is
out too.

**The route that works — verified in source.** `omnigent server --agent <dir>` pre-registers
at startup via `_preregister_agent` (`cli.py:1631`), which calls `spec.load(bundle_dir)` with
the default `enforce_handler_allowlist=False` and never calls `validate_agent_bundle`. A
self-started server accepts the custom policy *and* the server-side tool files, against a
real database.

Three facts I verified myself, because the plan rests on them:

1. **Gate memory is durable.** `PolicyEngine.apply_state_updates` persists the session-state
   snapshot to the conversation store so it "survives across turns"
   (`runtime/policies/engine.py:539-554` → `ConversationStore.set_session_state`,
   `stores/conversation_store/__init__.py:1582`). So `_publish_gate_approved_slugs` and the
   ceiling live in the SQLite file you pass `--database-uri`. No new storage. Not readable
   over REST, which shapes the ceiling display.
2. **Tools run in the runner, not the server**, spawned with `cwd=str(workspace)`
   (`host/connect.py:2510`), inherited by the tool subprocess (`tools/local.py:278` passes no
   `cwd=`). So the session's **`workspace`** is what makes the tools' `os.getcwd()` paths
   resolve. Get this wrong and the tools silently read a frozen `backlog.md` from the agent
   cache.
3. **`lib/` is gitignored** (`.gitignore:17`), so the shared module cannot live there.

## Bootstrap — what `factory up` runs, and why each flag

Part 0 covers the operator experience; this is the justification for the commands it issues.
The launcher is a plain shell script so every step stays greppable and runnable by hand when
debugging.

```bash
REPO=/Users/jules/git-repos/omnigent_examples; STATE=$REPO/.omnigent_console; PORT=7700
cd "$REPO"
export PYTHONPATH="$REPO"                       # policy path starts at examples.
export CONTENT_FACTORY_ROOT="$REPO/examples/content_factory"
export OMNIGENT_RUNNER_ENV_PASSTHROUGH=CONTENT_FACTORY_ROOT
# deliberately NOT set: OMNIGENT_AUTH_ENABLED / OMNIGENT_AUTH_PROVIDER

nohup omnigent server --host 127.0.0.1 --port "$PORT" \
  --database-uri "sqlite:///$STATE/console.db" \
  --artifact-location "$STATE/artifacts" \
  --agent examples/content_factory/ >>"$STATE/logs/server.log" 2>&1 &
echo $! > "$STATE/server.pid"

omnigent host --background --non-interactive --no-open --server "http://127.0.0.1:$PORT"
```

- Explicit `--port`/`--database-uri` makes `_is_canonical_local_server` False
  (`cli.py:4932-4938`), so this server isn't hijacked by a stray `omnigent run`.
- **Not** `omnigent server --background`: `_run_background_server` (`cli.py:5405-5415`)
  discards every flag and calls `ensure_local_omnigent_server()` — no `--agent`.
- An explicit `--server` URL makes `host` connect to ours instead of spawning one (only
  `""`/`local` are local aliases, `cli.py:2641`).
- `CONTENT_FACTORY_ROOT` needs the passthrough var to survive the host→runner env allowlist
  (`host/connect.py:606-686`, `1036-1040`) — the real mechanism behind CLAUDE.md's "tool
  subprocesses don't inherit shell env vars".
- `.omnigent_console/` sits at the **repo root**: `materialize_bundle` copytrees the whole
  agent dir (`spec/__init__.py:125-127`), so anything inside it gets tarred into the bundle.
- Auth: loopback + no auth env vars ⇒ `OMNIGENT_LOCAL_SINGLE_USER=1`
  (`_apply_bind_auth_defaults`, `cli.py:1465-1524`) ⇒ header-mode fallback to the reserved
  `local` user. **No credentials.**

**Why a launcher script rather than spawning from the Streamlit script body.** Streamlit
re-executes top-to-bottom on every interaction, and a second browser tab is a second script
run, so a spawn in the script body yields double-spawns and orphans; `omnigent host` also
already owns a daemon registry and lifecycle flock worth not duplicating. The launcher owns
process lifecycle, and the console's "Start backend" button (Part 0) calls that same
launcher behind an `flock` — user-initiated, single-flight, idempotent. On Databricks Apps
the backend is a separate deployment and the button is simply hidden, so the UI code stays
unchanged.

## Session strategy: one long-lived session

Found by a durable label `{"console": "content_factory"}`, with
`.omnigent_console/session.json` as a cache only.

A session per cycle doesn't degrade the factory, it breaks it: gate 1 writes
`_publish_gate_approved_slugs`, then R6 DENIES the `social_writer` delegation and R1 DENIES
`post_social` for any slug not approved *in this session*
(`policies/publish_gate.py:452-463`, `617-630`). It's also the only shape where the ceiling
resets at the UTC day boundary as designed — `_publish_gate_cycle_slugs` ignores a stale date
rather than migrating it (`:234-247`).

Accepted cost: approved slugs never expire inside a session. R5 still ASKs for every new
`APPROVED` write and R2 for every shipping call, so the residual risk is re-shipping an
already-approved slug. Mitigation is an explicit **"Start a fresh session (clears gate
memory)"** button, never implicit.

Creation needs no `bind_runner` — the server launches the runner, and `post_event` relaunches
a dead one (`ensure_runner_connected`, `server/routes/_sessions/orchestration.py:6149-6180`):

```python
session = create_from_agent_id(agent.id, title="content_factory console",
                               labels={"console": "content_factory"},
                               host_id=host.host_id,
                               workspace=str(REPO_ROOT))   # becomes the runner cwd
```

## Polling, not SSE

`GET /v1/sessions/{id}/stream` has no replay and disconnects past 1024 queued events
(`runtime/session_stream.py:54`) — a gate raised before you subscribe is gone.
`pending_elicitations` exists in the snapshot precisely to fix that
(`server/schemas.py:2560-2568`). It's also the built-in web UI's own InboxPage pattern, and
it survives Streamlit's rerun model. A background SSE thread can't touch `st.*` without
`add_script_run_ctx` anyway — you'd buffer into a deque and still poll a fragment to render
it.

## State placement and the duplicate-click guard

`@st.cache_resource`: the `httpx.Client` and a `ConsoleRuntime` (`server_url`, `agent_id`,
`session_id`, `in_flight`, `threading.Lock`). `st.session_state`: UI only. Session identity
is factory state, not browser state — put it in `st.session_state` and two tabs create two
sessions, splitting `_publish_gate_approved_slugs` so one tab's approval makes the other's
`post_social` DENY. That's the worst failure mode here.

Run Cycle gets three guards: disabled unless idle with no pending gates; a uuid token held
under the lock; and that token echoed in the message text, so a slipped duplicate is visible
in the transcript instead of silently running two cycles against one slug.

---

# Part 3 — Files, build order, verification

## Module layout

```
examples/content_factory/
  content_store.py           # NEW — pure functions, explicit root
  console/
    app.py                   # the four panels above
    config.py  omni.py       # env config; the sync HTTP wrapper
    state.py   gates.py      # cache_resource singletons; elicitation -> GateCard
    progress.py dashboard.py artifacts.py
    bin/{up.sh,down.sh,status.sh}   README.md
  tests/test_content_store.py  tests/test_console_gates.py   # NEW
.omnigent_console/           # NEW, gitignored: console.db, artifacts/, session.json, logs/
```

`content_store.py` at the bundle root — **not** `lib/` (gitignored), **not** under
`tools/python/` (every `.py` there becomes a tool; one without `@tool` raises
`LocalToolLoadError`). Its data root comes from env/cwd, **never `__file__`**: in a runner
`__file__` points inside the extracted agent-cache copy with a frozen `backlog.md`.

Surface: `content_root()`, `backlog_path()`, `artifacts_root()`,
**`artifact_path(root, kind, slug, variant, utc_date)`**, `parse_backlog()`,
`dashboard_snapshot()`, `article_ceiling()`, `shipped_today()`. Lift `_parse_backlog`,
`_article_ceiling` (+ indent-walk helpers), `_existing_names` and `_dashboard_snapshot` from
`tools/python/read_backlog.py:187-233` verbatim, parameterised on `root`. `artifact_path` is
the payoff: `save_artifact` and `read_artifact` become two callers of one table and can't
disagree again.

Each tool's `_artifacts_path()` becomes a one-line delegate, so default cwd behaviour is
unchanged. Tools are imported via `spec_from_file_location` with `sys.path[0] =
omnigent/tools/`, so neither sibling nor relative imports resolve — use
`try: from examples.content_factory.content_store import …` with a
`sys.path.insert` fallback.

`omni.py` is a thin **sync** wrapper, not the SDK: the SDK is fully async, so `asyncio.run()`
per interaction closes the loop a cached `AsyncClient` was bound to; it pins
`omnigent==0.24.0.dev0` exactly; and its `sessions_chat` posts the multipart bundle route
that rejects this agent. Method names mirror the SDK's so a later swap is one file.

## Build order

**A. Visual mockups** ✅ **Done** — `docs/mockups/content_factory_console.{html,png}`
   (running state, Part 1) and `content_factory_console_coldstart.{html,png}` (backend down,
   Part 0), both populated with real backlog and draft content. No app code, no dependencies.
   Regenerate with the command in [`mockups/README.md`](mockups/README.md).

**B. The `factory` launcher** — `console/factory`, the `.omnigent_console/` state dir, and a
   repo-root `make console` alias. Build this *before* the UI: it is the entry point, it makes
   every later step testable by hand, and `factory status` is the diagnostic the remaining
   steps lean on. Verify: `factory up` from three different working directories; `factory
   status` green on all four checks; `factory up` twice is a no-op; `factory down` leaves no
   stray `omnigent` processes; a deliberately occupied port 7700 produces the conflict message
   instead of adopting the foreign server; and `factory down` refuses while a gate is pending.

0. **Fix `read_artifact.py` — BLOCKING.** ✅ **Done** — paths now mirror `save_artifact` via a
   single `_artifact_path()` table; social variant validated against `("x","linkedin")`;
   unknown `kind` rejected; not-found listing recurses into subdirectories. New
   `tests/test_read_artifact.py`: 12 pass, and 9 of them fail against the old tool, so the
   regression is pinned. Verified end-to-end against the real artifacts on disk (draft
   12,627 B, outline 3,674 B, social 647 B, dashboard 840 B).

   *Why it was blocking:* it built flat paths (`artifacts/<slug>-draft.md`) that never match
   `save_artifact`'s (`artifacts/drafts/<slug>.md`), so it worked only for
   `kind="dashboard"`. That broke the supervisor's step 9, which re-reads the signed draft
   *because you may have edited it at gate 1*. It returned "Artifact not found" — as a plain
   string, indistinguishable from content — and the supervisor fell back to its stale
   in-context copy, **silently discarding your edits.** Gate-1 editing is this console's
   headline feature.
1. **`content_store.py` + `tests/test_content_store.py`.** Keep a module-level
   `_article_ceiling()` delegate in `read_backlog.py` (`test_read_dashboard.py:61` pins it).
   Add `os.environ.pop("CONTENT_FACTORY_ROOT", None)` to the temp-tree helpers in
   `test_read_dashboard.py` and `test_save_artifact.py`.
2. **Retarget the six tools onto `content_store`.** Verify `pytest`, then a real
   `--no-session` run asking for a dashboard and `read_artifact(kind="draft")`.
3. **Harden the launcher against a live backend** (step B's script, now exercised). Verify
   by curl: `/v1/info`; `/v1/agents` lists `content_factory`; `/v1/hosts` shows one online
   non-sandbox host with `claude-sdk` launchable. Also settles the one open question —
   whether `omnigent host` against a loopback URL prompts for sign-in (it shouldn't; the
   Databricks-auth check only matches the `/api/2.0/omnigent` path).
4. **`omni.py` + `python -m console.smoke`.** A plain CLI that creates-or-reattaches the
   session, posts "Say hello", polls items. **Proves the whole
   session/runner/workspace/cwd story before any UI exists** — highest risk, isolated.
5. **`app.py`: preflight + dashboard fragment + the cold-start card** (disk only, no
   session). Verify the table matches `read_backlog(include_artifacts=True)`, and that with
   the backend stopped the page still renders the dashboard and offers "Start backend" —
   which must bring the backend up and reconnect without a manual browser reload.
6. **Run Cycle + progress fragment + the three guards.** Verify a cycle starts, tool calls
   appear, a second click is refused.
7. **Gate queue + draft preview + Approve/Reject.** Render *any* pending elicitation —
   `user_daily_cost_budget` ($5.50+) and `sys_scheduled_task_create` also ASK — decorating
   the three content gates. Verify a full three-gate cycle, and that Reject leaves the entry
   `DRAFTED` with `_publish_gate_approved_slugs` untouched (observable as a later R6 DENY).
8. **Artifact viewer**, every kind including `cycles/<date>-cycle.md`.
9. **Shipped-today panel.**
10. **`pyproject.toml`:** optional group `console = ["streamlit>=1.37", "httpx>=0.27"]`.
    `>=1.37` is the floor for `st.fragment(run_every=)`; `pandas` is already there.
11. **Docs:** a `console/README.md`, and replace CLAUDE.md's content_factory run recipe with
    `factory up` — the `--server local --no-session` line should stop being the documented
    way to run this example, since it cannot exercise the gates.

## The "shipped today" figure

`shipped_today(root, utc_date)` reads `artifacts/published/<slug>/posted-<channel>.json` and
keeps entries whose `utc_timestamp` date is today — written by `post_social.py`, the only
trustworthy clock on disk. Two traps: an existing `published/<slug>/` directory means nothing
(`published/contextual-policies/` is empty right now) so key on *files*; and mtimes aren't
publish times (`publish_content` uses `shutil.copyfile`, and
`build-content-factories.md`'s mtime is *later* than its own `posted-linkedin.json`).

Show two separate facts, never a fraction — the supervisor prompt forbids itself the
fraction and the console must obey the same rule. Honest gap: R3 counts a slug on the first
successful guarded call, so a `publish_content` with no `post_social` consumes a slot leaving
no receipt. Cheap additive fix: have `publish_content` also write
`published/<slug>/published.json` with a UTC timestamp.

Rejected: reading the server's SQLite for `session_state` — couples the console to
`omnigent.db.db_models`, races the writer, and dies on the Apps port.

## Out of scope

The `os_env` discrepancy: `tests/test_self_edit_guard.py:347-354` asserts no agent declares
top-level `os_env`, but `agents/blog_writer/config.yaml:87-91` and
`agents/editor/config.yaml:87-91` both do, contradicting their own comments, the root
`config.yaml`, R4's docstring, and CLAUDE.md. Real finding, but nothing the console depends
on. Decide separately.

## Verification

- **Unit:** `pytest examples/content_factory/tests/` after steps 0–2. `test_content_store.py`
  covers `artifact_path` for every kind plus the regression pinning `read_artifact` and
  `save_artifact` to the same paths. `test_console_gates.py` covers slug extraction from both
  `content_preview` JSON and reason prose, no server needed.
- **Bootstrap:** `bin/status.sh` green on all four preflight lights.
- **Headless end-to-end (step 4):** `python -m console.smoke` returns a transcript.
- **Full run:** drive one cycle through all three gates in the UI; `backlog.md` reaches
  `PUBLISHED`, `artifacts/published/<slug>/` fills, dashboard reflects it.
- **Persistence (the headline claim):** approve gate 1, `down.sh`, `up.sh`, reattach by
  label, continue the cycle — `post_social` must be **ASKed, not DENIED**, proving
  `_publish_gate_approved_slugs` survived a server restart.
- **Ceiling:** shipped-today matches the `posted-*.json` on disk.

**Never restart the backend with a gate open**, and always stop the host alongside the
server. The elicitation payload index is in-memory only
(`runtime/pending_elicitations.py`) and the parked Future lives on the runner. Stopping both
kills the park with them: the gate is simply abandoned unapproved, which is safe because
writes are withheld until approval. Stopping the *server alone* is the dangerous case — a
surviving runner stays parked for up to `ask_timeout` (86,400s) with no process able to
answer it, expiring into a silent **auto-deny**. The console refuses any restart affordance
while `pending_elicitations` is non-empty; recovery is the receipt-and-resume flow in
*Interrupted gates* (Part 0).

**Editing `config.yaml`, a prompt, a policy or a tool needs a server restart** —
`_preregister_agent` runs only at startup.

## Keeping the Databricks App port cheap

Connect-only Streamlit (URL + token from env). All server I/O behind `omni.py`, with a
`CONSOLE_SERVER_TOKEN` → `Authorization: Bearer` hook added now and exercised as a no-op
locally. All content access behind `content_store(root)` — UC Volumes are POSIX-visible, so
the port is often just a different `CONTENT_FACTORY_ROOT`. Session identity via the durable
label, so the hosted port needs no storage. No SSE, no `ui.open_file`, no direct DB reads —
all single-replica or ephemeral-container hazards. Agent registration stays operator-side
(`--agent` locally ↔ `OMNIGENT_BUILTIN_AGENT_DIRS` hosted; that path names agents by
**directory** name). Never add `os_env` to the supervisor to read files through the session
filesystem API — that reopens the self-edit hole this example exists to close.

### Hosting constraints carried over from the previous plan

These three took real work to establish and are still true, so they survive the rewrite.

- **Managed "Omnigent on Databricks" (Beta) cannot host this.** Its README states it does not
  support custom YAML policies, and `publish_gate` is exactly that. A self-managed
  `deploy/databricks/` deployment would be required. (Note `deploy/databricks/` does not
  exist in this repo.)
- **`host_type: "managed"` treats `workspace` as a git URL** to clone into the Sandbox
  (`schemas.py:1689-1702`) — which is how the policy module becomes importable on the runner
  without a custom image. Relevant if the hosted port ever uses a managed host rather than a
  connected one.
- **No CORS middleware exists in Omnigent**, so any separate web frontend must proxy
  server-side rather than calling it from the browser. This plan already satisfies that by
  construction: Streamlit's Python process is the only HTTP client, so the browser never
  talks to Omnigent directly.
