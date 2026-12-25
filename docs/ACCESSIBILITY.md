# Address Validator — Accessibility

What the admin dashboard (`/admin/*`) must do for people who use a keyboard, a screen reader or high zoom, and what checks each rule. The `ensuring-accessibility` skill reads the contract below; its `style` mode keeps this file current.

Contrast, focus styles, touch targets, ARIA patterns, icons and semantic HTML are in [STYLE.md → Accessibility](STYLE.md#accessibility--wcag-22-aa). This file adds the rules STYLE.md doesn't have, and never repeats one it does.

## Contract

`read-contract.sh` parses the block between the markers (`--help` gives the grammar). Keep it to `- key: value` lines.

<!-- a11y:contract -->
- target: WCAG 2.2 AA
- surface: jinja
- surface: htmx
- exclude: .skills/doctor.sh
- exclude: infra/
- exclude: scripts/
- guard: lint | ship | uv run pytest --no-cov tests/a11y/test_a11y_static.py
- guard: render | ship | uv run pytest --no-cov tests/a11y/test_a11y_render.py
- manual: docs/ACCESSIBILITY.md#manual-checks
<!-- /a11y:contract -->

- **Excluded:** operator shell scripts, run by whoever maintains this VM. They are not a product surface (#500).
- **No browser tier:** this VM has no Chromium and no swap, and the dashboard is an internal tool. Contrast, focus and swaps are therefore checked by hand, except sparkline colours (`test_sparkline.py`) and field borders (`test_admin_a11y.py`).
- **Copies:** `a11y_html.py` and `test_a11y_*.py` in `tests/a11y/` come from the skill. Never edit them: `check-copies.sh` compares them. This repo's part is `conftest.py` there, and `test_other_states.py`, which covers what `render` can't: empty lists and the 503 page.
- **A new admin page** is picked up from the router. If its path has a parameter, add a value to `_PARAMS` in `tests/unit/routers/admin/_admin_pages.py`, and mock its queries there.

## Rules

### Names

| Rule | Criterion | Checked by |
|---|---|---|
| Every form control has a `<label for>`, a wrapping `<label>` or an `aria-label`. A placeholder is not a label | 1.3.1, 4.1.2 | `lint`, `render` |
| A control repeated down a table or list names its row, and keeps its visible word first: `aria-label="Reject 123 Main St"` | 2.4.6, 2.5.3 | `test_admin_a11y.py` |
| No `title` attribute carries information: keyboard and touch users never see it. Use visible text, or an `sr-only` span | 1.3.1, 4.1.2 | `lint` |
| Text that is cut off with `truncate` can be read in full without a mouse | 1.3.1, 2.1.1 | `test_admin_a11y.py` |
| An `id` rendered in a loop carries the row's key, such as `raw_hash` | 1.3.1, 4.1.2 | manual |

### Structure and state

| Rule | Criterion | Checked by |
|---|---|---|
| Every column header is `<th scope="col">` | 1.3.1 | `test_admin_a11y.py` |
| State is shown in words, not by colour or symbol alone | 1.4.1 | manual; validation results: `test_admin_a11y.py` |
| The current page's nav link has `aria-current="page"` | 1.3.1, 1.4.1 | `test_admin_a11y.py` |
| A group of checkboxes has a group name: `role="group"` with `aria-labelledby`, or `<fieldset>` | 1.3.1 | `test_admin_a11y.py` |

### Page changes and swaps

| Rule | Criterion | Checked by |
|---|---|---|
| Links and forms that change page load a whole page: no `hx-boost`, and no `hx-target="body"`. The browser then moves focus, announces the page and re-runs its scripts | 2.4.3, 4.1.3 | `test_admin_navigation.py` |
| Back loads a whole page: htmx's history cache is off (`htmx-config` in `base.html`) | 2.4.3, 4.1.2 | `test_admin_navigation.py` (the setting only) |
| An HTMX swap replaces the results region, never the control that has focus. Reject, Reset and Save still break this: see [Known gaps](#known-gaps) | 2.4.3 | manual |

## Known gaps

Tracked in [#509](https://github.com/CannObserv/address-validator/issues/509):

- `aria-live` is on `<main>`, so a swap can read out the whole results area (4.1.3).
- Reject, Reset and Save lose keyboard focus: each swaps the button that was pressed (2.4.3).
- A failed HTMX request tells nobody, and a failed plain form shows raw JSON (3.3.1, 4.1.3).
- Text contrast has no test.

## Manual checks

No guard runs these. A check nobody did is reported as **not done**.

| The change adds or restructures | Check |
|---|---|
| A form or field | Keyboard and screen reader, on that form |
| A table or row action | Screen reader on the table, keyboard on the actions |
| A swap or live region | Screen reader: one sentence is announced, and focus stays put |
| The header or mobile menu | Keyboard: opens, Escape closes it, focus returns to the button |
| Colour classes | Contrast in light and dark mode, including hovered rows |

VoiceOver with Safari and NVDA with Firefox or Chrome are the free screen reader pairs.
