# Indian Legal Guide (`IndianLegalRAG`)

An agentic **Hybrid Graph + Vector Retrieval-Augmented Generation (MRAG)** platform for **Indian legal research** and **plain-language actionable legal guidance**.

It combines semantic vector search (**Pinecone**), a legal knowledge graph (**Neo4j**), **Reciprocal Rank Fusion (RRF)**, multi-step **intake/clarification/guidance agents**, and a **self-correcting Critic agent** behind a **FastAPI** backend and a **Next.js** web interface.

> **Disclaimer:** This project provides legal *information* based on user descriptions and indexed statutory/case-law sources—it does **not** constitute legal advice. Always consult a qualified advocate for case-specific counsel.

---

## Key Capabilities

### 1. Legal Guidance Mode (`/api/v1/guide`)
Designed for individuals, tenants, employees, freelancers, consumers, and small businesses describing problems in plain language:
- **Situation Intake & Analysis (`SituationAnalyzerAgent`)**: Extracts roles (`user_role`, `counterparty_role`), location/jurisdiction, amounts involved, written contract status, timeline, and prioritized causes of action mapped to Indian statutes (e.g., *Indian Contract Act, 1872*, *Code of Civil Procedure, 1908*, *Consumer Protection Act, 2019*, *Transfer of Property Act, 1882*, *Payment of Wages Act, 1936*).
- **Targeted Clarification (`ClarificationAgent`)**: Identifies critical factual gaps (jurisdiction, limitation timelines, written agreements, amounts) and asks up to 5 focused follow-up questions with explanations of why each matters legally.
- **Actionable Guidance Synthesis (`GuidanceSynthesizerAgent`)**: Merges clarification answers with retrieved statutes/cases to produce:
  - **Do This First (Immediate Steps)** with deadlines and DIY flags
  - **Legal Options** with applicable Acts/Sections, cost tier (`free`, `low`, `medium`, `high`, `very_high`), estimated time, likelihood, pros/cons, and prerequisites
  - **Red Flags & Mitigation** (limitation periods, evidence gaps, wear-and-tear rules)
  - **When to Hire a Lawyer** with typical cost ranges
  - **Limitation Periods, Jurisdiction & Cited Sources**

### 2. Legal Research Mode (`/api/v1/query`)
Designed for statute, section, and precedent lookup:
- Parallel **Pinecone** dense semantic search + **Neo4j** multi-hop graph traversal merged via **Reciprocal Rank Fusion (RRF)**.
- Generates structured, markdown, brief, or JSON answers with section-level citations and confidence scores (`SynthesizerAgent`).
- Supports retrieval inspection without synthesis (`POST /api/v1/query/retrieve-only`) and query suggestions (`GET /api/v1/query/suggest`).

### 3. Self-Correcting Critic & Fault Tolerance
- **Critic Verification (`CriticAgent`)**: Extracts claims from generated responses, checks each claim against retrieved sources (`supported`, `contradicted`, `unverifiable`, `stale_law`, `missing_citation`), and triggers iterative refinement when hallucinations or missing citations are detected.
- **Graceful Degradation**: Non-fatal vector/graph connection handling, multi-key LLM rotation and automatic primary-to-fallback model switching on HTTP `429` rate limits, deterministic `temperature=0.0` structured JSON extraction, and rule-based fallbacks when external APIs are unavailable.

---

## Architecture

```text
┌─────────────────────────────┐
│   Next.js 14 Frontend       │  Legal Guidance Mode  |  Legal Research Mode
│   (frontend/src/app/)       │  Clarification Q&A    |  Backend Pre-Warming
└──────────────┬──────────────┘
               │ HTTPS / Next.js Rewrites (/api/v1/*)
               ▼
┌─────────────────────────────┐
│   FastAPI Backend           │  /api/v1/guide  |  /api/v1/query
│   (api/main.py)             │  /api/v1/graph  |  /health
└──────┬───────────────┬──────┘
       │               │
       │               ▼
       │      ┌─────────────────────────────────────────────────────┐
       │      │ Agentic Guidance Pipeline (api/agents/pipeline.py)  │
       │      │  1. SituationAnalyzerAgent  (intake & issue ranking)│
       │      │  2. ClarificationAgent      (targeted gap questions)│
       │      │  3. GuidanceSynthesizerAgent(remedies & next steps) │
       │      │  4. CriticAgent             (faithfulness & verify) │
       │      └──────────────────────────┬──────────────────────────┘
       │                                 │
       ▼                                 ▼
┌─────────────────────────────────────────────────────┐
│     HybridRetriever (Reciprocal Rank Fusion)        │
├──────────────────────────┬──────────────────────────┤
│   Pinecone Vector Store  │   Neo4j Knowledge Graph  │
│   (multilingual-e5-large)│   (Multi-hop Cypher RAG) │
└──────────────────────────┴──────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────┐
│   LLMService (OpenAI-compatible / Groq API)         │
│   Primary + Fallback Model + Multi-Key Rotation     │
└─────────────────────────────────────────────────────┘
```

