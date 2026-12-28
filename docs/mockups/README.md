# Mockups

Static visual studies for [`../content_factory_console.md`](../content_factory_console.md).
No app code, no dependencies — each is a self-contained HTML file plus a PNG rendered from
it, so the layout can be argued over before anything is built against it.

## `content_factory_console.{html,png}`

The content_factory Streamlit operator console: preflight lights, dashboard, gate queue with
draft preview, run progress.

Styled to Streamlit's default light theme (Source Sans Pro, `#FF4B4B` primary, `#F0F2F6`
sidebar, `st.metric` / `st.dataframe` / `st.container(border=True)` treatments) so it
previews what the real widgets will give you.

Populated with the factory's **real state as of 2026-12-07** — the seven live `backlog.md`
entries with their true statuses and artifact coverage, and the actual 12,627-byte
`artifacts/drafts/contextual-policies.md` in the gate-1 preview. Real content is the point:
it is what demonstrates the layout survives a long title, a 12 KB draft in a preview pane,
and seven backlog rows at once.

The only invented values are the ones that cannot exist until the console runs: the session
id (`conv_8f3a1c…`), the loopback server URL, the elicitation age, and the progress rows.

## `content_factory_console_belt.html`

The two animated figures the console renders: the pipeline conveyor belt
(READY -> DRAFTED -> APPROVED -> PUBLISHED, with pages riding it) and the
status cogs. Generated, not hand-written -- regenerate with:

```bash
./.venv/bin/python examples/content_factory/console/preview.py
```

Unlike the other files here this is not a study of something unbuilt: it renders
through `belt.belt_html` / `belt.cog_html`, the exact strings the console hands
to `st.html`, and it uses the real `backlog.md` counts when it can read them. An
earlier version inlined the SVG instead, which looked perfect while the console
showed nothing at all -- inline SVG does not survive Streamlit's sanitiser. A
preview that exercises a different delivery path than the real thing is worse
than no preview.

No PNG companion: a still frame of an animation is not worth committing. Open
the HTML to see it move.

## `content_factory_console_coldstart.{html,png}`

The cold-start state: console running, Omnigent backend not. Shows that the dashboard still
works with the backend down (it reads disk, not the API), and that bringing the backend up is
a button in the page rather than a command you have to remember. Documented in Part 0 of the
plan.

## Regenerate the PNGs

From this directory, with Chrome installed:

```bash
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --headless --disable-gpu --hide-scrollbars \
  --force-device-scale-factor=2 \
  --window-size=1560,1430 \
  --screenshot=content_factory_console.png \
  "file://$PWD/content_factory_console.html"
```

For the cold-start view, swap both filenames and use `--window-size=1560,1180`.

`--force-device-scale-factor=2` gives the 2x (3120x2860) retina asset. Chrome prints
harmless `CVDisplayLinkCreateWithCGDisplay` and allocator warnings on macOS; ignore them and
check the PNG was written.

Adjust `--window-size` if you change the content height — Chrome clips to the viewport
rather than growing to fit, so a short window silently truncates the bottom panel.
