# Cadence & Compliance Insight

One web app, two modules, each with its own licence:

- **Cadence Insight**: meetings (agendas, roll call, decisions, actions, risks, minutes, resolutions).
- **Company Compliance Insight**: statutory compliance (requirements, registers, filing packs, alerts).

Both share one core: accounts, companies and business units, people, groups and roles, rules, the impact matrix,
documents, notifications and the audit history. Part of the Performance Insight family, built on the same
foundations as Safety Compliance Insight.

## Start it on a Mac

    ./scripts/setup_mac.sh      # once: PostgreSQL, Python, database, your administrator login, first account
    ./scripts/start.sh          # every time: opens on http://localhost:8003

Settings live in `.env` (copied from `.env.example`). Leave `EMAIL_HOST` empty and emails (invitations,
password resets) are printed in the Terminal instead of sent.

## First steps in an account

Sign in, then open **Admin**. The set-up checklist there walks you through it:

1. **Organisation**: check the company's details (registration number, country, year end) and add business units.
2. **People**: invite colleagues by email (they set their own password from the link) and add external parties
   (auditors, advisers) who attend meetings but do not sign in.
3. **Groups and roles**: put people in groups, make someone a company admin or manager at a company or business unit.
4. **Impact matrix**: 5 × 5 by default, up to 6 × 6; set per company, business units can use their own.
5. **Rules**: alert days, resolution thresholds, meeting buffer and more; South African defaults, changed per
   company or business unit.
6. **Security**: make two-step sign-in required for everyone in the account.
7. **Licence**: one licence per module. Without one, each module runs on its free licence.

## Meetings: recording, transcript and minutes

Recording starts by itself when whoever runs the meeting clicks **Meeting Starts Now** (the browser asks once for
the microphone). For Teams or Zoho Meeting in a browser tab, Chrome or Edge also ask for the call: pick the tab and
tick "Share tab audio" (Safari records the room microphone only). The room header shows Recording with Pause and
Stop; closing the meeting stops and saves it. The app must be opened on its https address. The worker sends the audio to AssemblyAI (EU),
saves the transcript here and deletes the copy there (set `ASSEMBLYAI_API_KEY` in `.env`). Recordings are deleted
after the company's retention period (12 months by default, up to 18); the transcript stays.

Closing the meeting starts the draft minutes. The secretary tidies the text, sends them for review, deals with the
comments; the chair approves and signs; then **Send** emails the signed PDF with the full transcript attached.

## Company compliance

**Compliance** shows the company chosen in the top bar (or one business unit): Compliant or Non-Compliant, "2 of 55
requirements non-compliant", each business unit, and every requirement with its due date and status. Add your own
requirements, or start from the South Africa pack under **Admin › Compliance** (annual return, beneficial ownership,
EMP201, VAT, B-BBEE and more: each opens New Requirement filled in, with a suggested due date to check).

Each requirement has a responsible person, a frequency, a next due (or expiry) date and the evidence that closes
it. Upload the evidence and click **Mark Complete**: the next due date follows from the frequency. Signed minutes of
the chosen meeting type (e.g. Board) close a requirement by themselves. Alerts go out at 07:00: 60, 30, 14 and 1 day
before the due date, then daily once overdue (change the days in **Admin › Rules**), to the responsible person, the
compliance group of the level and any group named on the requirement.

## Registers, reports and packs

**Registers** holds the directors register, the shareholders and shares (securities) register, the beneficial
ownership register and the ownership organogram of the company in the top bar, each "as at" any date. People and
entities are recorded once under **Parties**. Record share issues and transfers, and for a trust or an outside
company who owns or benefits from it: effective ownership is worked out through every path, and natural persons at
or above 5% (a rule in Admin › Rules) are the beneficial owners. ID numbers and addresses show only to
Administrators.

**Reports & Packs** prints any register or the compliance status as PDF, and builds a compliance pack (one PDF with
cover, contents and page numbers: registers, signed resolutions and minutes, current evidence) or a filing pack for
CIPC (separate PDFs in a zip). **Run Again** makes next year's pack with the same choices.

## Security

The same as Safety Compliance Insight: lock-out after repeated wrong passwords, sign-out when idle, two-step
sign-in (authenticator app, passkeys, backup codes), optional per person or required for the whole account, and a
security log of sign-ins. Every change to the organisation, people and rules is kept in the change history.

## HTTPS

`./scripts/setup_https.sh` switches the Mac to HTTPS (Caddy with its own certificate). Each computer or phone
must trust the certificate once; the script says how.

## On the Ubuntu server

    sudo ./scripts/ubuntu/setup_ubuntu.sh <server-name or IP> [--port 8003] [--restore <folder>]
    ./scripts/ubuntu/update.sh          # later updates, as yourself (not sudo)

With `--port` the app is `https://<IP>:<port>` (for a server shared with other apps; check free ports with
`sudo ss -ltnp`). The app runs in `/opt/pi-company-insight` as the service `pi-company`, with the worker `pi-company-worker` (transcripts),
daily jobs at 07:00 and backups at 22:30. `./scripts/export_for_move.sh` packs up a Mac's data for the move.

## Backups

`./scripts/backup.sh` writes the database and the uploaded documents to `backups/`.
