"""The conveyor-belt pipeline figure and the running-cycle cog, as animated SVG.

Two animated figures, both built here as self-contained inline SVG with CSS
keyframes -- no GIF, no JavaScript, no extra dependency:

:func:`belt_html`
    A conveyor belt with four stations (READY, DRAFTED, APPROVED, PUBLISHED)
    carrying page glyphs. The station counts are real backlog counts and the
    pages riding the belt are the real in-flight entries, and it moves only
    while the supervisor is mid-turn. See :func:`counts_from_rows` for the
    mapping and :data:`STOPPED_CLASS` for why it stops rather than idling.

:func:`cog_html`
    Two meshing cogs for ``status: running``. Spinning while the supervisor
    works, so an idle backend never looks busy.

**Why SVG with CSS rather than an animated GIF.** A GIF is a fixed size, a
fixed palette and a binary blob in the repo; this is ~6 KB of text that scales,
picks up the Streamlit theme through ``--st-*`` custom properties, and can be
frozen mid-stride to mean something. It also honours
``prefers-reduced-motion``, which a GIF cannot.

**Phase, not restart.** The panels live in ``st.fragment(run_every=...)``
blocks, so this markup is replaced every few seconds and every CSS animation
would restart from frame zero -- a belt that twitches backwards on each poll.
Every animated element therefore gets a negative ``animation-delay`` derived
from the wall clock (:func:`_phase`), so a re-render resumes the stride it was
already mid-way through. All the animations are linear and infinite, which is
what makes an arbitrary negative delay safe.

Stdlib only, and no Streamlit import: the same strings are written to a
standalone preview page by ``preview.py`` and asserted in ``tests/``.
"""

from __future__ import annotations

import base64
import time
import urllib.parse
from dataclasses import dataclass

# ── the pipeline the belt depicts ──────────────────────────────────────────

#: ``content_store.VALID_STATUSES`` has six entries, but ``EDITED`` is legal
#: and unused, so the belt shows five stations and folds EDITED in with
#: DRAFTED. A status the belt does not know is counted nowhere rather than
#: being dropped into the wrong station -- :func:`counts_from_rows` returns the
#: strays under ``"?"`` so a caller can notice.
#:
#: OUTLINED gets a station of its own rather than being folded: unlike EDITED it
#: is a state entries really sit in, waiting at the outline gate, and folding it
#: into DRAFTED would show a draft that does not exist.
FOLD = {"EDITED": "DRAFTED"}

#: Which statuses are *on* the belt. READY is queued before the loading
#: station and PUBLISHED has already come off the far end, so neither rides.
IN_FLIGHT = ("OUTLINED", "DRAFTED", "APPROVED")


@dataclass(frozen=True)
class Station:
    """One station on the belt.

    :param ink: Label colour. Deliberately the same hex as the matching pill in
        ``dashboard.STATUS_STYLE``, so one slug reads the same colour on the
        belt and in the table directly below it. ``tests/test_belt.py`` asserts
        the two stay in step.
    :param wash: Pill fill, the translucent form of the same hue.
    :param hue: The saturated hue, for the station tick and connector.
    """

    status: str
    ink: str
    wash: str
    hue: str


#: Left to right, the order a page travels.
STATIONS: tuple[Station, ...] = (
    Station("READY", "rgba(49,51,63,0.60)", "#F0F2F6", "#9AA0AC"),
    Station("OUTLINED", "#5B3A8E", "rgba(142,97,206,0.18)", "#8E61CE"),
    Station("DRAFTED", "#926C05", "rgba(255,189,69,0.20)", "#FFBD45"),
    Station("APPROVED", "#1A5276", "rgba(41,128,185,0.16)", "#2980B9"),
    Station("PUBLISHED", "#0B6B2B", "rgba(33,195,84,0.16)", "#21C354"),
)

# ── geometry (one place, so the figure stays in proportion) ────────────────

