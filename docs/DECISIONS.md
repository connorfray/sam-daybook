# Decisions made while preparing the public copy

SAM Daybook began as a private tool built for one team. This file records the choices made when it was turned into a public, employer-neutral project. Each entry says what was decided and why, so the owner can revisit it.

## Names and examples

1. **One made-up company for every example.** Tests, front-end mocks, docs and the demo use Larkfield Group and its vendors, products and people from `scripts/demo/company.json`, the file shared by the demos of the SAM family. Internal people use `larkfield.example` mail addresses and vendor people `<vendor>.example`.
2. **Short, one-word vendors in tests.** Most tests tag vendors as `@Name`, and the front-end layout checks were drawn for short names, so tests and mocks use the company's short one-word vendors (Voxmere, Lowmoor, Driftline, Mossgate, Lumenfold and others). A test person's employer therefore does not always match `company.json` (for example Caleb Nwosu appears as a Voxmere contact in tests). The demo seed follows `company.json` exactly.
3. **A few extra made-up names where a test needs a shape the company file does not have.** Three more internal people (Rosa Mendel, Stefan Gallo, Jonas Shaw), the alias words Talmere and Clover (a former name used as an alias), TessalyInfo (a name that starts like another), Tide and Tide Inc (a short name inside a longer one, for word-boundary matching), and the token-shape examples T-Works, B&K and 4x4. Existing placeholder names (Pat Lee, Dana Cruz, Robin Hale, Bo Chen, Acme, Zeta, Newco) were kept.
4. **Seed topics are neutral.** The acceptance profile seeds Cloud suite rollout, AI tools intake, Helpdesk, Receipts and expenses, Tooling and trackers, and Team check-ins. The real profile still seeds none.

## Behavior changes

5. **Alias groups are profile data, not code.** The hard-coded table of vendor alias groups is gone. A profile carries `alias_groups`; the real profile has none, and the acceptance and test profiles use made-up examples (`config.ACCEPTANCE_ALIAS_GROUPS`). A real user adds aliases on a vendor's page or in Settings, Categories. Effect: a new real database no longer gets any alias automatically.
6. **Tracker column names are generic.** Six optional columns of the renewals tracker, which had one team's own headers, are now Business Owner, Quarter Due, Renewal $, Buyer, Contract Owner and Ticket Updated?. Only `Title` and `End Date` are required, and the columns that drive behavior (`Renewal Status`, `PO Issued?`, `Notice Required for Non-renewal?`, `Non-renewal Notice By`) kept their names. Effect: a workbook with the older optional headers still loads, but those columns do not show in a row's details until its headers are renamed. Since then SAM Runway's header names are read as aliases of these (`feed.TRACKER_ALIASES`, CONTRACTS section 8), so a Runway tracker shows every column.
7. **The tracker file pattern is generic.** When the configured tracker is missing, the app offers the newest `Renewals_Tracker*.xlsx` in its folder (it was a pattern tied to one team's file name). SAM Runway's `CURRENT*Renewals*Tracker*.xlsx` is offered beside it (`feed.TRACKER_GLOBS`).
8. **The second word for the internal side is "Customer".** A person's side stored or typed as Customer (any casing), or as the organization named in Settings, reads as Internal. It replaces an organization's name that older private copies stored. Effect: a database from such a copy would show those people with that name as their side until edited, unless the same name is set as the organization in Settings.
9. **Private terms for the drive check come from a file.** `scripts/bundle_check.py` reads the text that must not travel from an untracked `private_terms.txt` in the app folder (one term per line). Without the file it looks for no text. `.gitignore` lists the file.
10. **A demo profile.** `--profile demo` keeps everything under `_demo` and listens on port 8791. `scripts/seed_demo.py` builds it and stores the demo's user name, organization and fiscal year as settings, so no made-up name sits in the app's own files. Port 8767 was the first choice, but another program on the owner's PC already listens there.

## What was removed, and what was kept

11. **Removed:** the internal plan, the acceptance and USB acceptance records, the release notes tied to private storage, and the third-party skills folder. None is needed to use or build the app.
12. **Kept, after scrubbing:** `SPEC.md` (rewritten from a first-person build brief into a product specification; section numbers are unchanged because the code cites them), `docs/CONTRACTS.md`, the USB and .zip build (`scripts/build_usb.py`, `build_runtime.py`, `bundle_check.py`, `usb/`), which is generic, and the acceptance run (`scripts/acceptance_run.py`, `setup_acceptance.py`, `time_shortcut.ps1`).
13. **Kept, but a candidate for removal:** `scripts/pin_settings.py` with `tests/test_pin_settings.py`. It stores a copy's old code defaults as settings before an upgrade changes them. It was a one-time migration aid; it stays because its tests are part of the suite. Its organization step now uses example values (`VALUES_ORG`, `EXAMPLE_SERVICENOW`) that a user must edit.
14. **Comments name no plan.** References to the private plan (task numbers, decision numbers, review rounds, dated amendments) were taken out of comments, docstrings and docs. Dates that remain are test data under the pinned test clock.
15. **Lint tests were generalized, not deleted.** The copy lint now checks developer jargon only. The check that no shipped file names an organization now looks for the fixture company's name. The check for personal text in shipped files now looks for the builder's private terms and the fixture company's people.

## Open for the owner

- **License.** None chosen, so there is no LICENSE file and the README says all rights are reserved.
- **`pin_settings.py`** (item 13): keep or delete with its tests.
- **Old data** (items 6 and 8): only matters if a database or tracker from the private copy is ever brought to this version.
- **Signing.** A copy built with `build_usb.py` is not signed.
