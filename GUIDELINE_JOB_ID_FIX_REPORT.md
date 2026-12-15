# Guideline Job ID Regression Fix

Date: 2026-12-15

## Root cause

`POST /api/guidelines/interpret` creates and returns `{ "job_id": "<uuid>", "status": "queued" }`. The frontend correctly used that ID for the first poll. However, `GET /api/guidelines/jobs/{job_id}` previously omitted `job_id` from its response. `watchGuidelineJob()` replaced the frontend state with every polling response (`setGuidelineJob({...job})`), so the initial ID disappeared when polling reached `awaiting_selection` at 50%. The selection handler then interpolated `undefined` into the URL.

## Changes

- `backend/app/main.py`: every guideline polling response now includes the path's `job_id`, while continuing to omit source paths and filenames.
- `frontend/src/App.tsx`: keeps the job ID in a ref and `sessionStorage` for the complete workflow, reconnects to that ID after a page refresh, and overlays it onto poll responses for compatibility. Job URL creation validates identifiers and URL-encodes them; missing, empty, `undefined`, `null`, and upload-placeholder IDs cannot reach the API. The selection request sends the selected project as `{ "project_id": "P14_042" }` and resumes polling the same job. Terminal ready/failed/cancelled states clear the saved ID; quota-paused jobs retain it for resume.
- `frontend/src/App.test.tsx`: adds a workflow regression test with backend-shaped polling responses that omit `job_id`; it creates the mock job, polls to the 50% project-selection checkpoint, selects P14_042, verifies the POST URL and request body, polls to ready, checks template mapping, and confirms extraction is enabled. It also tests invalid identifiers.
- `backend/tests/test_phase2_pipeline.py`: adds backend checks that polling returns the job ID, valid project selection resolves the existing checkpoint future, and invalid IDs or project choices are rejected.

## Verification

- Backend: `32 passed, 4 skipped` (`.venv\\Scripts\\python.exe -m pytest backend\\tests -q`). Skips are opt-in provider tests.
- Frontend: `6 passed` (`npm test` from `frontend`).
- TypeScript and production build: passed (`npm run build` from `frontend`).
- The browser workflow regression uses mocked HTTP responses and does not make a cloud inference call. The backend selection route is tested directly, including its validation and checkpoint future. A live provider-backed interpretation was not run.

No uploaded workbooks, cached interpretation sections, or guideline source files were changed.