VIEW_W, VIEW_H = 960, 150
BELT_X0, BELT_X1 = 30, 930
BELT_TOP, BELT_H = 92, 24
BELT_BOT = BELT_TOP + BELT_H
ROLLER_R = 13
ROLLER_CY = BELT_TOP + BELT_H // 2

PILL_TOP, PILL_H, PILL_W = 12, 34, 168

DOC_W, DOC_H = 20, 26
#: A page enters and leaves fully off-belt, so it never pops into existence on
#: screen. ``BELT_X0 - DOC_LEAD == 0`` keeps the glyph's own path at the origin
#: and leaves the whole journey to one translate.
DOC_LEAD = 30
DOC_RUN = (BELT_X1 + DOC_LEAD) - (BELT_X0 - DOC_LEAD)

TREAD_PITCH = 24

#: Belt speed, px/s of SVG user space. Every other duration is derived from it,
#: so treads, rollers and pages share one physical speed instead of three
#: hand-tuned ones that visibly disagree.
SPEED = 72.0

DOC_SECS = DOC_RUN / SPEED
TREAD_SECS = TREAD_PITCH / SPEED
ROLLER_SECS = (2 * 3.141592653589793 * ROLLER_R) / SPEED
COG_SECS = 2.4

#: Motion means exactly one thing: the supervisor is mid-turn.
#:
#: An earlier version idled at a quarter speed instead of stopping, on the
#: theory that a still figure reads as broken. In practice it read as *work in
#: progress*: an operator watched a moving belt above an idle session and
#: reasonably concluded the factory was busy when it was parked on a gate
#: waiting for them. A figure that lies about state is worse than one that
#: looks inert, so it stops -- and the caption says why it stopped.
#:
#: "Running" here is ``state.is_busy``: launching or running. Waiting on an
#: approval is NOT running, because nothing is being computed while a card
#: sits unanswered.
STOPPED_CLASS = "cfbelt-paused"


def station_x(index: int) -> float:
    """Centre of station ``index``, evenly spaced across the belt run."""
    span = (BELT_X1 - BELT_X0) / len(STATIONS)
    return BELT_X0 + span * (index + 0.5)


# ── data ───────────────────────────────────────────────────────────────────


def counts_from_rows(rows: list[dict]) -> dict[str, int]:
    """Station counts from the dashboard's own rows.

    Taking the rows ``dashboard.build`` already produced rather than re-reading
    disk keeps the belt and the table underneath it from ever disagreeing about
    the same cycle.

    :returns: A count per station status, always with every station present, and
        an extra ``"?"`` entry for statuses the belt has no station for (0 when
        there are none).
    """
    counts = {station.status: 0 for station in STATIONS}
    counts["?"] = 0
    for row in rows:
        status = str(row.get("status") or "")
        status = FOLD.get(status, status)
        counts[status if status in counts else "?"] += 1
    return counts


def in_flight(counts: dict[str, int]) -> int:
    """How many entries are riding the belt."""
    return sum(counts.get(status, 0) for status in IN_FLIGHT)


# ── animation phase ────────────────────────────────────────────────────────


def _phase(period: float, offset: float = 0.0, now: float | None = None) -> str:
    """A negative ``animation-delay`` that lands this element mid-stride.

    :param period: The animation's own duration, in seconds.
    :param offset: A fixed per-element stagger, in seconds, added before the
        modulo so a row of identical pages does not travel as one clump.
    :returns: A CSS time, e.g. ``-3.418s``.
    """
    clock = time.time() if now is None else now
    return f"-{(clock + offset) % period:.3f}s"


# ── SVG ────────────────────────────────────────────────────────────────────

