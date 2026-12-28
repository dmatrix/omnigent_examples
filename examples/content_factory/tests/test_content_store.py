"""Executable spec for ``content_store.py``.

``content_store`` is the single path table and backlog parser shared by the six
Omnigent tools and the Streamlit console. Two properties matter most and are
pinned here:

1. **One path table.** :func:`artifact_path` is the only place a convention
   lives, so ``save_artifact`` and ``read_artifact`` cannot drift apart again
   (they did: flat ``artifacts/<slug>-draft.md`` versus
   ``artifacts/drafts/<slug>.md``).
2. **The root never comes from ``__file__``.** In a runner, ``__file__``
   resolves inside the extracted agent-cache copy of the bundle, holding a
   frozen ``backlog.md``. The root must come from ``CONTENT_FACTORY_ROOT`` or
   the cwd, so these tests assert both and assert they can be isolated.

Run it either way::

    python examples/content_factory/tests/test_content_store.py
    pytest examples/content_factory/tests/

Stdlib only. ``content_store`` imports no Omnigent client, so unlike the tool
tests this needs no decorator stub.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

EXAMPLE_ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location(
        "content_store_under_test", EXAMPLE_ROOT / "content_store.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cs = _load()


class sandbox:
    """A throwaway content root, with the env override cleared.

    Clears ``CONTENT_FACTORY_ROOT`` so a developer who exported it cannot make
    these tests read or write the live factory tree.
    """

    def __init__(self, *, via_env: bool = False) -> None:
        self.via_env = via_env

    def __enter__(self) -> Path:
        self.prev_cwd = os.getcwd()
        self.prev_env = os.environ.pop(cs.ENV_ROOT, None)
        # .resolve() because on macOS /var is a symlink to /private/var:
        # os.getcwd() reports the resolved form, mkdtemp does not.
        self.tmp = Path(tempfile.mkdtemp(prefix="content-store-test-")).resolve()
        self.root = self.tmp.joinpath(*cs.DEFAULT_RELATIVE)
        self.root.mkdir(parents=True)
        if self.via_env:
            os.environ[cs.ENV_ROOT] = str(self.root)
        else:
            os.chdir(self.tmp)
        return self.root

    def __exit__(self, *_exc) -> None:
        os.chdir(self.prev_cwd)
        os.environ.pop(cs.ENV_ROOT, None)
        if self.prev_env is not None:
            os.environ[cs.ENV_ROOT] = self.prev_env


BACKLOG = """## alpha
- status: PUBLISHED
- title: Alpha piece
- summary: About alpha.
- sources:
  - https://example.com/a
  - https://example.com/b

## beta
- status: DRAFTED
- title: Beta piece

## gamma
- status: READY
"""


# ══ root resolution ════════════════════════════════════════════════════════


def test_root_comes_from_cwd_by_default():
    with sandbox() as root:
        assert cs.content_root() == root


def test_env_var_overrides_cwd():
    with sandbox(via_env=True) as root:
        # cwd is unchanged (still the test runner's), so only the env var can
        # be producing this answer.
        assert cs.content_root() == root.resolve()


def test_root_is_never_derived_from_dunder_file():
    """A runner's __file__ points into a frozen agent-cache copy."""
    with sandbox() as root:
        assert cs.content_root() == root
        assert EXAMPLE_ROOT not in cs.content_root().parents
        assert cs.content_root() != EXAMPLE_ROOT


# ══ the one path table ═════════════════════════════════════════════════════


def test_artifact_path_for_every_kind():
    root = Path("/factory")
    cases = {
        ("outline", "alpha", ""): "artifacts/outlines/alpha.md",
        ("draft", "alpha", ""): "artifacts/drafts/alpha.md",
        ("social", "alpha", "x"): "artifacts/social/alpha-x.md",
        ("social", "alpha", "linkedin"): "artifacts/social/alpha-linkedin.md",
        ("dashboard", "dashboard", ""): "artifacts/dashboard.md",
    }
    for (kind, slug, variant), expected in cases.items():
        got = cs.artifact_path(root, kind, slug, variant)
        assert got == root / expected, (kind, got)


