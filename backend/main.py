"""
FastAPI Backend Application for IPO Prospectus Risk Decoder

- Read endpoints serve pre-computed data (scored_risks.db + derived CSVs); they never call an LLM.
- POST /upload-drhp is the only path that calls an LLM, and only on an explicit user upload.
  It and POST /active-ipos/refresh write to disk, so they are local-only (disabled on Vercel).
"""

import importlib
import json
import math
import os
import sqlite3
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from starlette.concurrency import run_in_threadpool
import pandas as pd
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
PDF_DIR = DATA_DIR / "pdfs"
SCORED_RISKS_DB = DATA_DIR / "scored_risks.db"
COMPANIES_CSV = DATA_DIR / "companies.csv"
PEER_STATS_CSV = DATA_DIR / "peer_stats.csv"
INDUSTRY_SUMMARIES_CSV = DATA_DIR / "industry_summaries.csv"
LITIGATION_SUMMARY_CSV = DATA_DIR / "litigation_summary.csv"
OBFUSCATION_REPORT_CSV = DATA_DIR / "obfuscation_report.csv"
DDI_REPORT_CSV = DATA_DIR / "ddi_report.csv"
OBFUSCATION_OUTLIERS_CSV = DATA_DIR / "obfuscation_outliers.csv"
DDI_OUTLIERS_CSV = DATA_DIR / "ddi_outliers.csv"
ACTIVE_IPOS_JSON = DATA_DIR / "active_ipos.json"
SHADOW_LEDGER_CSV = DATA_DIR / "shadow_ledger_report.csv"
PROCEEDS_SUMMARY_CSV = DATA_DIR / "proceeds_summary.csv"
PROMOTER_FLAGS_CSV = DATA_DIR / "promoter_flags.csv"

MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_MB", "100")) * 1024 * 1024

# Endpoints that write to disk can't work on Vercel's read-only serverless filesystem.
WRITES_ENABLED = not os.getenv("VERCEL")

# Only one upload pipeline may run at a time: it backs up, writes and recomputes shared files.
_PIPELINE_LOCK = threading.Lock()

# Needed to dynamically import the numbered scripts/ modules (e.g. "scripts.14_fetch_active_ipos")
sys.path.insert(0, str(BASE_DIR))


app = FastAPI(
    title="IPO Prospectus Risk Decoder API",
    description="FastAPI service serving pre-computed IPO DRHP risk factor analysis, severity scores, litigation load, obfuscation metrics, and disclosure distortion analysis.",
    version="1.2.0",
)

# CORS: only the local dev/preview frontends by default. A wildcard here would let any
# website you visit drive the local backend (e.g. trigger uploads that spend your Gemini quota).
# In production the frontend is served from the same origin, so no CORS is needed there.
_DEFAULT_ORIGINS = "http://localhost:3000,http://127.0.0.1:3000,http://localhost:4173,http://127.0.0.1:4173"
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in os.getenv("ALLOWED_ORIGINS", _DEFAULT_ORIGINS).split(",") if o.strip()],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


def _require_writes_enabled():
    if not WRITES_ENABLED:
        raise HTTPException(
            status_code=503,
            detail="This action writes to disk and only works when the backend runs locally (uvicorn).",
        )


# =====================================================================
# PYDANTIC RESPONSE MODELS
# =====================================================================

class CompanyInfo(BaseModel):
    company_id: str
    name: str
    sector: str


class RiskItem(BaseModel):
    company_id: str
    risk_number: int
    risk_text: str
    category: str
    score: int
    reasoning: str
    ddi_score: Optional[float] = None
    materiality_score: Optional[float] = None
    emphasis_score: Optional[float] = None
    readability_score: Optional[float] = None


class LitigationCaseItem(BaseModel):
    company_id: str
    case_id: int
    party_type: str
    case_text: str
    category: str
    reasoning: str


class CategoryPeerStat(BaseModel):
    category: str
    count: int
    company_pct: float
    all_company_avg_pct: float
    difference: float


