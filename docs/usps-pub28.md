# USPS Publication 28 — Reference Notes

This document records what is known about the edition of USPS Publication 28
that the `usps_data/` tables are based on, how that determination was made,
and what related USPS materials are archived here.

---

## Spec version used by this project

The `usps_data/` lookup tables (suffixes, directionals, states, unit
designators) were generated from LLM training-data knowledge of USPS
Publication 28 during the initial service implementation on 2026-02-20.
No specific edition of the publication was consulted or cited at the time.
Later additions (`routes.py`; the FM and Armed Forces rows of `states.py`)
were taken from a live fetch of the October 2024 edition — see
[Table verification](#table-verification-conducted-2026-04-09).

### Edition research (conducted 2026-03-03)

Attempts to determine the exact edition:

1. **USPS Postal Explorer** (`pe.usps.com/text/pub28/`) — HTML pages were
   accessible but did not surface a dated edition number in the page content
   retrieved.  The appendix page (`pub28apb.htm`) mentioned "January 2026" in
   maintenance-alert banner text, which appears to be a site-wide alert rather
   than a publication edition date.

2. **USPS Publication 28 PDF** (`pe.usps.com/cpim/ftp/pubs/Pub28/pub28.pdf`)
   — redirected to a maintenance page; direct download was unavailable at time
   of research.

3. **Cross-reference against USPS Addresses API v3** — The USPS Addresses API
   OpenAPI spec (v3.2.2 at research time; the archived
   `usps-addresses-v3r2_4.yaml` copy is v3.2.3, identical for this purpose)
   links to `pe.usps.com/text/pub28/28c2_003.htm` for secondary unit
   designator definitions, confirming Pub 28 is the normative reference for
   the API.  The spec `version` refers to the API revision, not the Pub 28
   edition.

### Current `spec_version` value

`usps_data/spec.py` sets `USPS_PUB28_SPEC_VERSION = "2024-10"`.

**Resolved 2026-04-09** — `pe.usps.com/text/pub28/welcome.htm` was accessible
and returned the edition string: "Publication 28 - Postal Addressing Standards
October 2024 PSN 7610-03-000-3688".  This is the current edition as of that
date.  `spec.py` has been updated accordingly.

### Table verification (conducted 2026-04-09)

The `usps_data/` tables were compared against the October 2024 edition via live
fetch of the Appendix pages:

| Table | Source | Result |
|---|---|---|
| `suffixes.py` | `pe.usps.com/text/pub28/28apc_002.htm` | All 189 primary entries match. Our file includes additional input aliases (common misspellings/variant spellings) that are not in Pub 28 — these are expected as input normalizers. |
| `units.py` | `pe.usps.com/text/pub28/28apc_003.htm` | All 25 designators match. Pub 28 misspells "Hanger" (should be "Hangar") — our file uses the correct spelling; abbreviation `HNGR` is correct either way. We include `#`/`NUMBER`/`NUM`/`NO`/`BLD`/`UN` aliases not in Pub 28 for input normalization, plus plural/misspelt variants seen in prod (`BLG`, `FLR`, `FLOORS`, `SUITES`, `STES`, `SUTE`, `UNITS`; GH #286). |
| `directionals.py` | Pub 28 Appendix C | N, S, E, W, NE, NW, SE, SW — complete set confirmed. |
| `states.py` | Pub 28 Appendix B (`pe.usps.com/text/pub28/28apb.htm`) | All 50 states + DC + 8 territories / freely associated states (AS, FM, GU, MH, MP, PW, PR, VI) + 3 Armed Forces "states" (AA, AE, AP). FM and AA/AE/AP were added 2026-10-08 after a live fetch of Appendix B (GH #299); AE's spelled-out aliases (`ARMED FORCES EUROPE` / `MIDDLE EAST` / `CANADA`) follow Appendix B's "Europe, the Middle East, and Canada". |
| `routes.py` | Pub 28 §241, §244, §251, §253, §281, §283 (`28c2_021`, `_024`, `_027`, `_029`, `_036`, `_038`) | Added 2026-10-08 (GH #298) from a live fetch. Pub 28 forms: `RR` (not RURAL; RFD and RD → RR), `HC` (not HIGHWAY CONTRACT, ROUTE or STAR ROUTE), `PO BOX` (CALLER, FIRM CALLER, BIN, LOCKBOX, DRAWER → PO BOX). Input aliases not in Pub 28 (`RURAL RT`, `HCR`, `POB`, `P O BOX` …) normalize as in `units.py`; §283 lists only the bare designations, so prefixed and two-word variants are input aliases too (GH #304). usaddress tags `PO DRAWER`, `CALLER BOX` and `LOCK BOX` as a box; it splits `P O DRAWER`, `POST OFFICE DRAWER` and `FIRM CALLER BOX` across fields, and those reach the map only through parse recovery (`_recover_split_box_designation`). It also folds a one-word name before any designation into the box type (`ACME PO BOX`, `ACME LOCK BOX`); `_recover_name_from_box_type` moves the name to the recipient so the designation can map (GH #307). A bare `BOX` is not mapped: it is also a route box. |

**Conclusion:** `usps_data/` tables are consistent with the October 2024 edition.
No missing or incorrect abbreviations found.

---

## USPS Addresses API v3 — model notes

Archived: `docs/usps-addresses-v3r2_4.yaml` (OpenAPI 3.0.1, API version 3.2.3)
Source: `https://developers.usps.com/sites/default/files/apidoc_specs/addresses-v3r2_4.yaml`
Retrieved: 2026-07-02 (r2_3/v3.2.2 retrieved 2026-03-03; r2_3→r2_4 diff is
doc-example fixes only — no endpoint/param/schema changes)

Live in production: `docs/usps-addresses-v3r2_5.yaml` (Enhanced, API version 3.3.1), the only spec the
portal links as of 2026-12-28. It replaced the `enhanced-addresses-v3r2.yaml` copy; the two differ only
by a spelling fix in one example's name.

### Key fields in the USPS API response (`DomesticAddress` / `Address`)

The USPS API uses these field names for its standardized address output:

| USPS API field | Our field | Notes |
|---|---|---|
| `streetAddress` | `address_line_1` | Primary street line |
| `streetAddressAbbreviation` | — | Abbreviated form; read-only |
| `secondaryAddress` | `address_line_2` | Unit/suite/apt |
| `city` | `city` | |
| `cityAbbreviation` | — | Read-only |
| `state` | `region` | 2-char code |
| `ZIPCode` | `postal_code` (5-digit part) | Pattern: `\d{5}` |
| `ZIPPlus4` | `postal_code` (plus-4 part) | Pattern: `\d{4}` |
| `urbanization` | — | Puerto Rico only |
| `firm` | — | Business name; not currently modelled |

The USPS API also returns:
- `additionalInfo` — `deliveryPoint`, `carrierRoute`, `DPVConfirmation`,
  `DPVCMRA`, `business`, `centralDeliveryPoint`, `vacant`
- `corrections` — array of correction codes (e.g., `32` = needs apt number)
- `matches` — array of match codes (e.g., `31` = exact match)
- `warnings` — array of warning strings

### Observations relevant to our models

- The USPS API splits ZIP into `ZIPCode` (5-digit) and `ZIPPlus4` (4-digit)
  separately, whereas we combine them as `XXXXX-XXXX` in `postal_code`.
  Splitting may be worth considering if we ever integrate with the USPS API
  directly.

- `DPVConfirmation` (`Y/D/S/N`) and the correction/match arrays would be
  natural additions to our `StandardizeResponseV1` if we route through the
  USPS API for verification in a future version.

- The `firm` field (business name, max 50 chars) maps to usaddress's
  `Recipient` tag, which we currently expose as `recipient` in the components
  dict but do not surface as a top-level response field.

- `urbanization` (Puerto Rico) is not currently modelled; it would be needed
  for full PR address support.

---

## Pub 28 sections referenced in this codebase

| Section | Topic | Referenced in |
|---|---|---|
| §232 | Dual/range addresses | `services/parser.py` |
| §354 | Parentheses not valid in standardized addresses | `services/parser.py`, `services/standardizer/` |
| Appendix C1 | Street suffix abbreviations | `usps_data/suffixes.py` |
| Appendix C2 | Secondary unit designators | `usps_data/units.py` |
| Appendix B | State abbreviations | `usps_data/states.py` |
| §24, §25, §28 | Rural route, highway contract, PO Box formats | `usps_data/routes.py` |
| Appendix E/F | Directional abbreviations | `usps_data/directionals.py` |
| Appendix H | Designators that never require an identifier | `services/parser.py` (`_NO_ID_DESIGNATORS`) |
