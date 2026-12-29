# Skill: dashboard
Use for data dashboards, trackers, stats/analytics pages.
- Top row: 3-5 KPI cards (big number, label, delta vs previous, sparkline).
  Numbers formatted (toLocaleString, units, % with 1 decimal).
- Charts: canvas or SVG drawn by code, axes + labels + legend, tooltips on
  tap/hover, empty/loading/error states. Never a chart with no labels.
- Data honesty: keyless API or clearly-labeled sample data with date;
  show last-updated time; stale data warns instead of pretending live.
- Filters/range controls actually re-render; table below chart with
  sortable columns on desktop, stacked rows on phone.
- Color: one accent + semantic green/red only for deltas; dark text on
  light or vice versa with real contrast; no gradient cards.
Forbidden: invented live data, unlabeled axes, KPI numbers that never
change when filters change, horizontal scroll on phone.
