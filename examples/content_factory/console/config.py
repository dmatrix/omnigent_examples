"""Console configuration, entirely from the environment.

Every value a hosted deployment would need to change lives here, so porting the
console to a Databricks App is a config change rather than a code change: the
app never discovers the server by probing, never spawns a process unless told
it may, and never hard-codes a path.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _positive_int(name: str, default: int) -> int:
    """A count from the environment, falling back rather than crashing.

    Zero and negatives fall back too: ``FACTORY_MAX_PARALLEL=0`` would stall
    every dispatch with no visible cause, which is worse than ignoring a typo.
    """
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return value if value > 0 else default


@dataclass(frozen=True)
class ConsoleConfig:
    """Resolved settings for one console process."""

    server_url: str
    repo_root: Path
    content_root: Path
    state_dir: Path
    ui_port: int
    agent_name: str = "content_factory"
    # Durable, server-side marker the console reattaches by. Authoritative;
    # session.json under state_dir is only a cache, so a hosted deployment with
    # an ephemeral filesystem needs no storage at all.
    session_label_key: str = "console"
    # Bearer token, if the server wants one. A loopback server with no auth env
    # vars set runs single-user and needs none, so this is normally empty -- it
    # exists now, exercised as a no-op, so the hosted port is a config change.
    token: str = ""
    # Whether the UI may start the backend itself (the cold-start button).
    # False on a hosted deployment, where the backend is a separate service.
    allow_backend_start: bool = True
    gates_interval: str = "2s"
    progress_interval: str = "3s"
    dashboard_interval: str = "5s"
    # A cycle in flight older than this is assumed dead, so Run Cycle re-enables.
    in_flight_timeout_s: int = 900
    #: Slugs that may run CONCURRENTLY. Not a limit on articles per day -- see
    #: ``max_articles_per_day``, which is a different number counting a
    #: different thing. Conflating the two is the easiest mistake to make here.
    max_parallel: int = 3
    #: Distinct articles that may SHIP in one UTC day.
    #:
    #: This used to be ``publish_gate``'s ``max_articles_per_cycle``, enforced
    #: by policy rule R3. It could not survive fan-out: every publish_gate
    #: record lives in per-session ``session_state``, so one session per slug
    #: means each session counts only its own article and the ceiling never
    #: fires. Measured at a ceiling of 3: sequentially the 4th article is
    #: DENIED, across four sessions all four are allowed.
    #:
    #: The console can enforce it because ``content_store.shipped_today`` counts
    #: receipts on DISK, and disk is shared by every session -- which is exactly
    #: why that function exists.
    max_articles_per_day: int = 5
    labels: dict = field(default_factory=dict)

    @property
    def launcher(self) -> Path:
        return self.content_root / "console" / "factory"

    @property
    def session_cache(self) -> Path:
        """The v1 single-session pin. Read for migration only; never written."""
        return self.state_dir / "session.json"

    @property
    def session_registry(self) -> Path:
        """slug -> session, plus the queue. Replaces ``session_cache``.

        A cache, not the truth: every session carries a ``slug`` label, so
        ``reconcile`` rebuilds this from the server and losing the file costs
        nothing.
        """
        return self.state_dir / "sessions.json"

    def labels_for(self, slug: str) -> dict:
        """Create-labels for one slug's session.

        ``labels`` stays the slug-less base so ``_labelled``'s ``console``
        filter keeps matching every console session regardless of slug.
        """
        return {**self.labels, "slug": slug} if slug else dict(self.labels)

    @property
    def interrupted_gate_file(self) -> Path:
        return self.state_dir / "interrupted_gate.json"

    @property
    def declined_gates_file(self) -> Path:
        """Receipts for gates the human declined.

        Plural: several slugs can sit rejected at once, each waiting on its own
        hand-edit. Keyed by slug.
        """
        return self.state_dir / "declined_gates.json"

    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}


def load() -> ConsoleConfig:
    """Build the config from the environment, with local-dev defaults."""
    # console/ -> content_factory/ -> examples/ -> repo root
    here = Path(__file__).resolve().parent
    repo_root = Path(os.environ.get("FACTORY_REPO_ROOT", here.parent.parent.parent))

    # The content root follows content_store's own rule, so the console and the
    # tools can never disagree about which tree is the factory.
    env_root = os.environ.get("CONTENT_FACTORY_ROOT")
    content_root = Path(env_root).expanduser().resolve() if env_root else here.parent

    port = os.environ.get("FACTORY_PORT", "7700")
    server_url = os.environ.get("FACTORY_SERVER_URL", f"http://127.0.0.1:{port}").rstrip("/")

    agent_name = os.environ.get("FACTORY_AGENT_NAME", "content_factory")
    return ConsoleConfig(
        server_url=server_url,
        repo_root=repo_root,
        content_root=content_root,
        state_dir=Path(os.environ.get("FACTORY_STATE_DIR", repo_root / ".omnigent_console")),
        ui_port=int(os.environ.get("FACTORY_UI_PORT", "8501")),
        agent_name=agent_name,
        token=os.environ.get("CONSOLE_SERVER_TOKEN", ""),
        allow_backend_start=_flag("FACTORY_ALLOW_BACKEND_START", True),
        gates_interval=os.environ.get("FACTORY_GATES_INTERVAL", "2s"),
        progress_interval=os.environ.get("FACTORY_PROGRESS_INTERVAL", "3s"),
        dashboard_interval=os.environ.get("FACTORY_DASHBOARD_INTERVAL", "5s"),
        max_parallel=_positive_int("FACTORY_MAX_PARALLEL", 3),
        max_articles_per_day=_positive_int("FACTORY_MAX_ARTICLES_PER_DAY", 5),
        labels={"console": agent_name},
    )
