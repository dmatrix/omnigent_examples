"""Executable spec for ``console/belt.py``.

No browser, no Streamlit: the animated figures are generated as strings, so
everything worth asserting about them is assertable here. Three classes of
invariant, and each one is a bug that actually matters:

**Counts.** The belt sits directly above the dashboard table and must never
disagree with it. ``counts_from_rows`` therefore consumes the rows
``dashboard.build`` already produced, folds ``EDITED`` into ``DRAFTED`` (it is
a legal-but-unused status), and parks anything it does not recognise under
``"?"`` rather than silently dropping it or mis-filing it.

**Colour drift.** Each station's ink is deliberately the same hex as the
matching pill in ``dashboard.STATUS_STYLE``. Nothing but a test stops the two
from drifting apart, which would have one slug reading green on the belt and
blue in the table six pixels below it.

**Animation phase.** Every animated element carries a negative
``animation-delay`` taken from the wall clock, because the panels live in
``st.fragment(run_every=...)`` blocks that replace this markup every few
seconds. Without it each poll restarts the belt from frame zero and it twitches
backwards. The delay must also stay inside one period, or the browser treats it
as a finished animation and parks the element at its end state.

Run it either way::

    python examples/content_factory/tests/test_belt.py
    pytest examples/content_factory/tests/

Stdlib only.
"""

from __future__ import annotations

import base64
import importlib.util
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

EXAMPLE_ROOT = Path(__file__).resolve().parent.parent


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # Registered BEFORE exec: @dataclass resolves its own module out of
    # sys.modules while processing the class.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


belt = _load(EXAMPLE_ROOT / "console" / "belt.py", "belt_under_test")
dash = _load(EXAMPLE_ROOT / "console" / "dashboard.py", "dashboard_for_belt")

#: A spread covering every station plus the folded and the unknown case.
ROWS = (
    [{"status": "READY"}] * 3
    + [{"status": "DRAFTED"}] * 2
    + [{"status": "EDITED"}]
    + [{"status": "APPROVED"}]
    + [{"status": "PUBLISHED"}] * 2
)


# -- counts ----------------------------------------------------------------


def test_counts_match_the_rows():
    counts = belt.counts_from_rows(ROWS)
    assert counts["READY"] == 3
    assert counts["APPROVED"] == 1
    assert counts["PUBLISHED"] == 2
    assert counts["?"] == 0


def test_edited_folds_into_drafted():
    """``EDITED`` is legal but unused, so it rides with DRAFTED rather than
    getting a station of its own that is always zero."""
    counts = belt.counts_from_rows(ROWS)
    assert counts["DRAFTED"] == 3  # two DRAFTED + one EDITED
    assert "EDITED" not in counts


def test_unknown_status_is_surfaced_not_swallowed():
    """A status with no station must be visible, not mis-filed."""
    counts = belt.counts_from_rows([{"status": "ARCHIVED"}, {"status": "READY"}])
    assert counts["?"] == 1
    assert counts["READY"] == 1
    assert sum(v for k, v in counts.items() if k != "?") == 1
    assert "no station" in belt.caption(counts, running=True)


def test_every_station_always_present():
    """An empty backlog still renders four stations, all reading zero."""
    counts = belt.counts_from_rows([])
    for station in belt.STATIONS:
        assert counts[station.status] == 0


def test_in_flight_excludes_the_ends():
    """READY is queued before the belt; PUBLISHED has come off the far end."""
    counts = belt.counts_from_rows(ROWS)
    assert belt.in_flight(counts) == counts["DRAFTED"] + counts["APPROVED"] == 4


# -- colour drift against the table below ----------------------------------


def test_station_ink_matches_the_dashboard_pill():
    """One slug, one colour -- on the belt and in the table under it."""
    for station in belt.STATIONS:
        pill = dash.STATUS_STYLE[station.status]
        assert station.ink in pill, (
            f"{station.status}: belt ink {station.ink} is not the colour "
            f"dashboard.STATUS_STYLE uses ({pill})"
        )


