# IPO Risk Decoder

A forensic analysis tool for Indian IPO filings. It reads a company's DRHP (Draft Red Herring Prospectus), pulls out every disclosed risk factor, scores how severe each one is, and flags the places where a filing's disclosures don't line up. Examples are a material risk buried deep in the document, a figure in the risk factors that disagrees with the financial statements, or litigation that names the promoters.

## What it does

- **Risk register.** Extracts each numbered risk factor from the DRHP and assigns it a category (Financial, Legal, Regulatory, Operational, Market, Reputational) and a 1–5 severity score against a written rubric, with a one-line reason for every score.
- **Disclosure Distortion Index (DDI).** Compares how *material* a risk is (stated ₹ amounts, percentages, metrics) with how much *emphasis* the filing gives it (position, heading, length). A high DDI means an important risk is buried.
- **Obfuscation test.** Checks whether more severe risks are written in harder-to-read prose (Spearman correlation between Flesch readability and severity).
- **Shadow ledger.** Cross-checks revenue, profit and debt figures quoted in the risk factors against the filing's own financial statements. It only compares like with like (same year, same scope, same metric).
- **Litigation docket.** Classifies disclosed legal proceedings (criminal, civil, tax, regulatory) and flags cases naming directors or promoters.
- **Use of proceeds and promoter structure.** Where the money from the issue goes, and whether the company has an identifiable promoter.
- **Benchmarks.** Each filing's risk mix compared against the rest of the dataset.
- **Add a company.** Browse mainboard IPOs currently filing with SEBI, then upload any DRHP PDF to run the full analysis on it.

## How it works

```
DRHP PDF ─► locate sections (PyMuPDF) ─► split risk factors ─► score (rubric + LLM) ─► SQLite
                                                                       │
                     DDI · obfuscation · benchmarks (pandas, no LLM) ◄─┘
                                                                       │
                                     FastAPI (read-only endpoints) ─► React dashboard
```

The dashboard only ever reads pre-computed data. The one place an LLM runs live is an explicit upload. That run backs up every data file first, writes only the new company's rows, and restores the backup automatically if any step fails.

## Data and scoring status

The repository ships with three fully processed filings: Paytm, Zomato and Lohia Corp (232 risk factors and 38 litigation cases).

- Severity scores for these three come from a **deterministic rubric heuristic**: keyword categorization plus quantification rules. Filings you upload are scored by **Gemini**.
- **Neither has been validated yet.** Validation needs a hand-labeled sample. Run `python scripts/02_label_helper.py`: it shows risks in a random order across companies and saves your labels to `data/human_labels.csv`. Then run `python scripts/04_validate_llm.py --backend heuristic` (or `--backend gemini`). The 100 rows in `data/provisional_labels.csv` are machine-generated and only used as few-shot prompt examples, never as ground truth.
- All three bundled companies sit in different sectors. Benchmarks are therefore a cross-company baseline, not a same-sector peer comparison.

## Running it locally

Requires Python 3.10+ and Node 18+.

```bash
# Backend
python -m venv venv
venv\Scripts\activate          # macOS/Linux: source venv/bin/activate
pip install -r requirements.txt
uvicorn backend.main:app --port 8000
```

```bash
# Frontend (second terminal)
cd frontend
npm install
npm run dev                    # http://localhost:3000
```

The frontend proxies `/api` to the backend on port 8000. API docs are at `http://127.0.0.1:8000/docs`. If port 8000 is taken (Docker often uses it), run uvicorn with `--port 8010` and start the frontend with `BACKEND_URL=http://127.0.0.1:8010`.

Uploading a DRHP needs a Gemini API key. Copy `.env.example` to `.env` and set `GEMINI_API_KEY`. Browsing the bundled data needs no key.

## API

| Method | Endpoint | Returns |
| --- | --- | --- |
| GET | `/api/companies` | All companies (id, name, sector) |
| GET | `/api/companies/{id}/summary` | Severity, category mix, benchmarks, litigation, DDI and obfuscation summary |
| GET | `/api/companies/{id}/risks` | Every risk factor with score, reasoning, DDI and readability |
| GET | `/api/companies/{id}/litigation` | Classified litigation cases |
| GET | `/api/companies/{id}/outliers` | Top buried risks and least-readable risks |
| GET | `/api/companies/{id}/disclosures` | Shadow ledger, use of proceeds, promoter structure |
| GET | `/api/methodology` | Rubric, scoring provenance, formulas |
| GET | `/api/active-ipos` | Cached list of IPOs currently filing |
| POST | `/api/active-ipos/refresh` | Re-fetch that list *(local only)* |
| POST | `/api/upload-drhp` | Run the full pipeline on an uploaded PDF *(local only)* |

The two write endpoints are disabled when deployed to Vercel, which has a read-only filesystem and short request timeouts.

## Project layout

```
backend/main.py        FastAPI app
api/index.py           Vercel entrypoint
frontend/src/          React + Vite dashboard (features/, composed/, primitives/, shell/)
scripts/               Offline pipeline, run in numeric order for a new batch of filings:
  01_extract_risks.py          PDF → data/risks_raw.csv
  02_label_helper.py           CLI for hand-labeling a validation sample
  03_llm_pipeline.py           Scoring library (Gemini / local Ollama / rubric heuristic)
  04_validate_llm.py           Scores vs. labels: agreement %, confusion matrix
  05_populate_db.py            Scores risks → data/scored_risks.db
  06_benchmark.py              Benchmarks → data/peer_stats.csv
  07_combined_llm_features.py  Litigation classification + industry summaries
  10_obfuscation_test.py       Readability vs. severity correlation
  11_ddi.py                    Disclosure Distortion Index
  12_shadow_ledger.py          Hand-researched financial cross-checks (bundled filings)
  13_proceeds_promoter.py      Hand-researched proceeds/promoter data (bundled filings)
  14_fetch_active_ipos.py      Current SEBI filings list
  15_process_uploaded_drhp.py  End-to-end pipeline for one uploaded DRHP
data/                  SQLite database and derived CSVs
```

## Stack

PyMuPDF · FastAPI · SQLite · pandas · SciPy · textstat · Gemini · React 18 · Vite · Recharts
