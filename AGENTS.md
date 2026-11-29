# Repository Guidelines

## Project Structure & Module Organization

This repository contains the FastAPI backend for Check My Citation. `app/main.py` creates the application; `app/routes.py` defines the public preview endpoint. Keep citation parsing in `app/parser.py`, metadata retrieval in `app/metadata.py`, verification decisions in `app/verification.py`, and request/response models in `app/schemas.py`. `app/ml/` contains the v4.1 shadow predictor and its small runtime artifact. Place tests in `tests/test_*.py`, offline tools in `scripts/`, design notes in `docs/`, datasets in `data/`, and evaluation outputs in `reports/`.

## Development & Test Commands

Run these commands from the repository root in PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/docs` for Swagger UI or `/health` for a quick check. Install `requirements-ml.txt` before running the full suite with `python -m pytest -q`; the base requirements omit ML packages. During development, use a focused command such as `python -m pytest -q tests/test_preview.py tests/test_backend_integration.py`. No separate build step is configured.

## Coding Style & Naming Conventions

Use four-space indentation, `snake_case` for modules, functions, and tests, and `PascalCase` for Pydantic models. Follow the existing type hints and keep changes in the module responsible for the behavior. No formatter or linter is configured; keep imports, whitespace, and line lengths readable. Preserve existing API field names and the five public verification statuses.

## Testing Guidelines

Use pytest and name tests `test_<behavior>`. Add regression tests for retrieval, parsing, or classification changes. Mock Crossref/OpenAlex with `httpx.MockTransport`; tests must not require internet, GPU, or model retraining. There is no numeric coverage gate. Verify both the expected result and relevant request counts or response fields.

## Commits, Pull Requests & Data Safety

Recent commits use prefixes such as `feat:`, `fix:`, and `docs:` followed by a short imperative description. In pull requests, describe behavior and API impact, list tests run, and link an issue when available. Explain changes to datasets or model artifacts explicitly; screenshots are only useful for visible documentation or UI changes. Never commit `.env`, credentials, `data/.evaluation_cache/`, or `data/reference/`. Keep reference datasets locally or in a separate archive; review provenance and personal data before publishing evaluation files.