class LitigationSummary(BaseModel):
    total_cases: int
    criminal_count: int
    civil_count: int
    tax_count: int
    regulatory_count: int
    other_count: int
    category_counts: Dict[str, int]
    party_type_breakdown: Dict[str, int]
    has_director_or_promoter_litigation: bool


class ObfuscationSummary(BaseModel):
    spearman_correlation: float
    p_value: float
    sample_size: int
    interpretation: str


class DDISummary(BaseModel):
    avg_materiality: float
    avg_emphasis: float
    avg_ddi: float
    buried_risk_count: int


class CompanySummary(BaseModel):
    company: CompanyInfo
    total_risks: int
    average_severity: float
    category_counts: Dict[str, int]
    comparison_mode: str
    comparison_notice: str
    peer_comparison: List[CategoryPeerStat]
    industry_summary: Optional[str] = None
    litigation_summary: Optional[LitigationSummary] = None
    obfuscation: Optional[ObfuscationSummary] = None
    ddi: Optional[DDISummary] = None


class OutlierRiskItem(BaseModel):
    company_id: str
    risk_number: int
    category: str
    score: int
    risk_snippet: str
    ddi_score: Optional[float] = None
    materiality_score: Optional[float] = None
    emphasis_score: Optional[float] = None
    readability_score: Optional[float] = None


class CompanyOutliers(BaseModel):
    company_id: str
    ddi_outliers: List[OutlierRiskItem]
    obfuscation_outliers: List[OutlierRiskItem]


# =====================================================================
# HELPER FUNCTIONS
# =====================================================================

def get_companies_list() -> List[Dict]:
    """Reads companies metadata from data/companies.csv."""
    if not COMPANIES_CSV.exists():
        raise HTTPException(status_code=500, detail=f"Metadata file {COMPANIES_CSV.name} not found.")
    df = pd.read_csv(COMPANIES_CSV)
    return df.to_dict(orient="records")


def find_company_by_id(company_id: str) -> Optional[Dict]:
    """Looks up company by company_id (case-insensitive)."""
    companies = get_companies_list()
    target = company_id.strip().lower()
    for c in companies:
        if str(c["company_id"]).strip().lower() == target:
            return c
    return None


def fetch_risks_for_company(company_id: str) -> List[Dict]:
    """Fetches scored risk items joined with DDI and Readability scores."""
    if not SCORED_RISKS_DB.exists():
        raise HTTPException(status_code=500, detail="Database scored_risks.db not found.")

    conn = sqlite3.connect(SCORED_RISKS_DB)
    cursor = conn.cursor()
    
    query = """
        SELECT s.company_id, s.risk_number, s.risk_text, s.category, s.score, s.reasoning,
               COALESCE(d.ddi_score, s.ddi_score, 0.0) as ddi_score,
               COALESCE(d.materiality_score, 0.0) as materiality_score,
               COALESCE(d.emphasis_score, 0.0) as emphasis_score,
               COALESCE(r.readability_score, s.readability_score, 0.0) as readability_score
        FROM scored_risks s
        LEFT JOIN risk_ddi d ON LOWER(s.company_id) = LOWER(d.company_id) AND s.risk_number = d.risk_number
        LEFT JOIN risk_readability r ON LOWER(s.company_id) = LOWER(r.company_id) AND s.risk_number = r.risk_number
        WHERE LOWER(s.company_id) = ? 
        ORDER BY s.risk_number ASC
    """
    
    try:
        cursor.execute(query, (company_id.strip().lower(),))
        rows = cursor.fetchall()
    except sqlite3.OperationalError:
        # Fallback to standard columns if tables missing
        cursor.execute("SELECT company_id, risk_number, risk_text, category, score, reasoning FROM scored_risks WHERE LOWER(company_id) = ? ORDER BY risk_number ASC", (company_id.strip().lower(),))
        raw_rows = cursor.fetchall()
        rows = [(r[0], r[1], r[2], r[3], r[4], r[5], 0.0, 0.0, 0.0, 0.0) for r in raw_rows]
    finally:
        conn.close()

    result = []
    for r in rows:
        result.append({
            "company_id": r[0],
            "risk_number": r[1],
            "risk_text": r[2],
            "category": r[3],
            "score": r[4],
            "reasoning": r[5],
            "ddi_score": round(float(r[6]), 2),
            "materiality_score": round(float(r[7]), 2),
            "emphasis_score": round(float(r[8]), 2),
            "readability_score": round(float(r[9]), 2),
        })
    return result