### Knowledge Graph Schema (Neo4j)
- **Node Labels**: `Act`, `Section`, `Rule`, `Notification`, `Circular`, `CaseLaw`, `Definition`, `Concept`, `Court`, `Judge`
- **Relationships**: `HAS_SECTION`, `HAS_SUBSECTION`, `HAS_CHAPTER`, `CITES`, `DEFINES`, `AMENDS`, `OVERRIDES`, `REFERS_TO`, `INTERPRETS`, `DECIDED_BY`, `DELIVERED_BY`

---

## Tech Stack

| Layer | Technologies |
|---|---|
| **Backend API** | Python 3.11, FastAPI `0.111.0`, Uvicorn, Pydantic v2, `pydantic-settings` |
| **Frontend UI** | Next.js `14.2`, React 18, TypeScript, Tailwind CSS, `lucide-react` |
| **LLM Provider** | OpenAI-compatible API via `httpx` (configured for Groq `openai/gpt-oss-20b` / `openai/gpt-oss-120b`, OpenRouter, or Ollama) |
| **Vector Store** | Pinecone (`pinecone>=5.0.0`, Inference API `multilingual-e5-large`) |
| **Knowledge Graph** | Neo4j Aura / Bolt (`neo4j==5.19.0`, `neo4j-graphrag==1.0.0`) |
| **Document Processing** | `pymupdf`, `python-docx`, `pandas`, `openpyxl` |
| **Deployment & Ops** | Render (`render.yaml`), Vercel (`vercel.json`), GitHub Actions keep-alive cron (`.github/workflows/keep-alive.yml`) |

---

## Project Structure

```text
IndianLegalRAG/
├── api/
│   ├── main.py                       # FastAPI app entrypoint, lifespan, CORS, routers
│   ├── config.py                     # Pydantic Settings & model resolution
│   ├── agents/
│   │   ├── pipeline.py               # Orchestrates intake → clarification → guidance
│   │   ├── situation_analyzer.py     # Role, jurisdiction, and legal issue extraction
│   │   ├── clarification_agent.py    # Follow-up question generator
│   │   └── guidance_synthesizer.py   # Actionable legal options, steps, and red flags
│   ├── routes/
│   │   ├── guide.py                  # /api/v1/guide endpoints
│   │   ├── query.py                  # /api/v1/query endpoints
│   │   ├── graph.py                  # Graph exploration endpoints
│   │   └── health.py                 # /health, /health/ready, /health/live
│   └── services/
│       ├── llm.py                    # Async LLM client with fallback & key rotation
│       ├── retriever.py              # Hybrid Pinecone + Neo4j RRF retriever
│       ├── vector_store.py           # Pinecone index & Inference API wrapper
│       ├── graph_store.py            # Async Neo4j Cypher & multi-hop traversal wrapper
│       ├── synthesizer.py            # Research answer synthesizer + critic loop
│       └── critic.py                 # Claim extraction & source faithfulness verifier
├── data/
│   └── sample/
│       ├── acts.json                 # Sample CGST Act 2017 & Income Tax Act 1961 sections
│       ├── cases.json                # Sample Supreme Court & Bombay HC judgments
│       └── notifications.json        # Sample GST & CBDT notifications
├── frontend/
│   ├── src/app/
│   │   ├── page.tsx                  # Main UI (Guidance & Research modes + server status)
│   │   ├── layout.tsx                # Root metadata & typography
│   │   └── globals.css               # Styling & design tokens
│   ├── next.config.js                # /api/v1/* rewrite rules
│   ├── vercel.json                   # Frontend Vercel config
│   └── package.json
├── scripts/
│   ├── create_sample_data.py         # Generates sample legal JSON datasets
│   ├── init_db.py                    # Verifies Pinecone & initializes Neo4j constraints
│   └── ingest.py                     # Ingests acts, cases & notifications into Pinecone/Neo4j
├── .github/workflows/keep-alive.yml  # Pings /health every 10 min to reduce Render cold starts
├── .env.example                      # Backend environment template
├── render.yaml                       # Render web service & worker blueprint
├── vercel.json                       # Root Vercel configuration
└── requirements.txt                  # Python dependencies
```

---

## Local Setup & Running

### Prerequisites
- **Python 3.11** (see `python-version`)
- **Node.js 18+** & `npm`
- Accounts / keys for:
  - **Groq** (or OpenRouter / local Ollama) for LLM inference
  - **Pinecone** (free tier works; default index name: `legal-documents`)
  - **Neo4j Aura** (or local Neo4j instance) for GraphRAG

### 1. Backend Setup

