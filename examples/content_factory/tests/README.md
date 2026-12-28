# Tests

An executable spec for the parts of this example whose behaviour is too subtle to
verify by reading.

```bash
# from the repo root
pytest examples/content_factory/tests/

# or run any one directly
python examples/content_factory/tests/test_publish_gate.py
```

## The factory

| file | what it pins |
|---|---|
| `test_publish_gate.py` | every rule, over four differently-scoped pieces of session state |
| `test_social_gate.py` | gate 2b end to end: staging stays silent, posting is DENIED until the copy is signed |
| `test_save_artifact.py` | `cycle` appends; outline, draft, social and dashboard overwrite |
| `test_read_artifact.py` | **what `save_artifact` writes, `read_artifact` must find.** 9 of its 12 cases fail against the pre-`content_store` tool, so the regression stays pinned |
| `test_content_store.py` | the shared path table and backlog parser |
| `test_read_dashboard.py` | the disk-derived `read_backlog(include_artifacts=True)` dashboard mode |
| `test_social_copy_limits.py` | the X-thread length, which was once stated in two places that disagreed |
| `test_self_edit_guard.py` | no agent gets `sys_os_*`, the backstop denies writes and shell, and the Codex-bypass disclosure is still in both READMEs |

## The console

| file | what it pins |
|---|---|
| `test_console_cycle.py` | target selection and resume points |
| `test_console_registry.py` | the fleet and its two easily-confused caps |
| `test_console_scheduler.py` | fan-out dispatch inside the gates fragment's poll |
| `test_console_session.py` | which session the console attaches to |
| `test_console_gates.py` | elicitation to card, including the three ways the framework fills `content_preview` |
| `test_console_progress.py` | **a turn that died must leave a visible row** |
| `test_console_status.py` | the session-status vocabulary |
| `test_console_decline.py` | the reject, hand-edit, resume loop |
| `test_console_dashboard_filter.py` | the status filter, and why `PUBLISHED` is hidden by default |
| `test_belt.py` | the animated figures, asserted as strings with no browser |

## What they need

No server, no Streamlit, no network. The console tests load their subjects by
file path and assert on pure transformations.

Stdlib only, **except** the four that import `console/state.py`
(`test_console_session`, `_scheduler`, `_decline`, `_status`). Those pull in
`omni.py` and therefore `httpx`, so they fail at collection time without the
console extra:

```bash
uv pip install -e '.[console]'
```

The cases that execute the real `ToolManager` and the real policy skip when
Omnigent is not installed; the config and documentation invariants always run.

`tests/` is a sibling of `tools/`, not a child of `tools/python/`, so nothing
here is auto-discovered as an agent tool. **Keep it that way** -- a module placed
under `tools/python/` is imported at agent load time.