def test_stations_cover_the_real_statuses():
    """Every status the store accepts reaches a station or is folded."""
    covered = {s.status for s in belt.STATIONS} | set(belt.FOLD)
    assert covered == set(dash.STATUS_ORDER)


def test_station_order_follows_the_pipeline():
    ordered = [s.status for s in belt.STATIONS]
    assert ordered == [s for s in dash.STATUS_ORDER if s not in belt.FOLD]


# -- geometry --------------------------------------------------------------


def test_stations_are_evenly_spaced_and_inside_the_belt():
    xs = [belt.station_x(i) for i in range(len(belt.STATIONS))]
    assert xs == sorted(xs)
    assert belt.BELT_X0 < xs[0] and xs[-1] < belt.BELT_X1
    gaps = [round(b - a, 6) for a, b in zip(xs, xs[1:])]
    assert len(set(gaps)) == 1, f"uneven station spacing: {gaps}"


def test_one_belt_speed_drives_every_duration():
    """Treads, rollers and pages must share one physical speed, or the figure
    visibly disagrees with itself."""
    assert belt.DOC_SECS == belt.DOC_RUN / belt.SPEED
    assert belt.TREAD_SECS == belt.TREAD_PITCH / belt.SPEED
    assert abs(belt.ROLLER_SECS - (2 * 3.14159265 * belt.ROLLER_R) / belt.SPEED) < 1e-5


def test_pages_enter_and_leave_off_belt():
    """A page must not pop into existence on screen."""
    assert belt.BELT_X0 - belt.DOC_LEAD + belt.DOC_W <= belt.BELT_X0
    assert belt.DOC_RUN == (belt.BELT_X1 + belt.DOC_LEAD) - (belt.BELT_X0 - belt.DOC_LEAD)


# -- animation phase -------------------------------------------------------

_DELAY = re.compile(r"animation-delay:\s*(-?[\d.]+)s")
_DURATION = re.compile(r"animation-duration:\s*([\d.]+)s")


def _root_classes(svg: str) -> set[str]:
    """The class list on the ``<svg>`` element itself.

    Needed because the embedded ``<style>`` block mentions every class name and
    every ``@keyframes`` the module defines, so a bare ``in`` test on the whole
    string matches whether or not the class is actually *applied*.
    """
    match = re.search(r'<svg class="([^"]*)"', svg)
    assert match, "no root class attribute"
    return set(match.group(1).split())


def _uses(svg: str, keyframes: str) -> int:
    """How many elements actually run ``keyframes`` (not just declare it)."""
    return svg.count(f"animation-name: {keyframes}")


def _durations(svg: str) -> list[float]:
    return [float(d) for d in _DURATION.findall(svg)]


def _decode(html: str) -> str:
    """The SVG back out of a data-URI ``<img>``."""
    blob = re.search(r"base64,([^\"]+)", html)
    assert blob, f"no base64 data URI in: {html[:120]}"
    return base64.b64decode(blob.group(1)).decode("utf-8")


def test_every_animation_is_phase_shifted():
    """A re-render must resume mid-stride, not restart."""
    svg = belt.belt_svg(belt.counts_from_rows(ROWS), running=True, now=1234.5)
    delays = [float(d) for d in _DELAY.findall(svg)]
    assert delays, "no animation-delay found -- the belt would restart on every poll"
    assert all(d <= 0 for d in delays), f"a positive delay stalls the start: {delays}"


def test_delays_stay_inside_one_period():
    """A negative delay larger than the duration lands past the end of the
    animation, and the browser parks the element at its final frame."""
    svg = belt.belt_svg(belt.counts_from_rows(ROWS), running=True, now=98765.4)
    pairs = list(zip(_DELAY.findall(svg), _DURATION.findall(svg)))
    assert pairs
    for delay, duration in pairs:
        assert abs(float(delay)) < float(duration), f"delay {delay}s >= period {duration}s"