# Literal colours, not ``var(--st-*)`` theme hooks.
#
# The figure reaches the browser as a data-URI ``<img>`` (see :func:`_img`), and
# an SVG loaded that way is an isolated document: it cannot see the host page's
# custom properties, so a ``var(--st-text-color)`` would fall back every time.
# Theme following is done instead with a ``prefers-color-scheme`` block in
# :data:`_CSS`, which *does* work inside an ``<img>``.
#
# The light values are Streamlit's own default light theme -- the one
# ``console/factory`` passes explicitly via ``--theme.*`` -- so the figure
# matches the page it sits on.
_INK = "#31333F"
_FONT = "system-ui, -apple-system, 'Segoe UI', sans-serif"
_SURFACE = "#FFFFFF"
_RULE = "rgba(49,51,63,0.18)"

_INK_DARK = "#FAFAFA"
_SURFACE_DARK = "#1A1C24"
_RULE_DARK = "rgba(250,250,250,0.22)"
_BELT_FILL = "#F0F2F6"
_BELT_FILL_DARK = "#262730"

_CSS = f"""
.cfbelt {{ font-family: {_FONT}; }}
/* The figure fills its column; the icon cog keeps its attribute size. A
   single `.cfbelt {{ width: 100% }}` would stretch the cog across the page. */
.cfbelt-fig {{ display: block; width: 100%; height: auto; overflow: visible; }}
.cfbelt-ico {{ display: inline-block; vertical-align: -0.3em; flex: none; }}
.cfbelt-name {{ font-size: 12.5px; font-weight: 600; letter-spacing: 0.07em; }}
.cfbelt-count {{ font-size: 17px; font-weight: 700; font-variant-numeric: tabular-nums; }}
.cfbelt-page {{ fill: {_SURFACE}; stroke: {_RULE}; stroke-width: 1.4; }}
.cfbelt-rule {{ fill: none; stroke: {_RULE}; }}
.cfbelt-body {{ fill: {_BELT_FILL}; stroke: {_RULE}; stroke-width: 1.4; }}
.cfbelt-ink {{ fill: {_INK}; }}
.cfbelt-hub {{ fill: {_SURFACE}; }}
.cfbelt-spoke {{ stroke: {_RULE}; fill: none; }}

/* Dark mode. This is the reason the colours above are literal: inside an
   img-loaded SVG a media query still works, but a host page's CSS custom
   property is out of reach. Station hues are status colours and stay put. */
@media (prefers-color-scheme: dark) {{
  .cfbelt-page {{ fill: {_SURFACE_DARK}; stroke: {_RULE_DARK}; }}
  .cfbelt-rule {{ stroke: {_RULE_DARK}; }}
  .cfbelt-body {{ fill: {_BELT_FILL_DARK}; stroke: {_RULE_DARK}; }}
  .cfbelt-ink {{ fill: {_INK_DARK}; }}
  .cfbelt-hub {{ fill: {_SURFACE_DARK}; }}
  .cfbelt-spoke {{ stroke: {_RULE_DARK}; }}
}}

@keyframes cfbelt-tread {{ to {{ transform: translateX({TREAD_PITCH}px); }} }}
@keyframes cfbelt-travel {{ to {{ transform: translateX({DOC_RUN}px); }} }}
@keyframes cfbelt-spin {{ to {{ transform: rotate(360deg); }} }}
@keyframes cfbelt-spin-rev {{ to {{ transform: rotate(-360deg); }} }}

.cfbelt-anim {{ animation-timing-function: linear; animation-iteration-count: infinite; }}

/* Rotation only. An SVG element's default transform-box is `view-box`, so
   `transform-origin` would resolve against the whole viewport and a cog would
   orbit the figure instead of turning on its own hub. `fill-box` + `center` is
   the element's bounding-box centre, which for these symmetric groups is their
   local origin. Translation is origin-independent and needs none of this. */
.cfbelt-rot {{ transform-box: fill-box; transform-origin: center; }}

/* Set on the root whenever no cycle is in flight. Pausing rather than removing
   the animation keeps the figure mid-stride, which reads as "stopped machine"
   instead of "no machine". */
.cfbelt-paused .cfbelt-anim {{ animation-play-state: paused; }}

@media (prefers-reduced-motion: reduce) {{
  .cfbelt-anim {{ animation: none !important; }}
}}
"""


