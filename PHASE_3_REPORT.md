# Phase 3 Report — Premium Single-Dashboard Frontend

**Date:** 15 December 2026

## Delivered

- Replaced the Phase 2 interface with a responsive single-dashboard workflow using the requested forest navy, teal and soft neutral palette, Lucide icons, clear upload zones, and compact batch status indicators.
- Connected guideline and optional workbook upload to the backend interpretation and template inspection APIs. The dashboard displays the interpreted field schema and workbook mappings inline before processing.
- Added multiple image/file selection and directory selection, file count/size display, automatic processing, and server-backed batch creation.
- Added live batch polling with backend counts, elapsed time and measured-throughput ETA; pause/cancel, retry and resume actions are wired to batch endpoints.
- Added a searchable dynamic result preview, source-image inspection, record detail/evidence view, completed/partial workbook download, and processing-issues CSV download.
- Added a persisted batch history view and compact settings dialog. API-key state is represented as configured/not configured; the secret is not returned to the frontend.
- Added frontend unit tests for dashboard/settings rendering and utility behavior. Phase 3 backend service and endpoint tests cover persistent batch status, runtime settings, source images, and issue exports alongside existing pipeline coverage.

## Verification

- Python 3.12.10 dedicated `.venv`; `python -m pytest backend\\tests -q`: **14 passed, 2 skipped** in 3.00s. Skips are credential-dependent NVIDIA integration tests. One upstream Starlette/AnyIO deprecation warning remains.
- `npm.cmd test -- --run`: **2 files passed, 4 tests passed**.
- `npm.cmd run build`: TypeScript project check and Vite production build passed. Vite transformed 2,245 modules; output was 28.14 kB CSS and 274.09 kB JavaScript (uncompressed).
- The Vite server selected `http://127.0.0.1:5174` because port 5173 was already occupied. The API server was started on loopback at port 8000.
- Added both Vite loopback origins (ports 5173 and 5174, `localhost` and `127.0.0.1`) to the narrow FastAPI CORS allowlist so the dashboard can call the backend when Vite chooses either port.
- A browser visual inspection and upload-to-download run could not be completed: the computer-use runtime reported its in-app browser host unavailable, and Windows denied automation access to the installed Chrome window. No browser result is claimed. No NVIDIA API key is configured, so a real cloud image extraction and workbook download could not be run without inventing a response or transmitting synthetic fixture data.

## Configuration and commands

Copy `.env.example` to `.env`, set `NVIDIA_API_KEY` in the backend environment, and keep the key server-side. Select model IDs and rate/concurrency defaults in that file; model overrides in the settings dialog are persisted in local SQLite. The NVIDIA key is never sent to the browser. Use public or synthetic documents until the provider configuration and client-data handling have been approved.

From the project root in PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
python -m pytest backend\tests -q
uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

In another PowerShell window:

```powershell
cd frontend
npm.cmd ci
npm.cmd test -- --run
npm.cmd run build
npm.cmd run dev
```

## Remaining blockers and limits

- Configure a valid NVIDIA API key and run the opt-in synthetic image tests to validate authenticated endpoint/model behavior, image recognition and actual provider usage fields. Current passed tests do not imply a successful live NVIDIA request.
- Re-run the visual review and browser upload-to-download flow in an approved browser automation session at desktop and laptop widths.
- Confirm provider-specific quotas before increasing concurrency or request rate. PyMuPDF licensing remains to be reviewed before redistribution or commercial use.