def test_phase_advances_with_the_clock():
    a = belt.belt_svg(belt.counts_from_rows(ROWS), running=True, now=1000.0)
    b = belt.belt_svg(belt.counts_from_rows(ROWS), running=True, now=1003.0)
    assert _DELAY.findall(a) != _DELAY.findall(b)


def test_pages_are_staggered_around_the_lap():
    """Four identical pages must not travel as one clump."""
    counts = {"READY": 0, "DRAFTED": 2, "APPROVED": 2, "PUBLISHED": 0, "?": 0}
    svg = belt.belt_svg(counts, running=True, now=0.0)
    travel = re.findall(
        r"animation-name: cfbelt-travel;\s*animation-duration: [\d.]+s;\s*"
        r"animation-delay: (-[\d.]+)s", svg)
    assert len(travel) == 4
    assert len(set(travel)) == 4, f"pages share a phase: {travel}"


# -- state ----------------------------------------------------------------


def test_the_figures_stop_when_no_cycle_is_running():
    """Motion means exactly one thing: the supervisor is mid-turn.

    An earlier version idled at quarter speed so the figure was never a still
    picture. It read as work in progress instead -- an operator watched a
    moving belt above a session that was parked on a gate waiting for them.
    A figure that lies about state is worse than one that looks inert.
    """
    counts = belt.counts_from_rows(ROWS)
    for svg in (belt.belt_svg(counts, running=False), belt.cog_svg(running=False)):
        assert belt.STOPPED_CLASS in _root_classes(svg)
    for svg in (belt.belt_svg(counts, running=True), belt.cog_svg(running=True)):
        assert belt.STOPPED_CLASS not in _root_classes(svg)


def test_a_stopped_figure_keeps_its_animation_definitions():
    """Paused, not stripped: the belt stays mid-stride, which reads as a
    stopped machine rather than no machine."""
    svg = belt.belt_svg(belt.counts_from_rows(ROWS), running=False)
    assert _durations(svg), "a stopped figure still declares its animations"
    assert "animation-play-state: paused" in svg


def test_one_speed_only():
    """Durations must not depend on state now that stopping is the signal."""
    counts = belt.counts_from_rows(ROWS)
    assert _durations(belt.belt_svg(counts, running=True, now=5.0)) == \
        _durations(belt.belt_svg(counts, running=False, now=5.0))


def test_the_caption_explains_the_stillness():
    counts = belt.counts_from_rows(ROWS)
    assert "stopped" in belt.caption(counts, running=False)
    assert "moving" in belt.caption(counts, running=True)


def test_pages_capped_so_the_belt_stays_readable():
    counts = {"READY": 0, "DRAFTED": 40, "APPROVED": 40, "PUBLISHED": 0, "?": 0}
    svg = belt.belt_svg(counts, running=True, now=0.0)
    assert _uses(svg, "cfbelt-travel") == 6
    # The station pill still tells the truth even though the belt is capped.
    assert ">40<" in svg


def test_empty_belt_has_no_pages():
    counts = {"READY": 5, "DRAFTED": 0, "APPROVED": 0, "PUBLISHED": 1, "?": 0}
    svg = belt.belt_svg(counts, running=True)
    assert _uses(svg, "cfbelt-travel") == 0
    assert "belt empty" in belt.caption(counts, running=True)


def test_caption_never_claims_per_document_tracking():
    """The console is scrupulous about not rendering numbers it cannot stand
    behind (see ``dashboard.Totals``), and motion is a number too: a moving
    belt could easily be read as per-document tracking. The caption says what
    the motion actually is."""
    counts = belt.counts_from_rows(ROWS)
    assert "a cycle is in flight" in belt.caption(counts, running=True)
    assert "nothing is running" in belt.caption(counts, running=False)
    assert "DRAFTED + APPROVED" in belt.caption(counts, running=True)


# -- the markup itself -----------------------------------------------------


