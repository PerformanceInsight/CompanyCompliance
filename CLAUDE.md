# Compliance Insight

One platform, two separately licensed modules on a shared core: **Cadence Insight** (meetings, URL namespace
`cadence`, `/meetings/`) and **Company Compliance Insight** (namespace `compliance`, `/compliance/`).
App name (header on Home and Admin, `settings.APP_NAME`) is "Compliance Insight" (renamed Dec 2026 from "Cadence &
Compliance Insight"; `scripts/env_fixes.py` updates old .env files); module pages show the module name.
Owner: Johann Kruger (Simpology / Performance Insight). Approved design, UI flow and release 1 build plan are
Claude artifacts (design https://claude.ai/artifact/Q2uEYffBhzrehTkyQVY6UP, build plan
https://claude.ai/artifact/1vaPzRChd2qfBwzQPnAhbp, signed-off prototype https://claude.ai/artifact/NCtU2sBgzx78q5QE7aXwFX).
Read the design before changing the data model.

Started (Dec 2026) from Safety Compliance Insight (`SimpologyGroup/safety-compliance-insight`, "SCI"): security,
tenancy, licences, emails, scripts and look come from there. When in doubt, do it the SCI way.

## Stack and how to run

- Django 5.2, PostgreSQL 16, django-tenants, waitress, server-rendered templates + vanilla JS. Project package
  `insight_site`. Port **8003** (Cash Flow 8000, SCI 8001, Licensing 8002), database `company_insight`.
- Python: always `.venv/bin/python manage.py ...`.
- Tests: `.venv/bin/python manage.py collectstatic --noinput -v0 && .venv/bin/python manage.py test` (all must
  pass before a commit).
- Migrations: `makemigrations <app>`, then `migrate_schemas --shared` and `migrate_schemas --tenant`. Never plain
  `migrate`.
- Production (Ubuntu 24.04, `scripts/ubuntu/setup_ubuntu.sh`): `/opt/pi-company-insight`, system user `picompany`,
  systemd `pi-company` (waitress 127.0.0.1:18003), timers `pi-company-daily` 07:00 (`manage.py daily_jobs`) and
  `pi-company-backup` 22:30, Caddy `tls internal`. Hosting: Johann's office now, xneelo (SA) later. Keep the scripts
  working on Mac and Ubuntu.

## Multi-tenancy (most important rule)

- Every subscribing organisation is an **Account** with its own schema. One account holds many companies.
- `SHARED_APPS` (public): `accounts` (User, Account, Subscription, AccountMembership, SecurityEvent, 2FA), sessions.
  `TENANT_APPS`: `access` (groups, roles), `org` (core), `records` (documents, notifications, audit), `cadence`,
  `compliance`.
- Never query across accounts, never store an account's data in a shared table, never FK from a shared table to a
  tenant table. Tenant tables may FK to `accounts.User`.
- Business views use `@account_required` (`core.views`). Tests: `TenantTestCase`; class-level
  `override_settings` is not applied there, enable it in `setUp`. Create accounts from the public schema only.
- `manage.py create_account "Name" --schema name --company "Co (Pty) Ltd" --admin <username>`: makes the schema,
  first company, default groups/roles, a Person per member and the admin's company-admin role.

## Modules and licences (`core/modules.py`, `core/licence.py`, `core/plan.py`)

- `modules.MODULES`: key, product, app key (`settings.LICENSING_MODULES`, from `.env`), logo and the Person flag
  that gives access (`cadence_access`, `compliance_access`). The section's module decides brand and logo.
- One `Subscription` per account **per module** (unique `account, module`), filled only from PI - Licensing
  Service certificates (products `pi-cadence`, `pi-company-compliance`). Same rules as SCI: no licence = the
  module's free licence (`fall_back`); a lapse moves to free; never delete, never lock out. Over a limit = that
  module read-only (`ReadOnlyMiddleware` blocks POSTs only in that module's namespace; Admin stays open).
- Limits: `companies` (active companies, counted for every module) and `users` (active Person users with that
  module's access). Guards: `check_room` in pre_save signals on OrgNode and Person.
- Admin › Licence (`/admin/licence/`, url name `subscription`) is SCI's Subscription page per module: Check Now,
  counts, Organisation, Find Licences by Email (6-digit code), Use This Licence, Upload `.pilic`.
- `pi-license` is pinned to a commit of SimpologyGroup/pi-licensing-service. Do not change that repo from here.

## Shared core (`org`, `records`)

- Org tree `OrgNode` (materialised `path`, `depth`): release 1 levels company > business unit (`CHILD_LEVELS`);
  deeper levels later by adding a level, not a table. `subtree()`, `chain()`, `company`. Companies have a
  `CompanyProfile` (registration, country, year end, registered office) and use a `CountryPack` (ZA v1 in
  `org/country_packs.py`, versioned, loaded by migration 0002).
- Rules (`org/rules.py`): every setting is a `Rule` in `RULES`. `resolve(name, node)` = lowest level set → up the
  tree → country pack → default. `company_only` rules can't be set on a business unit. Add new settings there.
- Impact matrix (`ImpactMatrix`, `org/matrix.py`): 5×5 default, any size up to 6×6, labels and bands per company,
  business units may override. Saving makes a new version; ratings must store the version they used.
- People (`Person`): users (linked to a login) and external parties (no login, never counted, can't sign or hold a
  role). `hourly_rate` only with `org.view_rates` (Administrators). Invitations: `org/invite.py`, signed token
  that dies once the password is set or after `INVITE_DAYS`.
- Roles at levels (`RoleAssignment`: company admin, manager, compliance group) apply to the node and its subtree.
  App permissions still come from `access` groups/roles as in SCI (`access/setup.py`; run
  `manage.py refresh_default_roles` after adding models).
- Documents (`records.Document`): files under `media/<schema>/`, SHA-256 kept, versions chain (`replaces`), never
  deleted; served only by `records.views.download` after a permission and hash check.
- Notifications (`records/notify.py`): every email goes through `notify.send` and is logged; links are deep links
  `/go/<schema>/?to=/path` (`core.views.go`) so a user in several accounts lands in the right one.
- Audit (`records/audit.py`, `AuditEvent` append-only): signals log every change in `AUDITED_APPS`; hidden values
  (rates) log the field name only.

## Sending the agenda (`cadence/services.py`: `send`, `deliver`)

- Finalise and Send / Approve / Send Agenda Update only save the `AgendaVersion` (`delivery` pending) and answer;
  the calendar invite (Zoho/Microsoft) and the emails go out in a thread after the commit (`queue_delivery`), one
  version at a time per meeting (meeting row locked to claim it). The worker and daily jobs send versions left
  waiting over a minute (`deliver_waiting`) and mark one stuck "going out" 15 minutes as Failed (Send Again on the
  meeting page). Tests send straight away (`DELIVER_IN_BACKGROUND` is off under `manage.py test`).
- Slow buttons: put `data-busy="Sending…"` on the form (script in `core/base.html`): the button shows the text with
  a spinner and can't be pressed twice.

## Recording, transcripts and minutes (`cadence/recording.py`, `transcribe.py`, `minutes.py`, `minutes_views.py`)

- Recording only in the app, no extra window: for whoever runs a recorded meeting, `room.room` serves
  `room_shell.html` (the room in a same-origin iframe, `?in=1` or `Sec-Fetch-Dest: iframe`); the recorder lives in that
  outer page (`window.cadenceRec`), so the room's page loads never stop it. Meeting Starts Now arms it (the click is
  the browser's gesture: microphone, plus call audio in Chrome/Edge for online meetings) and it starts once the frame
  shows the meeting in progress; the room header shows Recording / Pause / Stop (Pause = end of a part, Resume =
  next part) and Start Recording only when it isn't recording. It mixes mic + shared call audio, uploads numbered
  5 s chunks (kept once; retries ignored). Stop or the meeting's end stops every track and closes the AudioContext (mic released); the
  recorder only updates its own meeting's room (`window.recMeeting`) and, once idle, leaves the shell when the frame
  moves to another page, so another meeting gets its own recorder. Stop or a new part joins them (`recording.finish`, missing numbers kept); the worker joins
  parts whose browser went away. Files under `MEDIA_ROOT/<schema>/recordings/`, only through `recording_file` (run
  only). ffmpeg (if installed) remuxes so the file has a duration. `delete_expired` (daily jobs) deletes audio after
  `recording_retention_months`; transcripts stay. Chunk counters are written with `.update()` (no audit per chunk).
- Transcription: AssemblyAI EU (`ASSEMBLYAI_*` in `.env`), polled (no webhook: the office server is not reachable),
  DELETE at the service straight after saving. Worker `manage.py cadence_worker` (systemd `pi-company-worker`,
  `scripts/ubuntu/install_worker.sh`, run by setup and update; start.sh on a Mac). Without a key parts wait.
- Review (no going back to draft): reviewers comment per point, optionally with suggested wording; the secretary
  accepts (suggestion applied at once) or rejects (reason required) once, then the comment is locked. Accepted plain
  comments are to-dos until the secretary changes the text in review (`minutes.edit`, with the comment) or marks
  them done; approval waits for all of them. Points changed in review keep `review_was` and show "Changed".
- Transcript page: a player for saved parts (`recording_file?play=1`, byte ranges for Safari and seeking, run only);
  clicking a transcript line plays from there.
- Minutes: `MinutesVersion` Draft → In review → Approved (chair) → Signed (chair, in-app: name, time, IP; or Zoho
  Sign) → sent with the transcript PDF; Reopen = next version, old Superseded. Draft v1 starts at close/adjourn
  (`services.close`). `content` is a snapshot from `minutes.build`; the secretary's text per point is kept on refresh.

## Resolutions (`cadence/resolutions.py`, `resolution_views.py`, register at `/meetings/resolutions/`)

- `Resolution` (company, meeting type = body + thresholds, ordinary/special, route meeting/written, wording with
  versions, `rules` snapshot) and `ResolutionVote` (per person and circulation, `weight` = 1 or voting rights).
- Meeting route: a decision with "requires a resolution" gets a draft (`from_decision`, from `services.save_item`;
  unticking withdraws the draft). Votes are recorded on the resolution page while the meeting is in progress
  (voters = key attendees in the room, externals never); threshold on votes cast (for + against). Amending after
  the vote clears it. The chair signs a passed one; the decision completes.
- Written route: signatories (need a login), circulate with a deadline, each agrees/disagrees once with an in-app
  signature; threshold against all signatories; Passed at once, Issue (or automatic at the deadline) = Signed;
  not passed at the deadline = Lapsed, can be circulated again. `resolutions.daily` runs in the worker and daily jobs
  (reminder 2 days before). Signed written ones are listed in the next same-body meeting's minutes (`noted_since`).
- Ordinary = more than %, special = at least % (meeting type, else company rule / country pack). Register numbers
  `RES-<year>-<nnn>` per company, given when signed (`next_number`, company row locked). Nothing is deleted.

## Company compliance (`compliance/services.py` rules, `views.py`, `admin_views.py`, `pack.py`)

- Design: Compliance requirements and alerts. `ComplianceType` per company (defaults in `pack.DEFAULT_TYPES`, made by
  `org.services.create_company` and migration 0002). `Requirement` at a company or business unit: type, responsible
  person (active user), optional extra alert group, frequency (`MONTHS`; once; ongoing = no due date), evidence kind
  (document, signed minutes of a meeting type, signed resolution, written confirmation). Never deleted (inactive).
- `Period`: one open period per requirement (constraint). Evidence (`Evidence`, never deleted) goes into the open
  period; Mark Complete needs evidence, no future date, and opens the next period from the OLD due date + frequency
  (or the date typed). Once = Done after completion; ongoing never completes (status from having evidence).
- Status (`with_status`, never stored): Overdue (past due), Due Soon (within the level's largest
  `alert_days_before`), Compliant; ongoing without evidence = No Evidence. Overdue and No Evidence are
  non-compliant; roll-up = the level and everything below ("x of y", `rollup`, `by_level`).
- Signed minutes (`cadence.minutes.sign` → `services.minutes_signed`) close requirements asking for that meeting
  type's minutes at the meeting's level or above; one meeting's minutes are used once per requirement.
- Alerts (`send_alerts`, from `daily` in `daily_jobs`): most urgent step reached (`step_for`), then daily (-N), once
  (-1) or none after the due date (rules `alert_days_before`, `alert_after_due`); to the responsible person, the
  COMPLIANCE_GROUP role holders at the level or above and the extra group; `AlertSent` per period+step+person, one
  email per person per run, deep links. Paused while the module is read-only or unlicensed.
- `record_day` (daily): `Snapshot` per level and `Incident` open/close; feed Days Compliant and the Incident Log.
- Country pack templates (`pack.ZA`, keys stored on requirements: never rename) only prefill New Requirement
  (`?template=`), with `suggest_due` from the company's year end. Not legal advice: keep descriptions short pointers.
- Permissions: module users see all requirements; add/change_requirement to add/edit; add_evidence or being the
  responsible person to add evidence and Mark Complete. Admin › Compliance (`compliance_setup`, no namespace).
- Evidence kind "report": `Requirement.report` (directors, securities, beneficial) made from the register on the
  requirement page (`reports.as_evidence`); the SA pack's register templates use it.

## Registers, reports and packs (`compliance/registers.py`, `reports.py`, `packs.py`, `register_views.py`)

- Design: Register and register entry, Party and ownership link. `Party` (natural person, company, trust, other;
  account-wide, never deleted); an account company is a party with `company` set (`party_for_company`). ID numbers
  and addresses need `compliance.view_party_details` (Administrators only by default, `access/setup.ADMIN_ONLY`;
  hidden in screens, PDFs and the audit log).
- Everything is dated, shown "as at" any day (`?at=`), nothing deleted: `DirectorEntry` (appointed / ceased; with an
  unsigned `resolution` it is pending and off the register until signed), `ShareTransaction` (issue / transfer /
  cancel; holdings = sum up to the day; `check_transaction` refuses a holding below zero on any later day and more
  than `ShareClass.authorised`). Every issue/transfer needs an approving resolution on the screen (choose one, Draft the
  Approving Resolution Now = written board resolution from `registers.draft_resolution`, or From Earlier Records
  `prior_record`); with an unsigned resolution it is pending (`registers.effective` leaves it out of holdings, issued
  and reports, but it still reserves shares in `check_transaction`), void once the resolution fails/lapses/is
  withdrawn; signing the resolution makes it effective and certificates follow (`certificates.resolution_signed`).
  Authorised/par/voting per class edited on `share_class_edit` (not below issued + pending issues), `OwnershipLink` (owners of trusts and OUTSIDE companies only, dated %).
- Ownership: account companies from the securities register (voting classes only), others from links.
  `tree` walks upward (loops stop), effective % = product along a path, summed over paths; beneficial owners =
  natural persons >= rule `beneficial_ownership_percent` (5). Organogram = the same tree.
- Report library (`reports.REPORTS`, keys stored on requirements and packs: never rename): directors, securities,
  beneficial, organogram, status, resolutions; `pdf()` and `flowables()` (reportlab, styles from cadence.minutes).
- Packs (`packs.make`, `Pack`): compliance pack = one PDF (cover, contents with page numbers, sections, every page
  stamped "Page n of N"); filing pack = separate PDFs / original files in a zip. File sections: signed resolutions
  and minutes in the period, latest evidence document per requirement; non-PDF/picture files are named in
  `Pack.notes`. Run Again = the form prefilled from a pack (`?again=`).
- Mandates register (`Mandate`, `MandateHolder`, `registers.mandates`, `/compliance/registers/mandates/`): bank
  mandates, delegations of authority, powers of attorney; limit, who must sign (any one, any two, all, signing groups
  described), in force from / ended; holders dated (natural persons, optional group A/B). With an unsigned resolution a
  mandate or holder is pending. End Mandate (`end_mandate`) also ends its holders. Account/reference numbers need
  `view_party_details`. Report key `mandates`, pack section, SA template `za_mandates_register`.
- Share certificates (`ShareCertificate`, `compliance/certificates.py`, `certificate_pdf.py`, `certificate_views.py`,
  Registers › Share Certificates): Companies Act s51 (company, holder, number and class, restriction on transfer, two
  signatories the board authorised; electronic signatures allowed). Holdings no live certificate covers are To
  Certify; Prepare picks two signatories (directors/alternates/secretary on the register with a login), each signs in
  the app (time, IP); the second signature numbers it (per company, after the highest number used, paper numbers on
  the register included) and stores the PDF as a Document. A new register line (post_save, `on_transaction`)
  cancels the seller's certificates (CANCELLED copy = next document version), withdraws drafts, and prepares drafts
  for the buyer and the seller's balance with the latest certificate's signatories. PDF: guilloche border, microtext,
  background from the code, QR to the public `/verify/<schema>/<code>/` (face details + valid/cancelled only);
  Check a Certificate matches an uploaded PDF by SHA-256. Replacing old paper certificates: To Certify shows the
  paper numbers typed on the register (`paper_numbers`); `replaces_paper` needs an authorising resolution
  (`ShareCertificate.resolution`, or Draft the Authorising Resolution Now = `draft_replacement_resolution`); signing
  waits until it is signed (signatories emailed then); optional scan of the old certificate kept with it; the PDF
  says "Replaces certificate No. N, which is cancelled". Never deleted.

## Zoho Sign (`cadence/zoho_sign.py`, `SignRequest`)

- Ordinary electronic signature (release 1); rule "advanced" adds TrustFactory (`allowed_cloud_provider_ids` [90]).
  Used when the rule `signature_minutes` / `signature_resolutions` is electronic/advanced AND the company connected
  Zoho Sign (Admin › Integrations, provider `zoho_sign` on `CalendarConnection`, own scopes, same Zoho app and
  redirect address as Zoho calendar). In-app signing stays alongside; one route at a time (an open request blocks it).
- One request = one PDF + the app's signature page (field placed in points from the top-left) to one signer: chair
  for minutes (`minutes.sign_zoho`: Zoho's signed PDF is the minutes PDF) and meeting resolutions
  (`resolutions.sign_zoho`); each signatory of a written one (sign = agree, decline = disagree, via `sign_written`).
  Signing in the app, issue, lapse or withdraw cancel open requests (recall). Never deleted.
- No webhooks (office server): the worker polls (`poll`, SIGN_CHECK_SECONDS), daily_jobs forces a check, pages have
  Check Now. Signed PDF and completion certificate are stored as Documents.

## Dashboards (`cadence/insights.py`, `insight_views.py`, `cadence/home.py`, `compliance/services.dashboard`)

- Nothing is stored for them: figures come from what meetings, items, snapshots and incidents already hold.
- Insights (`/meetings/insights/`, `cadence:insights`): meetings the user may see (`access.visible_meetings`) at the
  top-bar level and below, filter meeting type and period (6, 12 months, this year), compared with the period before.
  Held = closed (adjourned counted apart); man-hours and cost as stored by `services.close`; cost only with
  `org.view_rates` (else man-hours are charted). Days open = actions/risks/issues closed in the period, recorded →
  closed. By meeting type (overrun = actual − slot) and Biggest Levers (overruns, non-key attendees with no items in 3+
  of a type's last 5 meetings, coming meetings over `notify_over`).
- Attendance and Punctuality (`cadence:attendance`): from roll call; managers only (`access.is_manager`: manager or
  company admin role anywhere, `view_all_meetings`, superuser).
- Home manager view: for `is_manager` users; level = the top-bar level if they manage it, else their highest managed
  level (`managed_nodes`); figures, compliance "x of y", meeting cost (rates) or man-hours this month vs last, and
  open items filtered by Show (overdue/open/extreme and high risks), kind and responsible (`m_*` query params).
- Compliance page: `services.dashboard(node, since)`: compliant runs (history start or incident end → next incident
  start), days non-compliant per month (incident start up to, not including, its end; ongoing up to today), incidents
  with item counts, average days to resolve; Period filter 12 months / this year.


## UI rules

- Look = SCI + the signed-off prototype: CSS variables in `core/templates/core/_css.html` (light/dark, never
  hard-code a colour), `.card .btn .pill .tbl`, icons in `core/_icon.html`. Left menu on desktop, collapsible to
  an icon rail (`localStorage.side`); bottom tabs on phones. Level switcher in the header (`request.org_node`).
- Top bar: the Company picker (left, caption Company / Business Unit: the level inside the account) and the Account
  label (right, caption Account; a Switch link only for logins that may open more than one account). Keep both
  captions so the two are never mistaken for each other.
- `/admin/` is the customer's Admin area (our screens). Django admin is **Setup** at `/setup/`, for system
  administrators only.
- Proper case for page titles and column headings (`proper` filter, `core/templatetags/pi_text.py`). Plain, short
  South African English. App and module names come from settings (`APP_NAME`, `CADENCE_NAME`, `COMPLIANCE_NAME`).

## Working style

- Thin vertical slices (model → admin → screen → test); a test for every business rule and for account separation.
- GitHub: `performanceinsight/companycompliance` (private). Work on a branch with a pull request for Johann.
- Never commit `.env` or keys.
