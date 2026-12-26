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
- **No browser tier:** this VM has no Chromium and no swap, and the dashboard is an internal tool. Focus and swaps are therefore checked by hand. Contrast is tested from class names, not pixels: text (`test_admin_contrast.py`), sparkline colours (`test_sparkline.py`) and field borders (`test_admin_a11y.py`).
- **Copies:** `a11y_html.py` and `test_a11y_*.py` in `tests/a11y/` come from the skill. Never edit them: `check-copies.sh` compares them. This repo's part is `conftest.py` there, and `test_other_states.py`, which covers what `render` can't: empty lists, failures and the 503 page.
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
| Every column header is `<th scope="col">` | 1.3.1 | `lint` (any valid `scope`), `test_admin_a11y.py` (that it is `col`) |
| State is shown in words, not by colour or symbol alone | 1.4.1 | manual; validation results: `test_admin_a11y.py` |
| The current page's nav link has `aria-current="page"` | 1.3.1, 1.4.1 | `test_admin_a11y.py` |
| Text is at least 4.5:1 on what it sits on, in both themes and on a hovered row. The test reads Tailwind class names, so a colour set any other way isn't checked. Its docstring lists the rest it can't see | 1.4.3 | `test_admin_contrast.py` |
| A group of checkboxes has a group name: `role="group"` with `aria-labelledby`, or `<fieldset>` | 1.3.1 | `test_admin_a11y.py` |

### Page changes and swaps

| Rule | Criterion | Checked by |
|---|---|---|
| Links and forms that change page load a whole page: no `hx-boost`, and no `hx-target="body"`. The browser then moves focus, announces the page and re-runs its scripts | 2.4.3, 4.1.3 | `test_admin_navigation.py` |
| Back loads a whole page: htmx's history cache is off (`htmx-config` in `base.html`) | 2.4.3, 4.1.2 | `test_admin_navigation.py` (the setting only) |
| An HTMX swap never replaces the control that was pressed, or a field someone may be typing in. Reject and Reset swap the status label; Save swaps nothing | 2.4.3 | `test_admin_status_line.py` (the markup), manual |
| `#page-status` in `base.html` is the only live region. It is always in the page, empty until used, and outside every swap target. Never hide it: a live region that appears with its text may not be read out | 4.1.3 | `test_admin_status_line.py` |
| Every swap someone asks for says one sentence there: the response includes `_announce.html` with a `sentence`. Only swap responses include it, never a page, or the id is there twice | 4.1.3 | `test_admin_status_line.py` |
| The status line never hides the control that was just pressed: `status.js` scrolls it clear | 2.4.11 | `status.test.js`, manual |

### Failures

| Rule | Criterion | Checked by |
|---|---|---|
| A failed HTMX request says "Failed:" and what became of the change, in the status line. Requests time out after 15 seconds, because htmx's default is never. Paths under `/admin/_partials/` stay quiet: they load by themselves | 3.3.1, 4.1.3 | `status.test.js`, `test_admin_navigation.py` (the timeout) |
| A signed-out HTMX request gets a 401, never a redirect: htmx would swap in the login page | 3.3.1 | `test_admin_status_line.py` |
| A form with typed fields comes back with each error beside its field and what was typed. The first wrong field takes focus | 3.3.1, 3.3.3 | `test_admin_error_pages.py` |
| Any other failure shows `error.html`: a sentence and a way back, never JSON. `HTTPException(detail=…)` in an admin view is therefore a sentence for the reader | 3.3.1 | `test_admin_error_pages.py` |

## Manual checks

**Descoped since 2026-12-25: every keyboard and screen-reader check below.** Nothing here can run them automatically, so they don't hold up an issue or a release. Report them as **descoped (gregoryfoster/skills#888)**, never as passed. They come back when that issue ships an automated way to run them, and #509's are run first.

The contrast check still applies. No guard runs it, and if nobody did it, it is reported as **not done**.

| The change adds or restructures | Check |
|---|---|
| A form or field | Keyboard and screen reader, on that form |
| A table or row action | Screen reader on the table, keyboard on the actions |
| A swap or live region | Screen reader: one sentence is announced, and focus stays put |
| The header or mobile menu | Keyboard: opens, Escape closes it, focus returns to the button |
| Colour not set by a Tailwind class, placeholder text, borders, focus rings | Contrast in light and dark mode, including hovered rows |

VoiceOver with Safari and NVDA with Firefox or Chrome are the free screen reader pairs.