def _style(css: str) -> str:
    """The stylesheet, wrapped so its contents cannot break the document.

    A data-URI SVG is parsed as **XML**, and XML gives ``<style>`` no special
    treatment -- its text is markup, so a single ``<`` or ``&`` anywhere in the
    CSS opens a tag or an entity and the whole image fails to load. That is not
    hypothetical: a prose comment in :data:`_CSS` mentioning an ``img`` tag in
    angle brackets did exactly this, and the console rendered a broken-image
    icon with no other clue.

    The CDATA delimiters are themselves wrapped in CSS comments
    (``/* <![CDATA[ */``). That is the long-standing dual-context idiom: an XML
    parser sees a CDATA section and stops interpreting markup, while a CSS
    parser sees two inert comments. So the same string stays valid whether the
    figure is inlined into HTML or loaded as an XML document.
    """
    return f"<style>/* <![CDATA[ */{css}/* ]]> */</style>"


def _esc(text: str) -> str:
    """Escape text destined for an attribute value or character data."""
    return (text.replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;").replace('"', "&quot;"))


def _svg_open(classes: str, view_w: int, view_h: int, label: str) -> str:
    return (
        f'<svg class="{classes}" viewBox="0 0 {view_w} {view_h}" '
        f'role="img" aria-label="{_esc(label)}" '
        f'xmlns="http://www.w3.org/2000/svg" preserveAspectRatio="xMidYMid meet">'
    )


def _page(x: float, y: float) -> str:
    """One page glyph, top-left anchored, with a folded corner and ruled lines."""
    body = (
        f"M0,3 a3,3 0 0 1 3,-3 h9 l8,8 v15 a3,3 0 0 1 -3,3 "
        f"h-14 a3,3 0 0 1 -3,-3 z"
    )
    lines = "".join(f"M4.5,{ly} h10" for ly in (13.5, 17.5, 21.5))
    return (
        f'<g transform="translate({x:.1f},{y:.1f})">'
        f'<path class="cfbelt-page" d="{body}"/>'
        f'<path class="cfbelt-rule" stroke-width="1.2" d="M12,0 v5 a3,3 0 0 0 3,3 h5"/>'
        f'<path class="cfbelt-rule" stroke-width="1.1" stroke-linecap="round" d="{lines}"/>'
        f"</g>"
    )


def _roller(cx: float, now: float | None) -> str:
    """An end roller: spokes rotating at belt speed, so the belt looks driven."""
    period = ROLLER_SECS
    delay = _phase(period, now=now)
    spokes = "".join(
        f'<line x1="0" y1="-{ROLLER_R - 4}" x2="0" y2="{ROLLER_R - 4}" '
        f'transform="rotate({angle})"/>'
        for angle in (0, 60, 120)
    )
    return (
        f'<g transform="translate({cx},{ROLLER_CY})">'
        f'<circle r="{ROLLER_R}" class="cfbelt-page" stroke-width="1.6"/>'
        f'<g class="cfbelt-anim cfbelt-rot cfbelt-spoke" style="animation-name: cfbelt-spin; '
        f'animation-duration: {period:.3f}s; animation-delay: {delay}"'
        f' stroke-width="1.6" stroke-linecap="round">{spokes}</g>'
        f'<circle r="2.6" class="cfbelt-rule" stroke="none" style="fill: currentColor; opacity: 0.45"/>'
        f"</g>"
    )


def _belt(now: float | None, token: str) -> str:
    """The belt body plus its scrolling treads, clipped to the body.

    :param token: Suffix for the clip-path id. Streamlit swaps a fragment's
        DOM rather than mutating it, so a replaced belt can briefly coexist
        with its replacement; two elements sharing one id would leave the
        survivor pointing at a removed ``clipPath`` and spill its treads.
    """
    period = TREAD_SECS
    delay = _phase(period, now=now)
    treads = "".join(
        f'<line x1="{x}" y1="{BELT_TOP + 3}" x2="{x}" y2="{BELT_BOT - 3}"/>'
        for x in range(BELT_X0 - TREAD_PITCH, BELT_X1 + TREAD_PITCH, TREAD_PITCH)
    )
    return (
        f'<clipPath id="cfbelt-clip-{token}">'
        f'<rect x="{BELT_X0}" y="{BELT_TOP}" width="{BELT_X1 - BELT_X0}" '
        f'height="{BELT_H}" rx="3"/></clipPath>'
        f'<rect x="{BELT_X0}" y="{BELT_TOP}" width="{BELT_X1 - BELT_X0}" '
        f'height="{BELT_H}" rx="3" class="cfbelt-body"/>'
        f'<g clip-path="url(#cfbelt-clip-{token})">'
        f'<g class="cfbelt-anim cfbelt-spoke" style="animation-name: cfbelt-tread; '
        f'animation-duration: {period:.3f}s; animation-delay: {delay}"'
        f' stroke-width="1.3" stroke-linecap="round">{treads}</g>'
        f"</g>"
    )


def _station(index: int, station: Station, count: int) -> str:
    """A station: a counted pill, a dashed drop line, and a tick on the belt."""
    cx = station_x(index)
    left = cx - PILL_W / 2
    text_y = PILL_TOP + PILL_H / 2 + 5
    return (
        f'<g transform="translate(0,0)">'
        f'<line x1="{cx:.1f}" y1="{PILL_TOP + PILL_H}" x2="{cx:.1f}" y2="{BELT_TOP}" '
        f'stroke="{station.hue}" stroke-width="2" stroke-dasharray="3 4" opacity="0.55"/>'
        f'<rect x="{left:.1f}" y="{PILL_TOP}" width="{PILL_W}" height="{PILL_H}" rx="9" '
        f'fill="{station.wash}" stroke="{station.hue}" stroke-width="1.3" opacity="0.98"/>'
        f'<text class="cfbelt-name" x="{left + 14:.1f}" y="{text_y}" '
        f'fill="{station.ink}">{station.status}</text>'
        f'<text class="cfbelt-count" x="{left + PILL_W - 14:.1f}" y="{text_y}" '
        f'text-anchor="end" fill="{station.ink}">{count}</text>'
        f'<rect x="{cx - 1.5:.1f}" y="{BELT_BOT}" width="3" height="9" rx="1.5" '
        f'fill="{station.hue}"/>'
        f"</g>"
    )


def _riders(pages: int, now: float | None) -> str:
    """The pages travelling the belt, evenly staggered around one lap."""
    if pages <= 0:
        return ""
    out = []
    y = BELT_TOP - DOC_H
    period = DOC_SECS
    for n in range(pages):
        delay = _phase(period, offset=n * (period / pages), now=now)
        out.append(
            f'<g class="cfbelt-anim" style="animation-name: cfbelt-travel; '
            f'animation-duration: {period:.3f}s; animation-delay: {delay}">'
            f'<ellipse cx="{BELT_X0 - DOC_LEAD + DOC_W / 2}" cy="{BELT_TOP + 1.5}" '
            f'rx="{DOC_W / 2 + 1}" ry="2" fill="{_RULE}" opacity="0.45"/>'
            f"{_page(BELT_X0 - DOC_LEAD, y)}"
            f"</g>"
        )
    return "".join(out)


def belt_svg(counts: dict[str, int], *, running: bool,
             pages: int | None = None, now: float | None = None) -> str:
    """The conveyor-belt figure.

    :param counts: Station counts, from :func:`counts_from_rows`.
    :param running: Whether a cycle is in flight. Drives the one thing motion
        is allowed to mean -- the belt is frozen when it is ``False``.
    :param pages: Pages to put on the belt. Defaults to the in-flight count,
        capped at 6 so a long backlog does not turn the belt into a solid line.
    :param now: Clock override, for deterministic tests.
    """
    riders = in_flight(counts) if pages is None else pages
    riders = max(0, min(6, riders))
    state = "" if running else f" {STOPPED_CLASS}"
    token = f"{int((time.time() if now is None else now) * 1000) % 1_000_000:06d}"
    label = (
        "Content pipeline conveyor belt. "
        + ", ".join(f"{s.status} {counts.get(s.status, 0)}" for s in STATIONS)
        + f". {riders} in flight, belt {'running' if running else 'stopped'}."
    )
    stations = "".join(
        _station(i, station, counts.get(station.status, 0))
        for i, station in enumerate(STATIONS)
    )
    return (
        _svg_open(f"cfbelt cfbelt-fig{state}", VIEW_W, VIEW_H, label)
        + _style(_CSS)
        + _belt(now, token)
        + stations
        + _riders(riders, now)
        + _roller(BELT_X0, now)
        + _roller(BELT_X1, now)
        + "</svg>"
    )


def cog_svg(*, size: int = 26, running: bool = True, now: float | None = None) -> str:
    """Two meshing cogs, turning while a cycle runs.

    Factory machinery rather than a generic throbber, and it stops dead when
    ``running`` is ``False`` -- including while a gate is waiting, where
    nothing is being computed. A turning cog above a parked session would be
    telling the operator the opposite of the truth.
    """
    teeth, r_out, r_in = 8, 11.0, 7.4
    step = 360.0 / teeth

    def cog(cx: float, cy: float, scale: float, keyframes: str, hue: str) -> str:
        spokes = "".join(
            f'<rect x="-1.9" y="-{r_out}" width="3.8" height="{r_out - r_in + 2.4:.2f}" '
            f'rx="1.3" transform="rotate({i * step:.1f})"/>'
            for i in range(teeth)
        )
        period = COG_SECS
        delay = _phase(period, now=now)
        direction = "cfbelt-spin" if keyframes == "fwd" else "cfbelt-spin-rev"
        return (
            f'<g transform="translate({cx},{cy}) scale({scale})">'
            f'<g class="cfbelt-anim cfbelt-rot" style="animation-name: {direction}; '
            f'animation-duration: {period:.3f}s; animation-delay: {delay}" fill="{hue}">'
            f'<circle r="{r_in}"/>{spokes}</g>'
            f'<circle r="3.1" class="cfbelt-hub"/>'
            f"</g>"
        )

    primary = "#FF4B4B"   # Streamlit's signature red, as factory passes it
    muted = "rgba(49,51,63,0.42)"
    state = "" if running else f" {STOPPED_CLASS}"
    return (
        f'<svg class="cfbelt cfbelt-ico{state}" viewBox="0 0 40 26" width="{size * 40 // 26}" '
        f'height="{size}" role="img" '
        f'aria-label="{"cycle running" if running else "cycle idle"}" '
        f'xmlns="http://www.w3.org/2000/svg">'
        + _style(_CSS)
        + cog(13, 13, 1.0, "fwd", primary)
        + cog(29.5, 16.5, 0.62, "rev", muted)
        + "</svg>"
    )


# ── the bits app.py calls ──────────────────────────────────────────────────


def data_uri(svg: str, *, b64: bool = True) -> str:
    """An ``<img>``-ready data URI for a complete SVG document.

    :param b64: Base64 rather than percent-encoding. Slightly larger, but it
        cannot be broken by a quote or a ``#`` in the markup, and the figures
        contain both.
    """
    if b64:
        blob = base64.b64encode(svg.encode("utf-8")).decode("ascii")
        return f"data:image/svg+xml;base64,{blob}"
    return "data:image/svg+xml," + urllib.parse.quote(svg, safe="")


def _img(svg: str, style: str, alt: str) -> str:
    """Wrap an SVG as a data-URI ``<img>``, which is what survives ``st.html``.

    **This indirection is not decoration -- inline SVG does not work here.**
    Streamlit sanitises ``st.html`` with DOMPurify under
    ``USE_PROFILES: {{html: true}}`` (see ``Html.*.js`` in the frontend bundle),
    which allows the HTML profile *only*: every ``<svg>``, ``<path>``,
    ``<rect>`` and ``<g>`` is stripped, and the lone ``ADD_TAGS`` additions are
    ``script`` and ``style``. An inline figure therefore arrives as a bare
    ``<style>`` block and nothing to style -- it renders as empty space, which
    is exactly how this was first found.

    ``img`` is in the HTML profile *and* in DOMPurify's ``DATA_URI_TAGS``, so a
    ``data:image/svg+xml`` source passes through untouched. The trade-off is
    that the SVG becomes an isolated document: no host theme variables (hence
    the literal colours above) and no JavaScript -- but declarative CSS
    animation and ``@media`` queries both run normally, which is all this needs.
    """
    return f'<img src="{data_uri(svg)}" alt="{alt}" style="{style}">'


def belt_html(counts: dict[str, int], *, running: bool,
              pages: int | None = None, now: float | None = None) -> str:
    """The belt figure, as markup ``st.html`` will actually keep.

    ``aspect-ratio`` is set explicitly because an SVG with only a ``viewBox``
    has no intrinsic size, and an ``<img>`` with no intrinsic size falls back to
    the 300x150 default -- a squashed belt in a 300px box.
    """
    svg = belt_svg(counts, running=running, pages=pages, now=now)
    alt = (
        f"Pipeline belt: "
        + ", ".join(f"{s.status} {counts.get(s.status, 0)}" for s in STATIONS)
    )
    return (
        '<div style="margin: 0.25rem 0 0.75rem 0">'
        + _img(
            svg,
            f"width: 100%; height: auto; aspect-ratio: {VIEW_W} / {VIEW_H}; display: block",
            alt,
        )
        + "</div>"
    )


def cog_html(label: str, *, running: bool = True, size: int = 26,
             color: str | None = None, now: float | None = None) -> str:
    """The cog with a label beside it, wrapped for ``st.html``.

    :param color: Label colour. Defaults to the theme's text colour; the caller
        passes a warning hue for the parked case, where the stopped cog and the
        amber label say the same thing twice on purpose.
    """
    svg = cog_svg(size=size, running=running, now=now)
    return (
        '<div style="display: flex; align-items: center; gap: 0.5rem; '
        f'font-family: var(--st-font, {_FONT}); '
        f'color: {color or "var(--st-text-color, " + _INK + ")"}">'
        + _img(
            svg,
            f"width: {size * 40 // 26}px; height: {size}px; flex: none; display: block",
            "cycle running" if running else "cycle idle",
        )
        + f'<span style="font-weight: 600">{label}</span>'
        + "</div>"
    )


def caption(counts: dict[str, int], *, running: bool) -> str:
    """The honest one-liner under the belt.

    The console is careful never to render a number it cannot stand behind (see
    ``dashboard.Totals``), and animation is a number too: it would be easy to
    read a moving belt as per-document tracking. This says what the motion is.
    """
    riders = max(0, min(6, in_flight(counts)))
    shown = f"{riders} page(s) on the belt" if riders else "belt empty"
    motion = ("moving -- a cycle is in flight" if running
              else "stopped -- nothing is running, so nothing is moving")
    unknown = counts.get("?", 0)
    tail = f" / {unknown} entr(y/ies) at a status the belt has no station for" if unknown else ""
    return f"{shown} (DRAFTED + APPROVED) / {motion}{tail}"