```bash
# Clone the repository
git clone https://github.com/divyansh-070/indian-legal-rag.git
cd indian-legal-rag

# Create and activate a virtual environment
python -m venv .venv
# Linux/macOS:
source .venv/bin/activate
# Windows (PowerShell):
.venv\Scripts\Activate.ps1

# Install Python dependencies
pip install -r requirements.txt

# Configure environment variables
cp .env.example .env
# Edit .env with your GROQ_API_KEY, PINECONE_API_KEY, NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD, etc.
```

#### Initialize Databases & Ingest Sample Data

```bash
# 1. Verify Pinecone & create Neo4j uniqueness constraints
python scripts/init_db.py

# 2. (Optional) Regenerate sample JSON files under data/sample/
python scripts/create_sample_data.py

# 3. Ingest sample Acts, Cases, and Notifications into Pinecone & Neo4j
python scripts/ingest.py
```

#### Start the FastAPI Server

```bash
uvicorn api.main:app --host 0.0.0.0 --port 8000 --reload
```

- API root: `http://localhost:8000`
- Interactive Swagger docs: `http://localhost:8000/docs`
- Fast health check: `http://localhost:8000/health`
- Deep dependency health check: `http://localhost:8000/health?detailed=true`

### 2. Frontend Setup

```bash
cd frontend
cp .env.example .env.local
```

For local development against your local FastAPI server, set `NEXT_PUBLIC_API_URL` in `frontend/.env.local`:

```env
NEXT_PUBLIC_API_URL=http://localhost:8000/api/v1
NEXT_PUBLIC_APP_URL=http://localhost:3000
```

Then install dependencies and start the Next.js dev server:

```bash
npm install
npm run dev
```

Open `http://localhost:3000` in your browser.

---

## Environment Variables

### Backend (`.env`)
See [`.env.example`](.env.example) for the complete list. Key variables include:

| Variable | Description | Default / Example |
|---|---|---|
| `OLLAMA_HOST` | OpenAI-compatible LLM base URL | `https://api.groq.com/openai/v1` |
| `OLLAMA_MODEL` | Primary chat model | `openai/gpt-oss-20b` |
| `OLLAMA_FALLBACK_MODEL` | Fallback model on failure / 429 | `openai/gpt-oss-120b` |
| `GROQ_API_KEY` | API key (supports comma-separated keys for rotation) | `gsk_...` |
| `PINECONE_API_KEY` | Pinecone API key | — |
| `PINECONE_INDEX_NAME` | Pinecone index name | `legal-documents` |
| `PINECONE_EMBEDDING_MODEL` | Pinecone Inference embedding model | `multilingual-e5-large` |
| `NEO4J_URI` | Neo4j Bolt/Aura URI | `neo4j+s://...aura.neo4j.io` |
| `NEO4J_USER` | Neo4j username | `neo4j` |
| `NEO4J_PASSWORD` | Neo4j password | — |
| `NEO4J_DATABASE` | Neo4j database name | `neo4j` |
| `CORS_ORIGINS` | Comma-separated allowed origins | `http://localhost:3000,...` |
| `CRITIC_ENABLED` | Enable self-correcting critic verification | `true` |

### Frontend (`frontend/.env.local`)
See [`frontend/.env.example`](frontend/.env.example):
- `NEXT_PUBLIC_API_URL`: Backend API base URL (e.g., `http://localhost:8000/api/v1` locally or `/api/v1` with Next.js rewrites).

---

## API Reference

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/health` | Instant liveness check (`?detailed=true` checks Pinecone, Neo4j, and LLM) |
| `POST` | `/api/v1/guide` | Full guidance pipeline (returns clarification questions or complete guidance) |
| `POST` | `/api/v1/guide/analyze` | Situation analysis + clarification questions only |
| `POST` | `/api/v1/guide/quick` | Markdown-formatted legal guidance summary |
| `POST` | `/api/v1/query` | Hybrid Graph + Vector RAG research query with cited sections & critic metrics |
| `POST` | `/api/v1/query/retrieve-only` | Inspect raw fused chunks from Pinecone & Neo4j without LLM synthesis |
| `GET` | `/api/v1/query/suggest` | Query autocomplete suggestions (`?q=...&limit=5`) |
| `GET` | `/docs` | OpenAPI / Swagger UI (includes graph exploration routes) |

---

## Deployment

- **Backend (Render)**: Configured via [`render.yaml`](render.yaml) (`uvicorn api.main:app --host 0.0.0.0 --port $PORT --workers 1`, health check `/health`).
  - **Keep-Alive Workflow**: [`.github/workflows/keep-alive.yml`](.github/workflows/keep-alive.yml) pings the Render `/health` endpoint every 10 minutes via GitHub Actions, paired with frontend on-load pre-warming in [`frontend/src/app/page.tsx`](frontend/src/app/page.tsx).
- **Frontend (Vercel)**: Configured via [`vercel.json`](vercel.json) and [`frontend/vercel.json`](frontend/vercel.json), rewriting `/api/v1/*` to the Render backend.
