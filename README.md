# ET MaintPro

Self-hostable computerised maintenance management system. The first delivery implements the Phase 1 breakdown workflow on a central relational database. It is an operational starting point, not a claim that every module in the project brief is complete.

## What is implemented

- FastAPI application with responsive, mobile-friendly browser interface.
- PostgreSQL-ready SQLAlchemy schema and Alembic migrations; SQLite is the local development default.
- Server-side password verification (scrypt), opaque revocable sessions, HttpOnly session cookie, CSRF token checks, login roles, and API authorization.
- Plant, department, machine and user records; seeded plant codes ET-1, ET-2 and TVM.
- Administrator-only machine-list import aligned with the supplied register columns (SR. No., machine name, year of commissioning, machine number, make, location and ranking). Revisioned workbooks import the latest machine-list tab per plant; a matching `.xlsx` template is available.
- Unique machine QR identifier, QR SVG download, machine-specific reporting URL and server-side machine validation.
- Breakdown reporting with server-generated UTC event time, ticket number, priority, editable phenomenon catalogue, duplicate-submit idempotency key, open-ticket warning and role-gated duplicate confirmation.
- Breakdown workflow: Open → Acknowledged → In Progress → Restored → Closed; separate attendance events, assignee, handover and final closure timestamps.
- Required failure details and authoritative Small / Unplanned classification on restoration.
- In-app alert log and optional SMTP email adapter. Admins can check Notifications to see each alert recipient and channel; delivery status only says `delivered` after SMTP accepts the message. In-app `delivered` means persisted, not read. Missing email configuration and errors are recorded, not represented as sent.
- Administrator user editing for names, usernames, role, email, plant/department assignment, notification opt-in, and optional password changes.
- Transactional spare consumption with stock validation, a stock ledger, and a one-time deduction in the restoration transaction.
- Machine history and downtime CSV report apply the official Unplanned Breakdown filter. Dashboard metrics use database records; MTBF explicitly reports insufficient exposure data.
- Audit events for key user, machine and breakdown actions.

## Not complete yet

This repository was empty when implementation began. This delivery covers the core of Phase 1 and initial history/downtime reporting only; it is not the complete CMMS in the brief.

- Other report and planning reference workbooks were not supplied, so their layouts are not claimed to match.
- Machine master editing, bulk printable QR labels, shift capture, photo/video/document uploads, plant/department administration screens, permission editor, audit-log viewer, user deactivation and richer assignment UI remain to be built.
- Notification channels currently include persisted in-app entries and optional SMTP email. SMS and push providers are not configured or implemented. A notification recipient is an active, opted-in manager, technician or administrator in the matching plant/department.
- Phase 2 is partial: downtime and machine history are present; operating-hour capture, valid MTBF, monthly/quarterly/yearly exports, PDF/XLSX, advanced charts and configurable reporting rules remain.
- Phase 3 PM, Phase 4 predictive maintenance, offline synchronization, attachment storage, full backup/restore tooling, rate limiting, and extensive acceptance/performance testing remain incomplete.
- The UI is server-hosted HTML/CSS/JavaScript rather than React because Node.js was not installed in the supplied environment. The API remains suitable for a separate frontend later.

## Local development (Windows PowerShell)

Requires Python 3.13+ and pip. Install:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
$env:APP_ENV = "development"
$env:DATABASE_URL = "sqlite:///./data/et_maintpro.db"
$env:PUBLIC_BASE_URL = "http://192.168.1.20:8000" # Replace with this computer's LAN IPv4 address
python -m app.cli bootstrap
```

The bootstrap command seeds plant codes and symptom choices, then securely prompts for the initial administrator password. It never writes a default password. In development the application creates the SQLite schema automatically. Start the server:

```powershell
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Open `http://localhost:8000` on the server computer. For phone QR scanning, use the computer's LAN IPv4 address in `PUBLIC_BASE_URL`, keep the phone on the same network, allow inbound TCP port 8000 through the computer's firewall, and download/print a fresh QR code after changing the URL. OpenAPI documentation is available at `/docs`.

## PostgreSQL deployment with Docker Compose

1. Copy `.env.example` to `.env`; set a strong `POSTGRES_PASSWORD`, the externally reachable `PUBLIC_BASE_URL`, and `COOKIE_SECURE=true` when HTTPS is configured.
2. Optional SMTP values are needed for email; without them in-app alerts still work and email attempts are recorded as `not_configured`.
3. Start the services with `docker compose up --build -d`. The web container applies Alembic migrations before starting.
4. Create the first admin interactively: `docker compose exec web python -m app.cli bootstrap`.
5. Configure a TLS-terminating reverse proxy and firewall before exposing this service beyond a trusted development network. For plant Wi-Fi, set `PUBLIC_BASE_URL` to a hostname/IP reachable from the scanning phones; QR labels encode that address.

The Compose file uses a named PostgreSQL volume and does not expose the database port to the host. Docker itself and a company-owned server/network do not require a software subscription, but hardware, electricity, internet/domain registration, TLS management, and optional mail relay may have costs. SMTP, SMS and push services can have provider charges; none are bundled or represented as free.

## Database migrations and backup

Use Alembic for schema changes. Production starts by running `alembic upgrade head`. The initial migration is maintained under `alembic/versions/`.

For PostgreSQL, back up with `pg_dump -Fc` and restore into a separate test database with `pg_restore`; verify the restored database before switching the application. Example from the host:

```powershell
docker compose exec -T db pg_dump -U maintpro -Fc et_maintpro > .\et_maintpro-backup.dump
```

To test a restore without overwriting the active database:

```powershell
docker compose exec db createdb -U maintpro et_maintpro_restore
docker compose cp .\et_maintpro-backup.dump db:/tmp/et_maintpro-backup.dump
docker compose exec db pg_restore -U maintpro -d et_maintpro_restore --no-owner /tmp/et_maintpro-backup.dump
```

Verify the restored schema and records before any cutover. Automated retention/restore verification still needs deployment-specific hardening. Do not copy a live SQLite database file as a backup while it is being written; stop the app or use SQLite's online backup API.

## Notification setup

In-app records are saved in the same transaction as the ticket. SMTP is optional; set `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM`, and `SMTP_STARTTLS`. Test delivery with the organization's mail administrator before operational use. The log distinguishes delivery confirmation, failure and missing configuration. High/critical priority is included in the alert subject/body; priority-specific routing/escalation rules are not implemented yet.

## Workbook mapping

The brief names these reference files, but none were included in the workspace or attachments: `MACHINEWISE BD TIME ET 01.xls`, `MACHINEWISE MTBF MTTR ET 01.xlsx`, `MONTHLY MACHINE HISTORY CARD ET 01.xls`, `PLANTLEVEL BREAKDOWN MTTR MTBF ET 01.xlsx`, `PM PLAN & ACTUAL ET 01.xlsx`, and `PREDEDECTIVE PLAN & ACTUAL ET 01.xls`. Upload them to enable sheet, heading, formula and layout inspection. No reference workbook has been changed or guessed.

## Tests

Run the focused integration suite with:

```powershell
pytest -q
```

It exercises authentication/authorization, QR machine identification, idempotent reporting, status/attendance/closure, cross-midnight restoration duration, classification filtering and single stock deduction. Deployment-level mobile scanning, SMTP delivery, backup/restore and PDF/Excel export still require validation after those features are implemented.