def fetch_litigation_for_company(company_id: str) -> List[Dict]:
    """Fetches litigation cases from SQLite litigation_scores table."""
    if not SCORED_RISKS_DB.exists():
        return []

    conn = sqlite3.connect(SCORED_RISKS_DB)
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            SELECT company_id, case_id, party_type, case_text, category, reasoning 
            FROM litigation_scores 
            WHERE LOWER(company_id) = ? 
            ORDER BY case_id ASC
            """,
            (company_id.strip().lower(),),
        )
        rows = cursor.fetchall()
    except sqlite3.OperationalError:
        rows = []
    finally:
        conn.close()

    result = []
    for r in rows:
        result.append({
            "company_id": r[0],
            "case_id": r[1],
            "party_type": r[2],
            "case_text": r[3],
            "category": r[4],
            "reasoning": r[5],
        })
    return result


def fetch_peer_stats_for_company(company_id: str) -> List[Dict]:
    """Fetches pre-computed peer stats from data/peer_stats.csv."""
    if not PEER_STATS_CSV.exists():
        return []
    df = pd.read_csv(PEER_STATS_CSV)
    c_df = df[df["company_id"].str.strip().str.lower() == company_id.strip().lower()]
    return c_df.to_dict(orient="records")


def fetch_industry_summary_for_company(company_id: str) -> str:
    """Fetches industry overview summary from data/industry_summaries.csv."""
    if not INDUSTRY_SUMMARIES_CSV.exists():
        return ""
    df = pd.read_csv(INDUSTRY_SUMMARIES_CSV)
    c_df = df[df["company_id"].str.strip().str.lower() == company_id.strip().lower()]
    if not c_df.empty and "summary_text" in c_df.columns:
        return str(c_df.iloc[0]["summary_text"])
    return ""


def fetch_litigation_summary_for_company(company_id: str) -> Dict:
    """Computes litigation load summary stats and party type breakdown."""
    cases = fetch_litigation_for_company(company_id)
    total_cases = len(cases)

    cat_counts = {"Criminal": 0, "Civil": 0, "Tax": 0, "Regulatory/SEBI": 0, "Other": 0}
    party_counts = {"company": 0, "director": 0, "promoter": 0}
    has_dir_promoter = False

    for c in cases:
        cat = c.get("category", "Other")
        if cat not in cat_counts:
            cat = "Other"
        cat_counts[cat] += 1

        ptype = str(c.get("party_type", "company")).strip().lower()
        if ptype in party_counts:
            party_counts[ptype] += 1
        else:
            party_counts["company"] += 1

        if ptype in ["director", "promoter"]:
            has_dir_promoter = True

    return {
        "total_cases": total_cases,
        "criminal_count": cat_counts["Criminal"],
        "civil_count": cat_counts["Civil"],
        "tax_count": cat_counts["Tax"],
        "regulatory_count": cat_counts["Regulatory/SEBI"],
        "other_count": cat_counts["Other"],
        "category_counts": cat_counts,
        "party_type_breakdown": party_counts,
        "has_director_or_promoter_litigation": has_dir_promoter,
    }


def fetch_obfuscation_summary_for_company(company_id: str) -> Optional[Dict]:
    """Fetches Spearman correlation metrics from data/obfuscation_report.csv."""
    if not OBFUSCATION_REPORT_CSV.exists():
        return None
    df = pd.read_csv(OBFUSCATION_REPORT_CSV)
    c_df = df[df["company_id"].str.strip().str.lower() == company_id.strip().lower()]
    if c_df.empty:
        return None
    row = c_df.iloc[0]
    return {
        "spearman_correlation": round(float(row["spearman_correlation"]), 4),
        "p_value": round(float(row["p_value"]), 4),
        "sample_size": int(row["sample_size"]),
        "interpretation": str(row["interpretation"]),
    }


def fetch_ddi_summary_for_company(company_id: str, risks: List[Dict]) -> Optional[Dict]:
    """Computes DDI summary metrics from company risks list."""
    if not risks:
        return None
    mats = [r["materiality_score"] for r in risks if r.get("materiality_score") is not None]
    emps = [r["emphasis_score"] for r in risks if r.get("emphasis_score") is not None]
    ddis = [r["ddi_score"] for r in risks if r.get("ddi_score") is not None]

    if not ddis:
        return None

    avg_mat = round(sum(mats) / len(mats), 2)
    avg_emp = round(sum(emps) / len(emps), 2)
    avg_ddi = round(sum(ddis) / len(ddis), 2)
    buried_count = len([d for d in ddis if d > 30.0])

    return {
        "avg_materiality": avg_mat,
        "avg_emphasis": avg_emp,
        "avg_ddi": avg_ddi,
        "buried_risk_count": buried_count,
    }


def fetch_outliers_for_company(company_id: str) -> Dict:
    """Fetches top DDI and Obfuscation outliers for a company from CSV files."""
    cid_target = company_id.strip().lower()
    ddi_outliers = []
    obf_outliers = []

    if DDI_OUTLIERS_CSV.exists():
        df_ddi = pd.read_csv(DDI_OUTLIERS_CSV)
        c_ddi = df_ddi[df_ddi["company_id"].str.strip().str.lower() == cid_target]
        for _, r in c_ddi.iterrows():
            ddi_outliers.append({
                "company_id": str(r["company_id"]),
                "risk_number": int(r["risk_number"]),
                "category": str(r["category"]),
                "score": int(r["score"]),
                "risk_snippet": str(r["risk_snippet"]),
                "materiality_score": round(float(r["materiality_score"]), 2),
                "emphasis_score": round(float(r["emphasis_score"]), 2),
                "ddi_score": round(float(r["ddi_score"]), 2),
            })

    if OBFUSCATION_OUTLIERS_CSV.exists():
        df_obf = pd.read_csv(OBFUSCATION_OUTLIERS_CSV)
        c_obf = df_obf[df_obf["company_id"].str.strip().str.lower() == cid_target]
        for _, r in c_obf.iterrows():
            obf_outliers.append({
                "company_id": str(r["company_id"]),
                "risk_number": int(r["risk_number"]),
                "category": str(r["category"]),
                "score": int(r["score"]),
                "risk_snippet": str(r["risk_snippet"]),
                "readability_score": round(float(r["readability_score"]), 2),
            })

    return {
        "company_id": company_id,
        "ddi_outliers": ddi_outliers,
        "obfuscation_outliers": obf_outliers,
    }


def _clean_value(v: Any) -> Any:
    """Converts pandas NaN/inf to None so the row serializes as valid JSON."""
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    return v


def _rows_for_company(csv_path: Path, company_id: str) -> List[Dict]:
    """Returns every row of a per-company CSV for one company, NaN-safe."""
    if not csv_path.exists():
        return []
    df = pd.read_csv(csv_path)
    if "company_id" not in df.columns:
        return []
    c_df = df[df["company_id"].astype(str).str.strip().str.lower() == company_id.strip().lower()]
    return [{k: _clean_value(v) for k, v in row.items()} for row in c_df.to_dict(orient="records")]


def _require_company(company_id: str) -> Dict:
    company = find_company_by_id(company_id)
    if not company:
        raise HTTPException(
            status_code=404,
            detail=f"Company with ID '{company_id}' not found. Available companies: {', '.join([c['company_id'] for c in get_companies_list()])}",
        )
    return company


# =====================================================================
# API ENDPOINTS
# =====================================================================

@app.get("/")
def read_index():
    return {"status": "online", "service": "IPO Prospectus Risk Decoder API", "api_root": "/api", "documentation": "/docs"}


@app.get("/api")
def read_root():
    return {
        "status": "online",
        "service": "IPO Prospectus Risk Decoder API",
        "version": "1.2.0",
        "documentation": "/docs",
    }


@app.get("/api/health")
def health_check():
    return {"status": "healthy", "database": SCORED_RISKS_DB.exists()}


# Endpoint 1: GET /companies
@app.get("/companies", response_model=List[CompanyInfo])
@app.get("/api/companies", response_model=List[CompanyInfo])
def get_companies():
    """Returns list of all processed companies (id, name, sector)."""
    return get_companies_list()


# Endpoint 2: GET /companies/{id}/risks
@app.get("/companies/{company_id}/risks", response_model=List[RiskItem])
@app.get("/api/companies/{company_id}/risks", response_model=List[RiskItem])
def get_company_risks(company_id: str):
    """Returns full risk factor list for a company with severity scores, reasoning, DDI, and readability metrics."""
    company = find_company_by_id(company_id)
    if not company:
        raise HTTPException(
            status_code=404,
            detail=f"Company with ID '{company_id}' not found. Available companies: {', '.join([c['company_id'] for c in get_companies_list()])}",
        )
    risks = fetch_risks_for_company(company_id)
    return risks


# Endpoint 3: GET /companies/{id}/summary
@app.get("/companies/{company_id}/summary", response_model=CompanySummary)
@app.get("/api/companies/{company_id}/summary", response_model=CompanySummary)
def get_company_summary(company_id: str):
    """Returns category breakdown counts, average severity, litigation load, obfuscation test, and DDI summary metrics."""
    company = find_company_by_id(company_id)
    if not company:
        raise HTTPException(
            status_code=404,
            detail=f"Company with ID '{company_id}' not found. Available companies: {', '.join([c['company_id'] for c in get_companies_list()])}",
        )

    risks = fetch_risks_for_company(company_id)
    if not risks:
        raise HTTPException(status_code=404, detail=f"No risk factors found in database for company '{company_id}'.")

    # Compute category breakdown and average severity
    total_risks = len(risks)
    scores = [r["score"] for r in risks]
    avg_severity = round(sum(scores) / total_risks, 2) if total_risks > 0 else 0.0

    category_counts = {}
    for r in risks:
        cat = r["category"]
        category_counts[cat] = category_counts.get(cat, 0) + 1

    peer_stats = fetch_peer_stats_for_company(company_id)
    industry_summary = fetch_industry_summary_for_company(company_id)
    litigation_summary = fetch_litigation_summary_for_company(company_id)
    obfuscation = fetch_obfuscation_summary_for_company(company_id)
    ddi = fetch_ddi_summary_for_company(company_id, risks)

    return {
        "company": company,
        "total_risks": total_risks,
        "average_severity": avg_severity,
        "category_counts": category_counts,
        "comparison_mode": "cross-company comparison",
        "comparison_notice": (
            "Notice: Each company in the v1 dataset belongs to a distinct sector. "
            "Metrics represent a cross-company dataset comparison baseline rather than same-sector peer comparison."
        ),
        "peer_comparison": peer_stats,
        "industry_summary": industry_summary,
        "litigation_summary": litigation_summary,
        "obfuscation": obfuscation,
        "ddi": ddi,
    }


# Endpoint 4: GET /companies/{id}/litigation
@app.get("/companies/{company_id}/litigation", response_model=List[LitigationCaseItem])
@app.get("/api/companies/{company_id}/litigation", response_model=List[LitigationCaseItem])
def get_company_litigation(company_id: str):
    """Returns full list of litigation cases for a company (case_text, party_type, category, reasoning)."""
    company = find_company_by_id(company_id)
    if not company:
        raise HTTPException(
            status_code=404,
            detail=f"Company with ID '{company_id}' not found. Available companies: {', '.join([c['company_id'] for c in get_companies_list()])}",
        )
    litigation_cases = fetch_litigation_for_company(company_id)
    return litigation_cases


# Endpoint 5: GET /companies/{id}/outliers
@app.get("/companies/{company_id}/outliers", response_model=CompanyOutliers)
@app.get("/api/companies/{company_id}/outliers", response_model=CompanyOutliers)
def get_company_outliers(company_id: str):
    """Returns top DDI outliers and top obfuscation outliers for a company."""
    company = find_company_by_id(company_id)
    if not company:
        raise HTTPException(
            status_code=404,
            detail=f"Company with ID '{company_id}' not found. Available companies: {', '.join([c['company_id'] for c in get_companies_list()])}",
        )
    return fetch_outliers_for_company(company_id)


# Endpoint: GET /companies/{id}/disclosures
@app.get("/companies/{company_id}/disclosures")
@app.get("/api/companies/{company_id}/disclosures")
def get_company_disclosures(company_id: str):
    """Returns the shadow-ledger cross-checks, use-of-proceeds allocation and promoter
    structure for a company. Each list is empty when that analysis isn't available
    (e.g. the shadow ledger is never generated for uploaded filings)."""
    _require_company(company_id)
    promoter_rows = _rows_for_company(PROMOTER_FLAGS_CSV, company_id)
    return {
        "company_id": company_id,
        "shadow_ledger": _rows_for_company(SHADOW_LEDGER_CSV, company_id),
        "proceeds": _rows_for_company(PROCEEDS_SUMMARY_CSV, company_id),
        "promoter": promoter_rows[0] if promoter_rows else None,
    }


# =====================================================================
# ACTIVE IPO BROWSER + PDF UPLOAD PIPELINE (local-only)
#
# Discovery-only browsing (GET /active-ipos) never triggers processing.
# POST /upload-drhp is the only path that invokes the LLM live, and only
# on an explicit, single user-initiated request. Local `uvicorn` only —
# not supported on the Vercel deployment (read-only filesystem, no
# configured timeout override for a 1-2 minute request).
# =====================================================================

@app.get("/active-ipos")
@app.get("/api/active-ipos")
def get_active_ipos():
    """Returns the cached active/upcoming mainboard IPO list. Refreshed only
    via POST /active-ipos/refresh — never automatically."""
    if not ACTIVE_IPOS_JSON.exists():
        raise HTTPException(
            status_code=404,
            detail="No cached active IPO list yet. Call POST /active-ipos/refresh first.",
        )
    with open(ACTIVE_IPOS_JSON) as f:
        return json.load(f)


@app.post("/active-ipos/refresh")
@app.post("/api/active-ipos/refresh")
def refresh_active_ipos():
    """Re-runs the chittorgarh.com scraper on demand and returns the refreshed list."""
    _require_writes_enabled()
    try:
        fetch_module = importlib.import_module("scripts.14_fetch_active_ipos")
        result = fetch_module.fetch_active_ipos()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to refresh active IPO list: {exc}")

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(ACTIVE_IPOS_JSON, "w") as f:
        json.dump(result, f, indent=2)
    return result


class UploadDrhpResponse(BaseModel):
    company_id: str
    company_name: str
    status: str
    steps_completed: List[str]


@app.post("/upload-drhp", response_model=UploadDrhpResponse)
@app.post("/api/upload-drhp", response_model=UploadDrhpResponse)
async def upload_drhp(
    file: UploadFile = File(...),
    company_name: str = Form(...),
    sector: str = Form("Uploaded"),
):
    """Uploads a DRHP PDF and runs the full analysis pipeline (1-4 minutes).
    The pipeline runs in a worker thread so the server keeps answering other
    requests meanwhile, and only one upload can run at a time. Local-only.
    """
    _require_writes_enabled()
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are accepted.")
    company_name = (company_name or "").strip()
    sector = (sector or "").strip()[:80] or "Uploaded"
    if not company_name:
        raise HTTPException(status_code=400, detail="company_name is required.")
    if len(company_name) > 120:
        raise HTTPException(status_code=400, detail="company_name must be 120 characters or fewer.")

    pipeline = importlib.import_module("scripts.15_process_uploaded_drhp")

    company_id = pipeline.slugify_company_id(company_name)
    if not company_id:
        raise HTTPException(status_code=400, detail="Could not derive a valid company_id from that company name.")

    existing = find_company_by_id(company_id)
    if existing:
        raise HTTPException(
            status_code=409,
            detail=f"A company with ID '{company_id}' already exists ('{existing['name']}'). Choose a different name.",
        )

    # Read at most MAX_UPLOAD_BYTES + 1 so an oversized upload is rejected without
    # holding an arbitrarily large body in memory.
    contents = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(contents) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail=f"PDF is larger than the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit.")
    if not contents.startswith(b"%PDF-"):
        raise HTTPException(status_code=400, detail="That file isn't a valid PDF.")
    # Parse in memory first: a corrupt PDF is rejected before anything touches disk.
    try:
        import pymupdf

        with pymupdf.open(stream=contents, filetype="pdf") as probe:
            if probe.page_count == 0:
                raise ValueError("no pages")
    except Exception:
        raise HTTPException(status_code=400, detail="That PDF couldn't be opened. It may be corrupt or password-protected.")

    if not _PIPELINE_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Another DRHP is already being processed. Try again when it finishes.")

    PDF_DIR.mkdir(parents=True, exist_ok=True)
    pdf_path = PDF_DIR / f"{company_id}.pdf"
    succeeded = False
    log_lines: List[str] = []
    try:
        with open(pdf_path, "wb") as f:
            f.write(contents)

        # Verify before committing to the full run so a non-DRHP gets a clean 400.
        try:
            is_drhp, _matched = pipeline.verify_is_drhp(pdf_path)
        except Exception:
            raise HTTPException(status_code=400, detail="That PDF couldn't be opened. It may be corrupt or password-protected.")
        if not is_drhp:
            raise HTTPException(
                status_code=400,
                detail="This doesn't appear to be a DRHP — no standard sections detected.",
            )

        try:
            steps_completed = await run_in_threadpool(
                pipeline.run_full_pipeline, pdf_path, company_id, company_name, sector, log_lines.append
            )
        except pipeline.PipelineStepError as exc:
            raise HTTPException(
                status_code=500,
                detail={"failed_step": exc.step, "message": exc.message, "log": log_lines},
            )
        except Exception as exc:
            raise HTTPException(
                status_code=500,
                detail={"failed_step": "unknown", "message": str(exc), "log": log_lines},
            )
        succeeded = True
    finally:
        try:
            if not succeeded:
                pdf_path.unlink(missing_ok=True)
        except OSError:
            pass  # e.g. Windows still holding a handle; never let cleanup skip the lock release
        finally:
            _PIPELINE_LOCK.release()

    return {
        "company_id": company_id,
        "company_name": company_name.strip(),
        "status": "complete",
        "steps_completed": steps_completed,
    }


# Endpoint 6: GET /methodology
@app.get("/methodology")
@app.get("/api/methodology")
def get_methodology():
    """Returns methodology details: severity rubric, how each dataset was scored, dataset limitations, and algorithmic formulas.
    Per-company statistics are read from the generated reports so they stay in sync with the data."""
    companies = get_companies_list()
    names = {str(c["company_id"]).lower(): c["name"] for c in companies}

    obfuscation_rows = []
    if OBFUSCATION_REPORT_CSV.exists():
        for r in pd.read_csv(OBFUSCATION_REPORT_CSV).to_dict(orient="records"):
            cid = str(r["company_id"]).lower()
            p = float(r["p_value"])
            label = (
                f"Combined dataset ({int(r['sample_size'])} risks)"
                if cid == "combined_all"
                else names.get(cid, r["company_id"]).split("(")[0].strip()
            )
            obfuscation_rows.append({
                "company": label,
                "spearman_rho": round(float(r["spearman_correlation"]), 4),
                "p_value": round(p, 4),
                "significance": "Statistically significant (p < 0.05)" if p < 0.05 else "Not significant",
                "finding": str(r["interpretation"]),
            })

    sectors = sorted({str(c["sector"]) for c in companies})
    one_per_sector = len(sectors) == len(companies)

    return {
        "rubric": {
            "scale": [
                {"score": 5, "label": "Severe", "description": "Quantified, material impact stated; risk has already materialized or is highly likely"},
                {"score": 4, "label": "High", "description": "Specific and material, but contingent/forward-looking"},
                {"score": 3, "label": "Moderate", "description": "Real but vague — no numbers, generic industry risk"},
                {"score": 2, "label": "Low", "description": "Boilerplate/standard risk present in nearly every DRHP in this industry, low specificity"},
                {"score": 1, "label": "Minimal", "description": "Reassurance-style language with no real substance"}
            ],
            "categories": ["Financial", "Legal", "Regulatory", "Operational", "Market", "Reputational"]
        },
        "scoring_provenance": {
            "threshold_required": "≥80% category match and ≥80% of scores within ±1 against a hand-labeled sample",
            "sources": [
                {
                    "scope": "Bundled filings (Paytm, Lohia Corp, Zomato)",
                    "engine": "Deterministic rubric heuristic",
                    "detail": "Keyword categorization plus quantification rules that map each risk onto the 1-5 rubric. Reproducible, no LLM call.",
                    "validation": "PENDING",
                },
                {
                    "scope": "Filings uploaded through Add company",
                    "engine": "Gemini (gemini-flash-latest)",
                    "detail": "Forced-JSON prompt with the rubric and three few-shot examples; every call must return a category, a 1-5 score and a reasoning sentence.",
                    "validation": "PENDING",
                },
            ],
            "note": (
                "No hand-labeled sample has been scored yet, so treat scores as unvalidated. The 100 examples in "
                "data/provisional_labels.csv were generated by the same heuristic and are used only as few-shot "
                "prompts, never as ground truth. Hand labels go in data/human_labels.csv (scripts/02_label_helper.py); "
                "scripts/04_validate_llm.py then reports agreement."
            ),
        },
        "ddi_methodology": {
            "title": "Disclosure Distortion Index (DDI)",
            "formula": "DDI = Materiality Score - Emphasis Score",
            "materiality_score": "M_i = min(100, 15*N_rupee + 12*N_pct + 10*N_metric + Bonus_large)",
            "emphasis_score": "E_i = 0.50*PositionScore + 0.30*HeaderScore + 0.20*LengthScore",
            "threshold": "DDI > +30.0 flags a 'Buried Important Risk' (high financial materiality, low placement emphasis).",
            "range": "[-100.0 to +100.0]"
        },
        "obfuscation_methodology": {
            "title": "Obfuscation Test (Flesch Readability vs Severity Correlation)",
            "formula": "Spearman Rank Correlation (rho) between FRE Readability Score and Severity (1-5)",
            "hypothesis": "Higher severity risks correlate with LOWER readability (harder to read).",
            "per_company_results": obfuscation_rows,
        },
        "shadow_ledger_methodology": {
            "title": "Shadow Ledger Engine (Financial Statements Cross-Check)",
            "cross_checked_figures": ["Total Revenue", "Profit After Tax (PAT)", "Total Debt / Borrowings"],
            "equivalence_rules": [
                "Only compare figures for the exact same fiscal year.",
                "Only compare figures with identical accounting scope (Standalone vs Consolidated).",
                "Only compare figures measuring the exact same defined financial metric.",
                "Non-equivalent metrics (e.g. Sanctioned Credit Limits vs Balance Sheet Debt) are labeled 'Not Directly Comparable' with both values preserved."
            ],
            "confirmed_match_example": "Lohia Corp corporate guarantee of ₹413.00 Million on Page 323 Note 36 matched Risk #9 claim (₹413.00 Million, 0.0% difference)."
        },
        "proceeds_promoter_methodology": {
            "title": "Use of Proceeds & Promoter Structure Analysis",
            "execution": "Hand-researched with page citations for the bundled filings; LLM-extracted (best effort) for uploaded filings.",
            "proceeds_extraction": "Fund allocation from the 'Objects of the Offer' section of the DRHP.",
            "promoter_extraction": "Promoter structure from the cover page and 'Our Promoters' disclosures."
        },
        "limitations_notice": {
            "title": "Cross-company baseline, not a same-sector peer benchmark" if one_per_sector else "Benchmark baseline",
            "description": (
                f"The dataset has {len(companies)} companies across {len(sectors)} sectors ({', '.join(sectors)}). "
                + (
                    "Because every company sits in a different sector, benchmarks compare each filing against the "
                    "cross-company average rather than true same-sector peers."
                    if one_per_sector
                    else "Benchmarks compare each filing against the cross-company average across all sectors."
                )
            ),
        },
    }