def test_cycle_path_is_keyed_by_utc_date():
    root = Path("/factory")
    got = cs.artifact_path(root, "cycle", "alpha", utc_date="2026-12-08")
    assert got == root / "artifacts/cycles/2026-12-08-cycle.md"


def test_cycle_path_defaults_to_today_in_utc():
    root = Path("/factory")
    today = datetime.now(timezone.utc).date().isoformat()
    assert cs.artifact_path(root, "cycle", "alpha").name == f"{today}-cycle.md"


def test_bad_requests_return_none_not_a_guessed_path():
    root = Path("/factory")
    assert cs.artifact_path(root, "podcast", "alpha") is None
    assert cs.artifact_path(root, "social", "alpha") is None
    assert cs.artifact_path(root, "social", "alpha", "mastodon") is None


def test_every_declared_kind_resolves():
    root = Path("/factory")
    for kind in cs.ARTIFACT_KINDS:
        variant = "x" if kind == "social" else ""
        assert cs.artifact_path(root, kind, "alpha", variant) is not None, kind


# ══ backlog parsing ════════════════════════════════════════════════════════


def test_parse_backlog_keeps_file_order_and_fields():
    items = cs.parse_backlog(BACKLOG)
    assert [i["slug"] for i in items] == ["alpha", "beta", "gamma"]
    assert items[0]["status"] == "PUBLISHED"
    assert items[0]["title"] == "Alpha piece"
    assert items[0]["sources"] == ["https://example.com/a", "https://example.com/b"]
    # sources is always present, even with none given
    assert items[2]["sources"] == []
    # absent optional fields are simply missing, not empty strings
    assert "summary" not in items[1]


def test_parse_backlog_on_empty_input():
    assert cs.parse_backlog("") == []


def test_status_counts_includes_the_empty_status():
    items = cs.parse_backlog(BACKLOG + "\n## delta\n- title: no status\n")
    counts = cs.status_counts(items)
    assert counts == {"PUBLISHED": 1, "DRAFTED": 1, "READY": 1, "": 1}


def test_read_backlog_entries_from_disk():
    with sandbox() as root:
        cs.backlog_path(root).write_text(BACKLOG, encoding="utf-8")
        assert [i["slug"] for i in cs.read_backlog_entries(root)] == ["alpha", "beta", "gamma"]


def test_missing_backlog_raises_oserror_for_the_caller_to_handle():
    with sandbox() as root:
        try:
            cs.read_backlog_entries(root)
        except OSError:
            return
        raise AssertionError("expected OSError")


# ══ the ceiling, read only from publish_gate's own argument ════════════════


def _write_config(root: Path, ceiling_block: str) -> None:
    cs.config_path(root).write_text(
        "guardrails:\n  policies:\n    publish_gate:\n      function:\n"
        f"        arguments:\n{ceiling_block}",
        encoding="utf-8",
    )


# ══ the dashboard snapshot ═════════════════════════════════════════════════


def test_dashboard_reports_artifact_presence_per_entry():
    with sandbox() as root:
        cs.backlog_path(root).write_text(BACKLOG, encoding="utf-8")
        for kind, slug, variant in [("outline", "alpha", ""), ("draft", "alpha", ""),
                                    ("social", "alpha", "x")]:
            p = cs.artifact_path(root, kind, slug, variant)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("body\n", encoding="utf-8")
        snap = cs.dashboard_snapshot(root)
        alpha = snap["entries"][0]
        assert alpha["slug"] == "alpha"
        assert alpha["artifacts"]["outline"] is True
        assert alpha["artifacts"]["draft"] is True
        assert alpha["artifacts"]["social_variants"] == ["x"]
        assert snap["entries"][1]["artifacts"]["outline"] is False


