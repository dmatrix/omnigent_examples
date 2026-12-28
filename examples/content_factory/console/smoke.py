"""Headless end-to-end check of the console's server plumbing.

No Streamlit. This exists to prove the hardest part of the design -- session,
runner, workspace and cwd all lining up -- *before* any UI is involved, so a
failure here is unambiguous rather than hidden behind a rerun.

    ./examples/content_factory/console/factory up --backend-only
    ./.venv/bin/python examples/content_factory/console/smoke.py

With ``--send`` it posts a real message and polls for the reply, which exercises
the runner (and therefore the tools' working directory). Without it, the script
only reads, so it is safe to run against a live console session.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_FACTORY = _HERE.parent
for _p in (str(_HERE), str(_FACTORY)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config  # noqa: E402
import content_store as cs  # noqa: E402
import progress as prog  # noqa: E402
import state as state_mod  # noqa: E402
from omni import OmniError  # noqa: E402

OK = "  ok   "
BAD = "  FAIL "


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--send", metavar="TEXT", nargs="?", const="Say hello in one short sentence.",
                        help="Post a message and poll for the reply (exercises the runner).")
    parser.add_argument("--create", action="store_true",
                        help="Create the session if none exists. Off by default: a new "
                             "session starts with empty gate memory.")
    parser.add_argument("--timeout", type=int, default=120, help="Seconds to wait for a reply.")
    args = parser.parse_args()

    cfg = config.load()
    runtime = state_mod.ConsoleRuntime(cfg)
    print(f"server   {cfg.server_url}")
    print(f"content  {cfg.content_root}")
    print(f"workspace{'':1}{cfg.repo_root}")

    # 1. the four preflight checks
    pf = runtime.preflight()
    print("\npreflight")
    for label, ok in (("server", pf.server), ("agent", pf.agent), ("host", pf.host)):
        print(f"{OK if ok else BAD}{label}")
    if not pf.backend_ready:
        print(f"\nBackend not ready. Start it with:\n    {cfg.launcher} up --backend-only")
        return 1
    print(f"         agent_id={pf.detail.get('agent_id', '?')} "
          f"host={pf.detail.get('host_label') or pf.detail.get('host_id', '?')}")

    # 2. content root: the console and the tools must agree
    print("\ncontent")
    if cs.is_initialised(cfg.content_root):
        snapshot = cs.dashboard_snapshot(cfg.content_root)
        print(f"{OK}backlog: {len(snapshot['entries'])} entries, "
              f"{snapshot['published_article_count']} published, "
              f"ceiling={snapshot.get('article_ceiling')}")
    else:
        print(f"{BAD}no backlog.md under {cfg.content_root}")
        return 1

    # 3. session: reattach, or create only when asked
    print("\nsession")
    session_id = runtime.find_session()
    if session_id:
        print(f"{OK}reattached {session_id}")
    elif args.create:
        try:
            session_id = runtime.create_session()
        except (state_mod.SessionLookupError, OmniError) as exc:
            print(f"{BAD}{exc}")
            return 1
        print(f"{OK}created {session_id}")
    else:
        print("  --   no session with label "
              f"{cfg.session_label_key}={cfg.agent_name}; pass --create to make one")
        return 0

    snapshot = runtime.omni.get(session_id)
    pending = snapshot.get("pending_elicitations") or []
    print(f"         status={snapshot.get('status', '?')} pending_gates={len(pending)}")
    for event in pending:
        params = event.get("params") or {}
        print(f"         gate {event.get('elicitation_id')}: {str(params.get('message'))[:90]}")

    # 4. optionally exercise the runner
    if args.send:
        print(f"\nsending: {args.send!r}")
        before = len(runtime.omni.list_items(session_id, limit=100))
        runtime.omni.send_message(session_id, args.send)
        deadline = time.time() + args.timeout
        last = before
        while time.time() < deadline:
            time.sleep(2)
            items = runtime.omni.list_items(session_id, limit=100)
            if len(items) > last:
                last = len(items)
                rows = prog.rows_from_items(items, max_rows=6)
                print("         " + " | ".join(
                    (r.text[:48] if r.is_text else f"{r.mark} {r.tool} {r.detail}".strip())
                    for r in rows[-3:]
                ))
            snapshot = runtime.omni.get(session_id)
            if snapshot.get("pending_elicitations"):
                print(f"{OK}parked on an approval gate (the runner is alive)")
                return 0
            if str(snapshot.get("status") or "") in ("idle", "completed", "ready"):
                if last > before:
                    print(f"{OK}turn completed, {last - before} new item(s)")
                    return 0
        print(f"{BAD}no reply within {args.timeout}s - check: {cfg.launcher} logs -f host")
        return 1

    print("\nread-only checks passed. Add --send to exercise the runner.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