def test_counts_are_rendered_into_the_pills():
    svg = belt.belt_svg(belt.counts_from_rows(ROWS), running=True)
    for station in belt.STATIONS:
        assert f">{station.status}<" in svg


def test_reduced_motion_is_honoured():
    """A GIF could not do this."""
    assert "prefers-reduced-motion" in belt.belt_svg(
        belt.counts_from_rows(ROWS), running=True)


def test_rotations_pin_their_origin():
    """An SVG element's default transform-box is `view-box`, so an unpinned
    rotation makes a cog orbit the figure instead of turning on its hub."""
    for svg in (belt.belt_svg(belt.counts_from_rows(ROWS), running=True),
                belt.cog_svg()):
        for block in re.findall(r'<g class="([^"]*)"[^>]*animation-name: cfbelt-spin', svg):
            assert "cfbelt-rot" in block, f"unpinned rotation: {block}"
        assert "transform-box: fill-box" in svg


def test_clip_ids_are_unique_per_render():
    """Streamlit swaps a fragment's DOM, so two belts briefly coexist; a shared
    id leaves the survivor pointing at a removed clipPath."""
    a = belt.belt_svg(belt.counts_from_rows(ROWS), running=True, now=1.0)
    b = belt.belt_svg(belt.counts_from_rows(ROWS), running=True, now=2.0)
    ids = lambda svg: set(re.findall(r'id="(cfbelt-clip-[^"]+)"', svg))  # noqa: E731
    assert ids(a) and ids(b) and ids(a) != ids(b)
    # And each belt references the id it defined.
    for svg in (a, b):
        (clip,) = ids(svg)
        assert f"url(#{clip})" in svg


def test_no_javascript_anywhere():
    """An <img>-loaded SVG cannot run JS at all, so relying on any would be a
    silent no-op rather than a visible error."""
    for svg in (belt.belt_svg(belt.counts_from_rows(ROWS), running=True),
                belt.cog_svg(),
                _decode(belt.cog_html("x")),
                _decode(belt.belt_html(belt.counts_from_rows(ROWS), running=True))):
        assert "<script" not in svg.lower()
        assert "onload" not in svg.lower()


# -- XML validity: the check that catches a whole class of silent breakage --


def _every_figure() -> list[tuple[str, str]]:
    """Every figure in every state, for the validity sweeps."""
    counts = belt.counts_from_rows(ROWS)
    empty = {s.status: 0 for s in belt.STATIONS} | {"READY": 4, "?": 0}
    busy = {"READY": 0, "DRAFTED": 40, "APPROVED": 40, "PUBLISHED": 0, "?": 0}
    return [
        ("belt running", belt.belt_svg(counts, running=True, now=1.0)),
        ("belt idle", belt.belt_svg(counts, running=False, now=1.0)),
        ("belt empty", belt.belt_svg(empty, running=True, now=1.0)),
        ("belt capped", belt.belt_svg(busy, running=True, now=1.0)),
        ("cog running", belt.cog_svg(running=True, now=1.0)),
        ("cog idle", belt.cog_svg(running=False, now=1.0)),
    ]


def test_every_figure_is_well_formed_xml():
    """**The check that would have saved two rounds of debugging.**

    A data-URI SVG is parsed as XML, not HTML, and XML is unforgiving in ways
    that are invisible when the same markup is inlined: it gives ``<style>`` no
    raw-text exemption, and it rejects a repeated attribute. Both bit here --
    a prose comment in the stylesheet mentioning a tag in angle brackets, and a
    ``<g>`` left carrying ``class`` twice after the colours moved onto classes.

    Neither produced an error anywhere. The browser just showed a broken-image
    icon, and the console showed blank space. A parse is the only cheap way to
    see it, so every figure in every state gets parsed.
    """
    for name, svg in _every_figure():
        try:
            ET.fromstring(svg)
        except ET.ParseError as exc:
            raise AssertionError(f"{name} is not well-formed XML: {exc}") from exc


