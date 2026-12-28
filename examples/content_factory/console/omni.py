"""The console's only seam to the Omnigent server.

Deliberately a thin **synchronous** wrapper over ``httpx.Client`` rather than
the official ``omnigent-client`` SDK:

* The SDK is fully async. Streamlit's script thread has no running loop, so
  every call would need ``asyncio.run()`` -- which closes the loop a cached
  ``AsyncClient`` was bound to, producing "Event loop is closed" on the second
  interaction. The alternative is a dedicated loop thread plus
  ``run_coroutine_threadsafe``: real complexity for eight endpoints.
* ``omnigent-client`` pins ``omnigent==0.24.0.dev0`` exactly, which would drag
  the whole framework into the console's environment and break on every bump.
* The SDK's ``sessions_chat`` helper posts the multipart bundle route, and that
  route rejects this agent outright -- unregistered policy handler plus
  server-side tool files.

Method names mirror the SDK's, so swapping it in later is a one-file change.
"""

from __future__ import annotations

import concurrent.futures
import json
from dataclasses import dataclass
from typing import Any

import httpx


class OmniError(RuntimeError):
    """Any failed call to the Omnigent server."""

    def __init__(self, message: str, *, status: int | None = None, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body


@dataclass
class Agent:
    id: str
    name: str
    harness: str = ""


@dataclass
class Host:
    host_id: str
    status: str = ""
    label: str = ""


def _rows(payload: Any, *keys: str) -> list[dict]:
    """Normalise a list response.

    The server returns collections under ``data`` on some routes and under a
    named key on others, and a bare list in a couple of places. Normalising
    here keeps that shape-guessing out of every call site.
    """
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if isinstance(payload, dict):
        for key in ("data", *keys):
            value = payload.get(key)
            if isinstance(value, list):
                return [r for r in value if isinstance(r, dict)]
    return []


class Omni:
    """Synchronous client for the handful of endpoints the console needs."""

    def __init__(self, base_url: str, *, headers: dict[str, str] | None = None,
                 timeout: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(
            base_url=self.base_url,
            headers=headers or {},
            timeout=timeout,
            follow_redirects=True,
        )

    # -- plumbing ---------------------------------------------------------
    def _request(self, method: str, path: str, **kw: Any) -> Any:
        try:
            response = self._client.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise OmniError(f"{method} {path} failed: {exc}") from exc
        if response.status_code >= 400:
            raise OmniError(
                f"{method} {path} -> HTTP {response.status_code}",
                status=response.status_code,
                body=response.text[:500],
            )
        if not response.content:
            return None
        try:
            return response.json()
        except json.JSONDecodeError:
            return response.text

    def _get(self, path: str, **kw: Any) -> Any:
        return self._request("GET", path, **kw)

    def _post(self, path: str, **kw: Any) -> Any:
        return self._request("POST", path, **kw)

    def _patch(self, path: str, **kw: Any) -> Any:
        return self._request("PATCH", path, **kw)

    def close(self) -> None:
        self._client.close()

    # -- health -----------------------------------------------------------
    def info(self) -> dict:
        return self._get("/v1/info") or {}

    def ping(self) -> bool:
        """Whether the server answers at all. Never raises."""
        try:
            self.info()
            return True
        except OmniError:
            return False

    # -- agents and hosts -------------------------------------------------
    def resolve_agent(self, name: str) -> Agent | None:
        for row in _rows(self._get("/v1/agents"), "agents"):
            if row.get("name") == name:
                return Agent(
                    id=str(row.get("agent_id") or row.get("id") or ""),
                    name=name,
                    harness=str(row.get("harness") or ""),
                )
        return None

    def list_launch_hosts(self) -> list[Host]:
        """Online hosts that can actually launch a runner.

        Sandbox-provider hosts are excluded: they launch into a remote sandbox,
        which would not have this repo's working tree, so the factory's tools
        would resolve their paths against the wrong filesystem.
        """
        hosts = []
        for row in _rows(self._get("/v1/hosts"), "hosts"):
            if row.get("status") != "online":
                continue
            if row.get("sandbox_provider"):
                continue
            hosts.append(
                Host(
                    host_id=str(row.get("host_id") or row.get("id") or ""),
                    status="online",
                    label=str(row.get("label") or row.get("hostname") or ""),
                )
            )
        return hosts

    # -- sessions ---------------------------------------------------------
    def list_sessions(self, *, limit: int = 50, agent_name: str | None = None) -> list[dict]:
        params: dict[str, Any] = {"limit": limit, "order": "desc"}
        if agent_name:
            params["agent_name"] = agent_name
        return _rows(self._get("/v1/sessions", params=params), "sessions")

    def archive_session(self, session_id: str) -> dict:
        """Archive a session so it stops competing for the console label.

        ``find_session`` skips archived rows, so this is how a replaced session
        is taken out of the running. Archiving preserves the transcript; it is
        not a delete.

        ``archived`` is a field on ``PATCH /v1/sessions/{id}``, not a
        ``POST .../archive`` sub-route -- that route does not exist and the
        server 404s it. The 404 raised ``OmniError``, which
        ``_retire_previous`` swallows into ``kept``, so superseded sessions
        were never actually retired: one console session accumulated three
        days of turns and the Run progress panel replayed all of them.
        """
        return self._patch(f"/v1/sessions/{session_id}",
                           json={"archived": True}) or {}

    def create_from_agent_id(self, agent_id: str, *, workspace: str, host_id: str,
                             title: str = "", labels: dict | None = None) -> str:
        """Start a session on a pre-registered agent.

        ``workspace`` is mandatory whenever ``host_id`` is set, and it becomes
        the runner's cwd -- which is what makes the factory tools'
        ``os.getcwd()`` paths resolve to the real tree. No ``bind_runner`` call
        is needed: the server launches the runner on the named host, and a later
        ``post_event`` relaunches a dead one.
        """
        body: dict[str, Any] = {
            "agent_id": agent_id,
            "workspace": workspace,
            "host_id": host_id,
        }
        if title:
            body["title"] = title
        if labels:
            body["labels"] = labels
        payload = self._post("/v1/sessions", json=body) or {}
        session_id = payload.get("session_id") or payload.get("id")
        if not session_id:
            raise OmniError(f"session create returned no id: {payload!r}")
        return str(session_id)

    def get(self, session_id: str, *, include_items: bool = False) -> dict:
        """Session snapshot. The source of ``pending_elicitations``.

        ``include_items=False`` is the point of this call: the flag exists so a
        poller reading a few fields can skip the snapshot's expensive parts.
        """
        return self._get(
            f"/v1/sessions/{session_id}",
            params={"include_items": str(include_items).lower()},
        ) or {}

    def get_many(self, session_ids, *, max_workers: int = 6
                 ) -> tuple[dict[str, dict], dict[str, str]]:
        """Snapshots for several sessions at once.

        :returns: ``(snapshots, errors)`` keyed by session id. A session that
            fails lands in ``errors`` instead of raising, because one
            unreachable session must not blank the whole gate panel.

        Concurrent because the gate panel polls every 2s and fan-out means N
        sessions: serially this is the sum of the latencies, in a pool it is the
        slowest one. ``httpx.Client`` is documented as shareable between
        threads and its default pool (100 connections) absorbs this fan-out
        untuned, so there is one client, not one per worker.

        ``include_items=False`` is what keeps each call cheap -- that flag
        exists for exactly this caller.

        Measured against a loopback server, concurrent and serial are
        indistinguishable (~10ms for 3 sessions) because each call is ~6ms; the
        pool earns its keep only when latency is real. ``concurrent.futures`` is
        imported at module scope deliberately -- importing it lazily put a
        one-time ~0.5s spike on the FIRST gate render, which is the worst
        possible moment for it.

        **Worker threads must not touch ``st.*``.** A thread spawned here has no
        Streamlit ``ScriptRunContext``; all rendering stays on the caller's
        thread, which is why this returns plain data and draws nothing.
        """
        ids = [str(s) for s in session_ids if s]
        snapshots: dict[str, dict] = {}
        errors: dict[str, str] = {}
        if not ids:
            return snapshots, errors
        if len(ids) == 1:
            try:
                snapshots[ids[0]] = self.get(ids[0])
            except OmniError as exc:
                errors[ids[0]] = str(exc)
            return snapshots, errors

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(max_workers, len(ids))) as pool:
            futures = {pool.submit(self.get, sid): sid for sid in ids}
            for future in concurrent.futures.as_completed(futures):
                sid = futures[future]
                try:
                    snapshots[sid] = future.result()
                except OmniError as exc:
                    errors[sid] = str(exc)
                except Exception as exc:  # noqa: BLE001 - a worker must never escape
                    errors[sid] = f"{type(exc).__name__}: {exc}"
        return snapshots, errors

    def list_items(self, session_id: str, *, limit: int = 40, order: str = "desc") -> list[dict]:
        """The transcript tail.

        Always re-fetches the tail rather than carrying a cursor between polls,
        which makes a stale-cursor error structurally impossible.
        """
        return _rows(
            self._get(f"/v1/sessions/{session_id}/items",
                      params={"limit": limit, "order": order}),
            "items",
        )

    def post_event(self, session_id: str, event: dict) -> dict:
        return self._post(f"/v1/sessions/{session_id}/events", json=event) or {}

    def send_message(self, session_id: str, text: str) -> dict:
        """Queue a user message. Returns immediately; the turn runs async."""
        return self.post_event(
            session_id,
            {
                "type": "message",
                "data": {"role": "user", "content": [{"type": "input_text", "text": text}]},
            },
        )

    def interrupt(self, session_id: str) -> dict:
        return self.post_event(session_id, {"type": "interrupt", "data": {}})

    # -- elicitations (the gates) -----------------------------------------
    def resolve_elicitation(self, session_id: str, elicitation_id: str, action: str) -> dict:
        """Answer a gate. ``action`` is ``accept``, ``decline`` or ``cancel``."""
        if action not in ("accept", "decline", "cancel"):
            raise ValueError(f"action must be accept/decline/cancel, got {action!r}")
        return self._post(
            f"/v1/sessions/{session_id}/elicitations/{elicitation_id}/resolve",
            json={"action": action},
        ) or {}
