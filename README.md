# ChangeFlow — Folder-First PCN-to-Readiness Platform

ChangeFlow is a folder-first Product Change Notice (PCN) and supply-chain readiness platform built with **FastAPI**, **SQLite** (with append-only event ledger triggers), **Google ADK / Gemini**, and a **vanilla HTML/JS** frontend.

## Features

- **Append-Only Event Ledger**: Enforces immutable audit history via SQLite triggers (`changeflow_event_ledger` in `backend/db.py`, with Postgres DDL in `backend/sql/postgres_ledger.sql`).
- **Multimodal Intake**: Ingests messy PCNs, emails, transcripts, and attachments with Gemini structured extraction and offline regex fallback (`backend/services/multimodal_intake.py`).
- **Plant Data Normalization & Deterministic Math**: Normalizes ERP/MES/BOM/PO feeds and computes deterministic MES breakpoints (`backend/services/plant_normalizer.py`, `backend/services/deterministic_math.py`).
- **DOA Routing & SLA Rule Engine**: Routes approvals by Delegation of Authority matrix and runs periodic SLA sweeps (`backend/services/doa_router.py`, `backend/services/rule_engine.py`).
- **AI Command Center & MCP**: Multi-agent orchestration via Google ADK (`backend/services/adk_agent.py`), grounded copilot (`backend/services/copilot.py`), and JSON-RPC MCP endpoint (`/api/mcp`).

## Quick Start (Docker)

1. Copy the environment template and set your API key(s):
   ```bash
   cp .env.example .env
   ```
   Set `GOOGLE_API_KEY` (or `GEMINI_API_KEY`) in `.env` (or `backend/.env`).

2. Build and start the container:
   ```bash
   docker compose up --build -d
   ```

3. Open http://localhost:8000 (health check at `GET /health` or `GET /api/health`).

SQLite data and uploaded files are persisted in the `changeflow_data` Docker volume (`/app/data`).

## Local Development

Requires **Python 3.12+**.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example backend/.env
# Add GOOGLE_API_KEY / GEMINI_API_KEY in backend/.env if using Gemini

uvicorn backend.main:app --reload --port 8000
```

## Running Tests

`pyproject.toml` configures `pytest` (`pythonpath = ["."]`, `testpaths = ["tests"]`):

```bash
pytest
```

## Environment Variables

See [`.env.example`](.env.example) for all options:

| Variable | Description | Default |
|---|---|---|
| `GOOGLE_API_KEY` / `GEMINI_API_KEY` | Gemini API key for ADK & multimodal extraction | — |
| `OPENAI_API_KEY` | Optional OpenAI fallback key | — |
| `CHANGEFLOW_DB_PATH` | SQLite database file path | `./changeflow.db` (Docker: `/app/data/changeflow.db`) |
| `CHANGEFLOW_UPLOAD_DIR` | Directory for ingested upload artifacts | `./backend/uploads` (Docker: `/app/data/uploads`) |
| `CHANGEFLOW_SLA_INTERVAL_SEC` | Background SLA sweep interval (seconds) | `300` |
| `CHANGEFLOW_CORS_ORIGINS` | Comma-separated allowed CORS origins | `*` |
| `HOST` / `PORT` | Uvicorn bind host and port | `0.0.0.0` / `8000` |

## Project Structure

```text
├── backend/
│   ├── main.py              # FastAPI app, REST & MCP endpoints, static frontend serving
│   ├── db.py                # SQLite schema & append-only ledger triggers
│   ├── mcp_server.py        # MCP JSON-RPC handler
│   ├── services/            # Intake, ADK agents, DOA router, SLA engine, plant normalizer
│   └── sql/                 # Postgres ledger schema
├── frontend/                # Static web UI (index.html, app.js, favicon.svg)
├── tests/                   # Production & MCP/AI test suites
├── evals/                   # Evaluation runner
├── Dockerfile               # Multi-stage non-root production image
├── docker-compose.yml       # Compose config with persistent volume & healthcheck
├── pyproject.toml           # Project metadata & pytest config
└── requirements.txt         # Pinned Python dependencies
```