def test_published_count_keys_on_files_not_directories():
    """An empty published/<slug>/ exists in the real repo and means nothing."""
    with sandbox() as root:
        cs.backlog_path(root).write_text(BACKLOG, encoding="utf-8")
        cs.published_dir(root, "alpha").mkdir(parents=True)   # empty
        assert cs.dashboard_snapshot(root)["published_article_count"] == 0
        (cs.published_dir(root, "alpha") / "alpha.md").write_text("x", encoding="utf-8")
        assert cs.dashboard_snapshot(root)["published_article_count"] == 1


def test_dashboard_survives_a_missing_backlog():
    with sandbox() as root:
        snap = cs.dashboard_snapshot(root)
        assert snap["entries"] == []
        assert snap["published_article_count"] == 0


def test_dashboard_accepts_preparsed_items_without_rereading():
    with sandbox() as root:
        items = cs.parse_backlog(BACKLOG)
        snap = cs.dashboard_snapshot(root, items=items)   # no backlog.md on disk
        assert len(snap["entries"]) == 3


# ══ shipped today, from disk receipts ══════════════════════════════════════


def _receipt(root: Path, slug: str, name: str, stamp: str) -> None:
    d = cs.published_dir(root, slug)
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(json.dumps({"slug": slug, "utc_timestamp": stamp}), encoding="utf-8")


def test_shipped_today_counts_posted_receipts_dated_today():
    with sandbox() as root:
        _receipt(root, "alpha", "posted-x.json", "2026-12-08T10:00:00+00:00")
        _receipt(root, "alpha", "posted-linkedin.json", "2026-12-08T10:05:00+00:00")
        _receipt(root, "beta", "posted-x.json", "2026-12-04T09:00:00+00:00")
        got = cs.shipped_today(root, "2026-12-08")
        assert list(got) == ["alpha"]
        assert got["alpha"]["channels"] == ["x", "linkedin"]
        assert len(got) == 1


def test_publish_receipt_alone_counts_closing_the_r3_undercount():
    """publish_content with no post_social still consumes a ceiling slot."""
    with sandbox() as root:
        _receipt(root, "alpha", "published.json", "2026-12-08T10:00:00+00:00")
        got = cs.shipped_today(root, "2026-12-08")
        assert got == {"alpha": {"channels": [], "published": True}}


def test_an_empty_published_directory_is_not_a_ship():
    with sandbox() as root:
        cs.published_dir(root, "alpha").mkdir(parents=True)
        assert cs.shipped_today(root, "2026-12-08") == {}


def test_a_corrupt_or_stampless_receipt_is_ignored_not_fatal():
    with sandbox() as root:
        d = cs.published_dir(root, "alpha")
        d.mkdir(parents=True)
        (d / "posted-x.json").write_text("{not json", encoding="utf-8")
        (d / "posted-linkedin.json").write_text("{}", encoding="utf-8")
        assert cs.shipped_today(root, "2026-12-08") == {}


def test_no_published_tree_at_all():
    with sandbox() as root:
        assert cs.shipped_today(root, "2026-12-08") == {}


# ══ the duplicated status literal must not drift ═══════════════════════════


def test_valid_statuses_matches_the_literal_in_update_backlog():
    """``update_backlog.py`` must keep a literal tuple, and it must agree.

    ``tests/test_publish_gate.py`` reads that literal with ``ast.literal_eval``
    and never imports the module, so the gate-coverage invariant holds without
    Omnigent installed. That forces a second copy of the statuses; this pins the
    two together so the copy cannot drift.
    """
    import ast

    source = (EXAMPLE_ROOT / "tools" / "python" / "update_backlog.py").read_text(
        encoding="utf-8"
    )
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "VALID_STATUSES"
            for target in node.targets
        ):
            assert tuple(ast.literal_eval(node.value)) == cs.VALID_STATUSES
            return
    raise AssertionError("VALID_STATUSES literal not found in update_backlog.py")


if __name__ == "__main__":
    failures = 0
    for name, case in sorted(globals().items()):
        if name.startswith("test_") and callable(case):
            try:
                case()
                print(f"ok   {name}")
            except AssertionError as exc:
                failures += 1
                print(f"FAIL {name}: {exc}")
    print(f"\n{failures} failure(s)")
    sys.exit(1 if failures else 0)
