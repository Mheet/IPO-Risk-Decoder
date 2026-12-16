/**
 * API Service for IPO Prospectus Risk Decoder
 *
 * Requests go to same-origin /api/... by default: the Vite dev and preview servers
 * proxy /api to the local backend, and on Vercel /api is routed to the Python function.
 * Set VITE_API_BASE_URL to point the frontend at a backend on another origin.
 */

export const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '');

const companyPath = (companyId, suffix) =>
  `${API_BASE_URL}/api/companies/${encodeURIComponent(companyId)}/${suffix}`;

async function getJson(url, fallbackMessage) {
  let res;
  try {
    res = await fetch(url);
  } catch {
    throw new Error('Could not reach the backend. Is it running on port 8000?');
  }
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(typeof body.detail === 'string' ? body.detail : fallbackMessage);
  }
  return res.json();
}

// Offline fallback for the Methodology view if the backend is unreachable.
// Per-company statistics are omitted here: they only come from the live data.
export const STATIC_METHODOLOGY_DATA = {
  rubric: {
    scale: [
      { score: 5, label: "Severe", description: "Quantified, material impact stated; risk has already materialized or is highly likely" },
      { score: 4, label: "High", description: "Specific and material, but contingent/forward-looking" },
      { score: 3, label: "Moderate", description: "Real but vague — no numbers, generic industry risk" },
      { score: 2, label: "Low", description: "Boilerplate/standard risk present in nearly every DRHP in this industry, low specificity" },
      { score: 1, label: "Minimal", description: "Reassurance-style language with no real substance" }
    ],
    categories: ["Financial", "Legal", "Regulatory", "Operational", "Market", "Reputational"]
  },
  scoring_provenance: {
    threshold_required: "≥80% category match and ≥80% of scores within ±1 against a hand-labeled sample",
    sources: [
      { scope: "Bundled filings (Paytm, Lohia Corp, Zomato)", engine: "Deterministic rubric heuristic", detail: "Keyword categorization plus quantification rules mapped onto the 1-5 rubric.", validation: "PENDING" },
      { scope: "Filings uploaded through Add company", engine: "Gemini (gemini-flash-latest)", detail: "Forced-JSON prompt with the rubric and few-shot examples.", validation: "PENDING" }
    ],
    note: "Scores are unvalidated until a hand-labeled sample is scored against them."
  },
  obfuscation_methodology: { per_company_results: [] },
  limitations_notice: {
    title: "Benchmark baseline",
    description: "Benchmarks compare each filing against the cross-company average across the dataset."
  }
};

export function fetchCompanies() {
  return getJson(`${API_BASE_URL}/api/companies`, 'Failed to fetch companies');
}

export function fetchCompanyDisclosures(companyId) {
  return getJson(companyPath(companyId, 'disclosures'), 'Failed to fetch disclosures');
}

export function fetchCompanySummary(companyId) {
  return getJson(companyPath(companyId, 'summary'), 'Failed to fetch summary');
}

export function fetchCompanyOutliers(companyId) {
  return getJson(companyPath(companyId, 'outliers'), 'Failed to fetch outliers');
}

export function fetchCompanyRisks(companyId) {
  return getJson(companyPath(companyId, 'risks'), 'Failed to fetch risks');
}

export function fetchCompanyLitigation(companyId) {
  return getJson(companyPath(companyId, 'litigation'), 'Failed to fetch litigation');
}

export function fetchActiveIpos() {
  return getJson(`${API_BASE_URL}/api/active-ipos`, 'Failed to fetch active IPO list');
}

export async function refreshActiveIpos() {
  const res = await fetch(`${API_BASE_URL}/api/active-ipos/refresh`, { method: 'POST' });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || 'Failed to refresh active IPO list');
  }
  return res.json();
}

/** Uploads a DRHP PDF and runs the full pipeline synchronously. Throws an
 * Error whose `.detail` carries the structured {failed_step, message, log}
 * payload when the backend reports a specific pipeline-step failure. */
export async function uploadDrhp(file, companyName, sector) {
  const formData = new FormData();
  formData.append('file', file);
  formData.append('company_name', companyName);
  if (sector) formData.append('sector', sector);

  const res = await fetch(`${API_BASE_URL}/api/upload-drhp`, {
    method: 'POST',
    body: formData,
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(
      typeof body.detail === 'string' ? body.detail : body.detail?.message || 'Upload failed'
    );
    err.detail = body.detail;
    throw err;
  }
  return body;
}

export async function fetchMethodology() {
  try {
    const res = await fetch(`${API_BASE_URL}/api/methodology`);
    if (!res.ok) return STATIC_METHODOLOGY_DATA;
    const data = await res.json();
    return data || STATIC_METHODOLOGY_DATA;
  } catch (err) {
    return STATIC_METHODOLOGY_DATA;
  }
}
