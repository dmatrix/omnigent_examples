# The content factory operator console

A Streamlit front end that **drives** the factory: start runs, watch the
dashboard, and answer approval gates with the artifact in front of you, instead
of typing into a chat REPL and reading a Markdown table.

```bash
uv pip install -e '.[console]'          # streamlit + httpx, once
./examples/content_factory/console/factory up
```

Run `factory` from anywhere. It resolves the repo root from its own location and
`cd`s there, because the factory's tools resolve content paths from the process
working directory.

Full design note, with every decision justified against framework source:
[`docs/content_factory_console.md`](../../../docs/content_factory_console.md).
Operator-facing documentation lives in the example's
[README](../README.md#the-operator-console).

---

## The launcher

| command | what it does |
|---|---|
| `factory up` | start backend + console, open the browser |
| `factory up --backend-only` | server + host only; what the cold-start button calls |
| `factory down` | stop everything; **refuses while a gate is pending** |
| `factory status` | the four preflight checks; exit 0 only if all pass |
| `factory logs [-f] server\|host\|console` | tail one log |
| `factory restart-backend` | bounce server **and** host, keeping the console up |
| `factory restart-ui` | bounce only Streamlit |

Every step of `up` is idempotent, so running it twice is safe and is the normal
way to recover. It is a plain shell script on purpose: every step stays
greppable and runnable by hand when debugging, and `factory status` has to work
before the console's own dependencies are installed.

`factory down` and `restart-backend` refuse while a gate is pending, and both
stop the **host as well as the server**. A runner that outlives its server stays
parked with no process able to answer it, which is the one path that ends in a
silent auto-deny.

## Why it starts its own server

Discovered tools in `tools/python/` default to a server runtime, and every
*upload* path rejects that pairing: the multipart session route enforces the
policy-handler allowlist, and a separate check refuses any server-runtime `.py`
tool file. So `omnigent run --server local` cannot run this agent persistently,
and the host daemon's own server spawn passes no `--agent`.

`omnigent server --agent <dir>` pre-registers the bundle at startup without the
allowlist check. That is the only route that accepts the custom policy *and* the
server-side tool files, and it is the only one with a real database, which is
what makes the gates demonstrable: `publish_gate` keeps its approval records in
`session_state`, and the server persists that.

| flag / variable | why it is load-bearing |
|---|---|
| `--agent examples/content_factory/` | startup pre-registration, the only accepting path |
| `--database-uri sqlite:///$STATE/console.db` | its own store, so a stray `omnigent run` cannot hijack it or lock the same file |
| `PYTHONPATH=$REPO` | the server resolves `examples.content_factory.policies.publish_gate` from `sys.path` at startup |
| `CONTENT_FACTORY_ROOT` + `OMNIGENT_RUNNER_ENV_PASSTHROUGH` | without the passthrough the host to runner env allowlist drops it |
| session `workspace` = repo root | tools run in the runner with the workspace as cwd; get it wrong and they read a frozen `backlog.md` from the agent cache |
| no `OMNIGENT_AUTH_*` | a loopback bind with neither set runs single-user, so there are no credentials to manage |

## State

Everything the backend writes lives in `.omnigent_console/` at the **repo root**,
gitignored: `console.db`, `artifacts/`, `logs/`, pidfiles, `sessions.json`.

It sits at the repo root rather than inside the agent directory because the
bundle materialiser copies the whole agent tree, so state written inside it would
be tarred into every bundle and churn its hash.

Deleting that directory is a full reset of gate memory and transcript. It cannot
touch `backlog.md` or `artifacts/`, which are the factory's real output.

## Modules

| file | role |
|---|---|
| `factory` | the launcher (bash) |
| `app.py` | the four panels, the Run control, the gate cards |
| `config.py` | every setting, resolved from the environment |
| `omni.py` | thin **sync** `httpx` wrapper; the only seam to the server |
| `state.py` | process-wide runtime: client, sessions, in-flight cycles, scheduler |
| `registry.py` | slug to session map plus the queue; a cache, not the truth |
| `cycle.py` | which slug to run, where it resumes, what to tell the supervisor |
| `gates.py` | raw elicitation to reviewable `GateCard` |
| `dashboard.py` | the disk-derived panel data |
| `progress.py` | transcript tail to run-progress rows |
| `belt.py` | the animated conveyor belt and cog, as inline SVG |
| `preview.py` | render the belt to a standalone HTML page (dev aid) |
| `smoke.py` | headless end-to-end check of session, runner, workspace and cwd |

Two rules hold this together. All content access goes through
`content_store.py` at the bundle root, so the console and the factory's own
tools cannot disagree about what is on disk. All server access goes through
`omni.py`, so a hosted deployment changes one file.

`omni.py` is deliberately synchronous rather than the official SDK: the SDK is
fully async, so every call from Streamlit's script thread would need
`asyncio.run()`, which closes the loop a cached client was bound to; it pins an
exact `omnigent` version; and its chat helper posts the multipart bundle route
that rejects this agent. Method names mirror the SDK's, so swapping it in later
is a one-file change.

## Configuration

| variable | default | meaning |
|---|---|---|
| `FACTORY_PORT` / `FACTORY_UI_PORT` | `7700` / `8501` | server and Streamlit ports |
| `FACTORY_SERVER_URL` | `http://127.0.0.1:$PORT` | connect to an existing server instead |
| `FACTORY_PYTHON` | repo `.venv`, else `python3` | interpreter used for Streamlit |
| `CONTENT_FACTORY_ROOT` | the bundle directory | which tree is the factory |
| `FACTORY_STATE_DIR` | `$REPO/.omnigent_console` | database, artifacts, logs, registry |
| `FACTORY_MAX_PARALLEL` | `3` | slugs running **concurrently** |
| `FACTORY_MAX_ARTICLES_PER_DAY` | `5` | distinct articles that may **ship** in a UTC day |
| `FACTORY_ALLOW_BACKEND_START` | `1` | whether the UI may start the backend itself |
| `CONSOLE_SERVER_TOKEN` | empty | `Authorization: Bearer` for a server that wants one |
| `FACTORY_GATES_INTERVAL` / `_PROGRESS_` / `_DASHBOARD_` | `2s` / `3s` / `5s` | panel refresh rates |

`FACTORY_MAX_PARALLEL` and `FACTORY_MAX_ARTICLES_PER_DAY` are different numbers
counting different things, and conflating them is the easiest mistake to make
here. The dispatcher's message always names whichever one stopped it.

## The developer loop

| you edited | what to do | why |
|---|---|---|
| `console/*.py` | nothing, save and the page reloads | Streamlit watches the script tree |
| `content_store.py`, `tools/python/*.py` | nothing, from the next tool call | the runner spawns a fresh subprocess per invocation |
| `config.yaml`, a prompt, `policies/publish_gate.py` | `factory restart-backend` | the agent is pre-registered **only at server startup** |

The console compares the bundle's mtimes against the server's start time and
shows a banner when that last case applies, with the restart button inline,
disabled while a gate is pending.

## Tests

```bash
pytest examples/content_factory/tests/ -k 'console or belt or content_store'
```

No server and no Streamlit: the console tests load their subjects by file path
and assert on pure transformations. The four that import `state.py`
(`test_console_session`, `_scheduler`, `_decline`, `_status`) pull in `omni.py`
and therefore `httpx`, so they need the `console` extra installed; the rest are
stdlib only.

## Troubleshooting

| symptom | cause | fix |
|---|---|---|
| `port 7700 in use by another server` | a non-factory Omnigent server, or a stale one | `factory status`, then `FACTORY_PORT=7701 factory up` |
| server exits, log says `No module named 'examples'` | `PYTHONPATH` lost | the server was started by hand; use `factory up` |
| host never comes online | daemon bound to a different server | `omnigent host stop`, then `factory up` |
| tools read a stale `backlog.md` | session `workspace` wrong | `factory status` prints it; it must be the repo root |
| a gate badge shows but no card renders | the backend restarted while a gate was open | the count is persisted, the parked awaiter is not. Use **Resume cycle** on the banner to re-raise it |
| turn dies with `3600s harness idle watchdog` | a gate sat unanswered for an hour | answer gates promptly; nothing was written, and a lost park fails closed as a deny |