def test_stylesheet_is_shielded_from_the_xml_parser():
    """The CSS must stay inert markup-wise however it is later edited."""
    svg = belt.belt_svg(belt.counts_from_rows(ROWS), running=True)
    assert "<![CDATA[" in svg and "]]>" in svg
    # The delimiters sit inside CSS comments so the same string is valid when
    # inlined into HTML too.
    assert "/* <![CDATA[ */" in svg and "/* ]]> */" in svg


def test_no_duplicate_attributes():
    """XML rejects a repeated attribute outright; ElementTree is the oracle."""
    for name, svg in _every_figure():
        for tag in re.findall(r"<(?!/|\?|!)[a-zA-Z]+\s[^>]*?/?>", svg):
            names = re.findall(r"(?:^|\s)([a-zA-Z-]+)=", tag)
            assert len(names) == len(set(names)), f"{name}: duplicate attr in {tag[:120]}"


# -- delivery: the constraint that broke this once -------------------------


def test_html_wrappers_ship_no_inline_svg():
    """**Regression guard.** Streamlit sanitises ``st.html`` with DOMPurify under
    ``USE_PROFILES: {html: true}``, which strips every SVG tag and keeps only
    ``script`` and ``style`` via ``ADD_TAGS``. An inline ``<svg>`` therefore
    renders as blank space -- the console showed an empty gap where the belt
    should be. The figures must leave here as a data-URI ``<img>``, which is in
    both the HTML profile and DOMPurify's ``DATA_URI_TAGS``."""
    for html in (belt.belt_html(belt.counts_from_rows(ROWS), running=True),
                 belt.cog_html("cycle running")):
        assert "<svg" not in html, "inline SVG will be stripped by st.html"
        assert "data:image/svg+xml;base64," in html
        assert "<img" in html


def test_data_uri_round_trips_to_a_real_svg_document():
    html = belt.belt_html(belt.counts_from_rows(ROWS), running=True)
    svg = _decode(html)
    assert svg.startswith("<svg")
    assert 'xmlns="http://www.w3.org/2000/svg"' in svg, "a data-URI SVG needs xmlns"
    assert "@keyframes" in svg and _durations(svg)
    # The browser will parse exactly this. If it does not parse, the console
    # shows a broken-image icon and nothing else.
    ET.fromstring(svg)


def test_belt_img_declares_its_aspect_ratio():
    """An SVG with only a viewBox has no intrinsic size, and an <img> without
    one falls back to 300x150 -- a belt squashed into a small box."""
    html = belt.belt_html(belt.counts_from_rows(ROWS), running=True)
    assert f"aspect-ratio: {belt.VIEW_W} / {belt.VIEW_H}" in html
    assert "width: 100%" in html


def test_figures_carry_their_own_dark_mode():
    """A data-URI image cannot read the host page's theme variables, so the
    light/dark switch has to live inside the SVG."""
    for svg in (belt.belt_svg(belt.counts_from_rows(ROWS), running=True),
                belt.cog_svg()):
        assert "prefers-color-scheme: dark" in svg
    assert "var(--st-" not in _decode(
        belt.belt_html(belt.counts_from_rows(ROWS), running=True)), \
        "theme variables do not resolve inside an <img>"


def test_cog_keeps_its_own_size():
    """`.cfbelt-fig` is the full-width figure; a cog wearing it would stretch
    across the page."""
    cog = belt.cog_svg(size=26)
    assert _root_classes(cog) >= {"cfbelt", "cfbelt-ico"}
    assert "cfbelt-fig" not in _root_classes(cog)
    assert 'height="26"' in cog
    assert "cfbelt-fig" in _root_classes(
        belt.belt_svg(belt.counts_from_rows(ROWS), running=True))


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ok   {name}")
            except AssertionError as exc:
                failures += 1
                print(f"  FAIL {name}: {exc}")
    print(f"\n{'FAILED' if failures else 'all passed'} ({failures} failure(s))")
    raise SystemExit(1 if failures else 0)
