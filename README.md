# LegalLens (LexSimple)

**Upload a lease or contract and get plain-English summaries, RED / AMBER / GREEN risk flags, the key facts, answers that cite the clause, and a redrafted clause you can send back.**

Built with my team at the SJSU NVIDIA Hackathon 2026 on NVIDIA Nemotron models, and cleaned up since.

<p align="center">
  <img src="docs/assets/legallens.gif" alt="LegalLens reading a made-up apartment lease: the classifier runs, then the simplifier, risk scanner and fact extractor run at the same time; the risk scanner looks up precedent and raises a clause from AMBER to RED; the flags appear, a question about moving out early is answered with a citation to the clause, and the renewal clause is redrafted from 7 to 60 days" width="860">
</p>
<p align="center"><sub>Illustration with a made-up lease. The timings and output are scripted, not a recorded run.</sub></p>

## What it does

- **Risk dashboard:** every clause gets a RED, AMBER or GREEN flag, a one-line headline and what to ask for instead.
- **Plain-English summary:** each section rewritten so a non-lawyer can follow it.
- **Key facts:** rent, dates, deposits, fees and who owes what, each tied to its clause.
- **Ask questions:** answers point to the clause they come from.
- **Redraft a clause:** say what you want changed and get the original next to the proposed wording, with the change in risk.

## How the agents work together

```mermaid
flowchart LR
    U[Upload PDF / DOCX / TXT] --> C[Chunk by clause]
    C --> K[Classify<br/><sub>Nemotron Nano</sub>]
    K --> S[Simplify<br/><sub>Nano</sub>]
    K --> R[Risk scan, ReAct<br/><sub>Nemotron Super</sub>]
    K --> E[Extract facts<br/><sub>Nano</sub>]
    R <--> P[(Precedent lookup)]
    S --> M[Compare to norms<br/><sub>Super</sub>]
    R --> M
    E --> M
    M --> B[Report]
    B --> Q[Q&amp;A] <--> D[Draft clause]
```

- **The three middle agents really run at the same time.** After the classifier, `/api/analyze` starts the simplifier, risk scanner and extractor together, so a report takes about as long as the slowest of them. The response includes `timings_ms` so you can see it.
- **The risk scanner is a real ReAct loop.** For each clause it scores the risk, can call `retrieve_precedent` to see how similar clauses read, then reads that result and revises its score (up to `RISK_MAX_STEPS` rounds). Clauses are scanned in parallel, and one clause failing doesn't sink the report.
- **Each request gets its own precedent store,** so two people analyzing documents at once never see each other's text.
- **Any OpenAI-compatible endpoint works.** OpenRouter is the default; point `API_BASE_URL` at NVIDIA's API catalog, NIM or a local server instead. Calls retry with backoff and time out.

## Run it

```bash
git clone https://github.com/saxenapratham6/legalLens.git
cd legalLens

python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env        # add LLM_API_KEY (an OpenRouter key works)
uvicorn backend.main:app --port 8000
```

The frontend is a Next.js app in `frontend/`:

```bash
cd frontend
npm install
NEXT_PUBLIC_API_URL=http://localhost:8000 npm run dev   # http://localhost:3000
```

If the backend isn't reachable, the frontend falls back to a built-in sample analysis so you can still click through the UI.

### Settings

| Variable | Default | What it does |
| --- | --- | --- |
| `LLM_API_KEY` | none | Key for the endpoint (`OPENROUTER_API_KEY` also works) |
| `API_BASE_URL` | `https://openrouter.ai/api/v1` | Any OpenAI-compatible endpoint |
| `NEMOTRON_SUPER_MODEL` | `nvidia/nemotron-3-super-120b-a12b:free` | Reasoning model (risk scan, compare, report, chat, draft) |
| `NEMOTRON_NANO_MODEL` | `nvidia/nemotron-nano-9b-v2` | Fast model (classify, simplify, extract) |
| `RISK_MAX_STEPS` | `3` | Reason and act rounds per clause |
| `RISK_MAX_CHUNKS` | `8` | Clauses scanned per document |
| `RISK_WORKERS` | `4` | Clauses scanned at the same time |
| `LLM_MAX_RETRIES` / `LLM_TIMEOUT_S` | `3` / `120` | Retries and timeout per model call |

## Tests

The tests replace the model calls with fakes, so they need no key and cost nothing:

```bash
pip install -r requirements-dev.txt
pytest -q tests
```

They check that the three agents run in parallel, that the risk scanner reads the precedent it asked for and revises its score, that flags are merged and sorted, that one failed clause is skipped, and that two requests keep separate precedent stores. CI runs them on every push.

## API

### `GET /health`
Health check.

### `POST /api/analyze`
Run the full analysis pipeline on a document.

```json
// Request
{ "text": "This lease agreement is entered into..." }

// Response
{
  "doc_type": "lease",
  "jurisdiction": "California",
  "confidence": 0.95,
  "risk_flags": [
    {
      "clause_ref": "Section 1",
      "severity": "RED",
      "category": "Auto-renewal trap",
      "headline": "Auto-renewal with only 7-day notice",
      "explanation": "The lease renews automatically each year unless you give just one week's notice.",
      "suggestion": "Negotiate to increase notice period to at least 60 days."
    }
  ],
  "facts": [
    { "label": "Monthly Rent", "value": "$2,400.00", "clause_ref": "Section 2", "category": "payment" }
  ],
  "simplified": [...],
  "comparisons": [...],
  "report": {...},
  "timings_ms": { "classify": 900, "simplify": 6100, "risk_scan": 11800, "extract": 5200, "total": 14200 }
}
```

### `POST /api/chat`
Conversational Q&A about the analyzed document.

```json
// Request
{ "session_id": "abc", "message": "What happens if I break the lease early?", "report": {...} }

// Response
{ "answer": "The lease imposes an early termination fee of 3 months' rent ($7,200)...", "session_id": "abc" }
```

### `POST /api/draft`
Generate a revised clause.

```json
// Request
{ "instruction": "Change the notice period from 7 days to 60 days", "risk_flags": [...] }

// Response
{
  "original": "...at least seven (7) days prior...",
  "proposed": "...at least sixty (60) days prior...",
  "change_summary": "Changed notice period from 7 to 60 days.",
  "risk_delta": "Reduces risk of unintended auto-renewal."
}
```

## Project layout

```
agents/            one folder per agent (classifier, simplifier, risk_scanner, extractor,
                   comparator, report_builder, qa_agent, draft_generator) plus tools/ and config/
backend/           FastAPI app and routes (/api/upload, /api/analyze, /api/chat, /api/draft)
frontend/          Next.js + Tailwind UI
tests/             offline tests with fake model calls
docs/              hackathon PRD, deployment notes and project context
```

## What changed since the hackathon

The hackathon version is kept on the [`legacy`](../../tree/legacy) branch. Since then:

- The simplifier, risk scanner and extractor now run in parallel instead of one after another.
- The risk scanner keeps its tool calls in the conversation and re-reasons after a precedent lookup, instead of stopping after the first round, and it covers more of the document.
- Each request has its own precedent store (before, all users shared one global store).
- Model names, endpoint, retries and timeouts come from settings, and the chat and draft routes no longer block the server while they wait on the model.
- Added offline tests and CI.

## Disclaimer

LegalLens is an AI assistant, not a lawyer. Answers about legal risk end with: *"This is not legal advice. For high-stakes decisions, please consult a licensed attorney."*
