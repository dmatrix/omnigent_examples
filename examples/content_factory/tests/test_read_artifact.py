"""Executable spec for ``tools/python/read_artifact.py``.

The point of this file is one invariant: **what ``save_artifact`` writes,
``read_artifact`` must find.** They are separate modules with separate copies
of the path convention, and they silently disagreed for every kind except
``dashboard`` — ``read_artifact`` built flat paths like
``artifacts/<slug>-draft.md`` while ``save_artifact`` wrote
``artifacts/drafts/<slug>.md``.

That mismatch was not a cosmetic bug. ``config.yaml`` step 9 (GATE 2) tells the
supervisor to re-read the signed draft from disk *because the human may have
edited it at gate 1*. The failing read returned a plain string, which is
indistinguishable from content to the model, so the human's edits were dropped.

Run it either way::

    python examples/content_factory/tests/test_read_artifact.py
    pytest examples/content_factory/tests/

Stdlib only. Both tools are decorated with ``@tool``; if the Omnigent client is
not installed, an identity decorator stands in. Every case runs in a temporary
directory, because both tools resolve ``artifacts/`` from ``os.getcwd()``.
"""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import types
from datetime import datetime, timezone
from pathlib import Path

EXAMPLE_ROOT = Path(__file__).resolve().parent.parent
TOOLS = EXAMPLE_ROOT / "tools" / "python"


def _stub_client() -> None:
    """Stub ``omnigent_client.tools`` so the tools import without the client."""
    try:  # pragma: no cover - depends on the environment, not the tool
        import omnigent_client.tools  # noqa: F401
    except ImportError:
        tools = types.ModuleType("omnigent_client.tools")
        tools.tool = lambda fn: fn  # type: ignore[attr-defined]
        client = types.ModuleType("omnigent_client")
        client.tools = tools  # type: ignore[attr-defined]
        sys.modules.setdefault("omnigent_client", client)
        sys.modules.setdefault("omnigent_client.tools", tools)


def _load(stem: str):
    """Import a tool module by path, under its own module name."""
    _stub_client()
    spec = importlib.util.spec_from_file_location(f"{stem}_under_test", TOOLS / f"{stem}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_content_store():
    spec = importlib.util.spec_from_file_location(
        "content_store_for_read_artifact", EXAMPLE_ROOT / "content_store.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cs = _load_content_store()
_read_module = _load("read_artifact")
_save_module = _load("save_artifact")
read_artifact = _read_module.read_artifact
save_artifact = _save_module.save_artifact


class sandbox:
    """Run one case in a throwaway CWD, since both tools resolve paths from it."""

    def __enter__(self) -> Path:
        self.previous = os.getcwd()
        self.previous_root = os.environ.pop("CONTENT_FACTORY_ROOT", None)
        self.directory = tempfile.mkdtemp(prefix="content-factory-test-")
        os.chdir(self.directory)
        return Path(self.directory)

    def __exit__(self, *_exc) -> None:
        os.chdir(self.previous)
        if self.previous_root is not None:
            os.environ["CONTENT_FACTORY_ROOT"] = self.previous_root


def _utc_date() -> str:
    return f"{datetime.now(timezone.utc):%Y-%m-%d}"


# ══ the invariant: a round trip through disk for every kind ════════════════


def test_draft_written_by_save_artifact_is_found_by_read_artifact():
    """The gate-2 re-read. This is the case that was broken."""
    with sandbox():
        body = "# Contextual policies\n\nEdited by a human at gate 1.\n"
        save_artifact(kind="draft", slug="contextual-policies", content=body)
        assert read_artifact(kind="draft", slug="contextual-policies") == body


def test_outline_round_trips():
    with sandbox():
        body = "- point one\n- point two\n"
        save_artifact(kind="outline", slug="alpha", content=body)
        assert read_artifact(kind="outline", slug="alpha") == body


def test_both_social_variants_round_trip():
    with sandbox():
        for variant in ("x", "linkedin"):
            body = f"post body for {variant}\n"
            save_artifact(kind="social", slug="alpha", variant=variant, content=body)
            assert read_artifact(kind="social", slug="alpha", variant=variant) == body


def test_dashboard_round_trips():
    with sandbox():
        body = "| slug | status |\n"
        save_artifact(kind="dashboard", slug="dashboard", content=body)
        assert read_artifact(kind="dashboard", slug="dashboard") == body


def test_cycle_round_trips_and_includes_the_appended_entry():
    with sandbox():
        save_artifact(kind="cycle", slug="alpha", content="alpha shipped.\n")
        got = read_artifact(kind="cycle", slug="alpha")
        assert "alpha shipped." in got


# ══ the two modules must agree on the path, not merely on the content ══════


def test_read_path_equals_the_path_save_actually_wrote():
    """Compare resolved paths directly, so a shared-but-wrong root can't pass.

    Both tools now resolve through ``content_store.artifact_path``, so this is a
    check that the shared table is the one actually in use -- not that two
    independent copies happen to agree.
    """
    with sandbox():
        cases = [
            ("draft", "alpha", ""),
            ("outline", "alpha", ""),
            ("social", "alpha", "x"),
            ("social", "alpha", "linkedin"),
            ("dashboard", "dashboard", ""),
            ("cycle", "alpha", ""),
        ]
        for kind, slug, variant in cases:
            written = save_artifact(
                kind=kind, slug=slug, variant=variant, content="body\n"
            )
            assert "error" not in written, (kind, written)
            expected = cs.artifact_path(cs.content_root(), kind, slug, variant)
            assert expected is not None, kind
            assert os.path.realpath(expected) == os.path.realpath(written["path"]), kind


def test_every_kind_save_accepts_is_a_kind_read_can_resolve():
    """No kind may be writable but unreadable."""
    with sandbox():
        root = cs.content_root()
        for kind, slug, variant in [
            ("cycle", "alpha", ""),
            ("outline", "alpha", ""),
            ("draft", "alpha", ""),
            ("social", "alpha", "x"),
            ("social", "alpha", "linkedin"),
            ("dashboard", "dashboard", ""),
        ]:
            assert cs.artifact_path(root, kind, slug, variant) is not None, kind


# ══ failure reporting ══════════════════════════════════════════════════════


def test_missing_draft_lists_files_from_subdirectories():
    """A top-level-only listing used to hide every staged file but dashboard.md."""
    with sandbox():
        save_artifact(kind="draft", slug="alpha", content="a\n")
        save_artifact(kind="social", slug="alpha", variant="x", content="b\n")
        got = read_artifact(kind="draft", slug="does-not-exist")
        assert "Artifact not found" in got
        assert os.path.join("drafts", "alpha.md") in got
        assert os.path.join("social", "alpha-x.md") in got


def test_empty_artifacts_directory_reports_none():
    with sandbox():
        got = read_artifact(kind="draft", slug="alpha")
        assert "Artifact not found" in got
        assert "(none)" in got


def test_social_without_a_variant_is_rejected():
    with sandbox():
        got = read_artifact(kind="social", slug="alpha")
        assert got.startswith("Error:")
        assert "linkedin" in got


def test_social_with_an_unknown_variant_is_rejected():
    with sandbox():
        got = read_artifact(kind="social", slug="alpha", variant="mastodon")
        assert got.startswith("Error:")


def test_unknown_kind_is_rejected():
    with sandbox():
        got = read_artifact(kind="podcast", slug="alpha")
        assert got.startswith("Error:")
        assert "podcast" in got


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
