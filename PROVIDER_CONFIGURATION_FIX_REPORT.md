# Provider Configuration Error Fix

Date: 2026-12-15

## Findings and changes

- The backend is behaving consistently with the current local configuration: `.env` contains an empty `NVIDIA_API_KEY`; Gemini and Groq keys are empty and those providers are disabled. The OS process environment also has no provider keys. The provider catalog therefore correctly returns no configured provider, so the dashboard shows “Provider not configured.” No key was printed, copied from chat, or transmitted.
- The workspace database also contained legacy saved model values `primary_model=auto` and `ai_primary_model=nvidia:auto`. Those are selector sentinels, not valid NVIDIA model IDs. The existing local settings rows were migrated to `qwen/qwen4-35b-a3b` and `nvidia:qwen/qwen4-35b-a3b`; guideline cache and batch data were not changed.
- `backend/app/batches.py` now migrates legacy `auto` model values to configured defaults at startup. `backend/app/main.py` normalizes a settings save using `nvidia:auto` (and equivalent provider defaults) to the real configured model ID.
- `frontend/src/App.tsx` now gives direct remediation when no enabled provider key is configured: add `NVIDIA_API_KEY` to the project `.env` and restart the backend. `frontend/src/App.test.tsx` covers that message.

## Required local configuration

The actual `.env` currently has an empty `NVIDIA_API_KEY`. Set it locally to a valid NVIDIA API key (do not commit `.env`), then restart the backend. The screenshot cannot become “Provider ready” until a valid key is present. After restart, the configured badge should change; use **Test connection** to distinguish a configured key from working endpoint access. No provider request was made in this fix.

## Verification

- Backend: 33 passed, 4 skipped (`.venv\\Scripts\\python.exe -m pytest backend\\tests -q`).
- Frontend: 6 passed (`npm test` in `frontend`).
- TypeScript and production build: passed (`npm run build` in `frontend`).
- No live provider connectivity or image inference was tested because there is no key in the current `.env`.
