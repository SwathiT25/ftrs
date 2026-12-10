# S2 grid UI — testing guide

A practical walkthrough of every control on the page: what it does, how to use it, and what
counts as "working as intended" vs. a bug. Written for the testing team — for the technical
architecture (routes, schema, performance) see [README.md](README.md); for what each metric
means and its limits, see [METRICS.md](METRICS.md) (this guide also has short versions inline,
and every metric on the page now has a **hover tooltip** — look for the dotted underline under
a label).

## What this is

A map of news events, classified into a 13,14,15,16,17,18,19,20,22,23,24,25,26,27,28,29,30,31,32,33,34,35,36,37,38,39-category thematic taxonomy, plotted on a
zoomable grid. Pick a date and a category, see where matching events happened, click a place for
the news coverage behind it, and set up alerts to be notified when new matching events land.

## Opening it

```
http://<server-ip>:8130
```

If nothing loads, the server may not be running — ask whoever manages it, or see
[README.md](README.md#files) for the start command.

## Layout

Three panels, left to right:

| panel                   | what's in it                                                                                                                             |
| ----------------------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| **Left sidebar**  | filters (country/root code/event code), date picker, display toggles, alert setup, severity legend, click-through details, news coverage |
| **Center**        | the map itself                                                                                                                           |
| **Right sidebar** | the metrics panel — KPI tiles, charts, and detail tables for whatever is currently selected                                             |

On narrow/mobile screens the sidebars stack above/below the map instead of beside it.

## The map

- **Coloured dots** — one per distinct location. Colour = severity of the events there (see
  Legend below). Size = how many matching events are at that spot (bigger dot, more events).
- **Wider translucent ring (halo)** around a dot — events there are still *growing* (mention
  volume still rising), not settling down. Absence of a halo doesn't mean nothing is happening,
  just that it isn't still accelerating.
- **S2 grid cells** — the hexagonal-ish grid overlay, shaded by the mean severity of the events
  inside each cell. Zoom in/out and the grid resolution changes with it (coarser cells zoomed
  out, finer zoomed in) — the current cell size is shown bottom-left.
- **Borders and place-name labels** — country outlines always show; state/province outlines and
  labels only appear once you zoom in past a certain level (roughly city/state-visible zoom).
  If you're zoomed out and don't see state borders, that's expected — zoom in.
- **Street tiles (optional)** — a checkbox in the sidebar toggles a real street map background
  from an online tile provider. Off by default (everything else works fully offline); this is
  the *only* control on the page that reaches out to the internet.

**Clicking a dot** rings it and opens two things: the **events behind it** in the left sidebar
panel (below the legend), and the **news coverage** for those events further down. Clicking one
event row in that list narrows the news panel to just that event's coverage, and switches the
right-hand metrics panel to that single event's own numbers.

## Filters (left sidebar, top)

Three tick-lists, each with **all** / **none** shortcuts above it:

- **Country** — restrict to specific countries. Each entry shows how many matching events that
  country has on the selected day.
- **Thematic root codes** — the 39 broad categories (Protest, Sanctions, Maritime Security,
  etc.). Same per-day event counts shown.
- **Thematic event codes** — sub-codes under whichever root codes are ticked. This list is empty
  until you tick at least one root code — that's intentional, not a bug ("tick a root code
  first" is the expected placeholder).

**Nothing ticked in a list means "any"** for that dimension — an empty filter is a valid,
meaningful choice (e.g. leaving Country untouched means "every country"), not a broken state.
Ticking multiple items in one list is an OR; ticking across different lists (country AND root
code AND event code) is an AND.

The map, the charts, the alert system, and the news panel all read the *exact same* ticked
state — there is no separate "apply" step, everything updates live as you tick/untick.

## Date

- The date picker defaults to the **most recent day in the loaded data** — not today's real-world
  date, which may be well past what's been ingested. The hint text under the picker says which
  case you're in.
- `‹` / `›` step one day at a time; typing/picking a date jumps directly.
- **"All dates in window"** checkbox switches from one day to the entire loaded date range —
  useful for a big-picture view, slower to load (it's scanning far more data), and the root/event
  code lists' per-item counts change to reflect the whole window instead of one day.
- Root/event code lists **reload automatically** whenever the date changes, since which
  codes/counts are relevant can differ day to day.

## Display toggles

| toggle                | effect when off                                      |
| --------------------- | ---------------------------------------------------- |
| All dates in window   | back to single-day mode                              |
| S2 grid               | hides the shaded grid cells, dots stay               |
| Country / state names | hides all borders and place labels                   |
| Event dots            | hides the dots, grid cells stay                      |
| Growing only          | when*on*, only shows locations with a growing halo |
| Street tiles          | the only online/offline switch on the page           |

## Severity legend

Three tiers — **Normal (green)**, **Elevated (yellow)**, **Critical (red)** — with the exact
numeric cutoffs shown next to each (these come from the server, so if the underlying model is
ever retuned the legend updates itself, no page changes needed).

**Important for testing**: colour is **absolute**, not relative to your current filter. If you
filter down to just Protests, the map may look almost entirely yellow/red — that's correct,
protests genuinely score in that band under the severity formula; it does not mean the colour
scale is broken or needs to "rebalance" per filter.

## The metrics panel (right sidebar)

Three modes, automatically switched based on what you've clicked:

1. **Selection** (default) — KPI tiles + six charts for everything matching your current
   ticks, on the selected day (or window).
2. **Location** — click a map dot: the same-shaped charts narrowed to that one coordinate, plus
   a full table of that location's own stored metrics (all codes, not just what's ticked — the
   panel says so explicitly under the heading).
3. **Event** — click one event row in the left sidebar's event list: that single event's own
   numbers, plus its individual mention-decay curve.

A **"← back to selection"** link appears whenever you're in Location or Event mode, to return to
the top-level view.

**The timeline selector** (row of buttons like 1w/2w/1mo/3mo, appears above the charts in
Selection/Location mode) sets how far back the *charts* look, always ending on the date picker's
selected day — it does not change what the map shows, only the graphs' time window. It's hidden
in Event mode, since an event's own decay curve is its whole lifetime, not a windowed view.

**Every metric label with a dotted underline has a hover tooltip** explaining what it measures —
this was added specifically so the panel is self-explanatory without needing this document open
side by side. If a tile/row's meaning still isn't clear after reading the tooltip, that's worth
flagging — either the tooltip needs improving, or something's actually wrong.

## Alerts

The 🔔 icon (top-right of the sidebar header) and the **Alert trigger** section below the
filters, together:

1. **Setting up a rule**: tick whatever country/root codes/event codes you want to watch (same
   tick-lists as the map filter — there's no separate typing, the rule's name is generated
   automatically from what's ticked), choose a minimum severity, click **"Create alert from
   current selection."** The new rule appears in a list below the button.
2. **Testing a rule without waiting**: each rule has a **"test now"** button — fires it
   immediately against the most recent day of data, so you can verify it actually matches
   something without waiting for new data to land. A rule can only ever notify you once per
   matching event (repeated testing won't create duplicate entries for the same event).
3. **Notifications**: matches show up in the 🔔 dropdown — click the bell to open it, see recent
   alerts with a link to the source article for each. The red badge count is how many you
   haven't seen yet; **"mark seen"** clears it.
4. **Background checking**: separately from manual testing, the server checks all active rules
   automatically every 5 minutes against newly arrived data (not against old data already
   scanned).
5. **Deleting a rule**: the **"delete"** button on each rule card removes it (and stops it from
   firing again).

## News coverage panel

Appears at the bottom of the left sidebar once you've clicked a dot. Each headline links out to
the original article. Not every event has coverage listed here — an event needs a surviving
article reference in the data for this to populate; a location with events but no listed
articles is a real, expected state, not necessarily a bug.

## Things that are expected behavior, not bugs

- **A large share of events (roughly half) never appear on the map at all.** The underlying
  classification only maps events it can confidently assign a category to; unclassified events
  are excluded from this UI's universe entirely. This is a property of the classifier, not a
  filter you can turn off.
- **Some metrics are frequently blank** (tone z-score, acceleration, half-life, correlation) —
  each has a minimum sample-size requirement (stated in its tooltip) and shows blank rather than
  a misleading number when the location/event doesn't meet it.
- **State/country borders don't perfectly align pixel-for-pixel everywhere** — they come from
  independent data sources at different precisions; small (sub-visible-at-normal-zoom)
  discrepancies between adjacent regions from different sources are expected. A *large*,
  clearly-visible gap or a piece of territory that looks entirely detached is worth reporting.
- **The "Disputed (...)" entries** you may see in state-level tick-lists/labels are genuine
  administrative boundary ambiguities in the source data, not test data or errors.
- **`event_day` vs `Detected`** on an event's detail card can differ by a lot, sometimes years —
  the map and all date filtering use `Detected` (when GDELT coded it) only; `event_day` (what
  the article claims) is shown for reference but never drives anything.

## Reporting an issue

Include: the URL/filters/date at the time (a screenshot with the sidebar visible usually
captures this), what you expected vs. what you saw, and whether it's reproducible after a
hard refresh (Ctrl+Shift+R / Cmd+Shift+R) — the map/border data occasionally gets updated
server-side, and a stale browser cache can look like a bug that a refresh actually fixes.
