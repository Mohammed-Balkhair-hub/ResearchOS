# Contributing to ResearchOS

Thanks for your interest. Bug reports, ideas and pull requests are all welcome.

## Getting set up

Requirements: Python 3.11+ and Node.js 20+.

```bash
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements-dev.txt
cd frontend && npm install && cd ..
```

Run the backend and the frontend dev server in two terminals:

```bash
.venv/bin/python backend/main.py        # http://127.0.0.1:8787
cd frontend && npm run dev              # http://localhost:5173, proxies /api and /ws
```

## Before you open a pull request

```bash
.venv/bin/ruff check backend packaging --select F,E9
.venv/bin/python -m pytest backend/tests -q
cd frontend && npm run build
```

The test suite is offline: it needs no network and no API keys. `backend/tests/test_providers.py`
points the real provider SDKs at a local mock server, so changes to `backend/core/llm_client.py`
can be checked without spending anything.

To work on the UI without an API key, run the real server with the stub model on a scratch data
folder (it refuses to touch your real library):

```bash
RESEARCHOS_DATA_DIR=/tmp/researchos-demo .venv/bin/python backend/tests/stub_server.py
```

## How the code is organised

- `frontend/src/api/client.ts` is the contract between frontend and backend. Every type there
  mirrors a model in `backend/core/schemas.py`; change both together.
- `backend/core/pipeline.py` orchestrates the jobs; each stage lives in its own module
  (`discovery`, `graph_auditor`, `pdf_extractor`, `frontier`, `synthesis_agents`).
- Every model call goes through `backend/core/llm_client.py`, which handles tier routing,
  JSON validation with retry, the response cache, cost logging and the per-run budget.

A few principles the code follows, worth keeping:

- **Never pay twice.** Anything already triaged, parsed, extracted or audited is skipped before a
  paid call is made. If you add a stage, add the test that proves a repeated run costs nothing.
- **An empty search result is not evidence.** The scholarly APIs match every query word literally;
  widen before concluding that something does not exist.
- **Say what was not checked.** Abstract-only rows, trimmed papers and heuristic verdicts are
  labelled as such in the UI.

## Reporting bugs

Please include the lines from the live log (terminal icon, top right) and your platform. Never
include API keys.

## Licence

By contributing you agree that your contribution is licensed under the project's
[AGPL-3.0 licence](LICENSE).
