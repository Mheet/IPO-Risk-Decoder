"""
Shared pieces for the related-entity / shell-company module (scripts 20-23):
database schema, company-name normalization and corporate-name matching.

Everything lives in its own SQLite file, data/related_entities.db, so this
module never writes to the core risk database (scored_risks.db).
"""

import re
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
PDF_DIR = DATA_DIR / "pdfs"
ENTITIES_DB = DATA_DIR / "related_entities.db"
COMPANIES_CSV = DATA_DIR / "companies.csv"

# The registry dataset on data.gov.in is a snapshot, not live MCA data.
REGISTRY_SNAPSHOT_DATE = "2023-11-03"

# Indian Corporate Identification Number, e.g. U74900KA2015PTC080961
CIN_REGEX = re.compile(r"\b([LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6})\b")
# LLP Identification Number, e.g. AAB-1234
LLPIN_REGEX = re.compile(r"\b([A-Z]{3}-\d{4})\b")

# A corporate name must end in one of these (optionally followed by a parenthetical
# such as "(formerly known as ...)" or "(w.e.f. ...)" and/or a ", Country" tail).
_SUFFIXES = [
    r"Private\s+Limited", r"Pvt\.?\s*Ltd\.?", r"Pte\.?\s*Ltd\.?", r"Pty\.?\s*(?:Ltd\.?|Limited)",
    r"Sdn\.?\s*Bhd\.?", r"Co\.?,?\s*(?:Ltd\.?|Limited)", r"Limited", r"Ltd\.?", r"LLP", r"L\.L\.P\.?",
    r"Inc\.?", r"LLC", r"L\.L\.C\.?", r"FZ\s*-?\s*LLC", r"FZE", r"FZCO", r"S\.?R\.?L\.?", r"S\.?p\.?A\.?",
    r"GmbH", r"B\.?V\.?", r"N\.?V\.?", r"Ltda\.?", r"Corp\.?", r"Corporation", r"S\.A\.?", r"SAS", r"ApS",
    r"AG", r"Anonim\s+Sirketi", r"Lda\.?", r"s\.r\.o\.?", r"WLL", r"PLC", r"Trust",
]
SUFFIX_PATTERN = r"(?:" + "|".join(_SUFFIXES) + r")"
_TAIL = r"(?:\s*\([^()]{0,160}\))*(?:\s*,\s*[A-Za-z .]{2,25})?(?:\s*\([^()]{0,160}\))*"
ENTITY_LINE_REGEX = re.compile(
    r"^(?:\d{1,3}\s*[.)]\s*|[ivx]{1,5}\s*[.)]\s*|[•\-–]\s*)?"   # optional list marker
    r"([A-Z0-9][A-Za-z0-9&.,'’()/+\- ]{1,150}?\b" + SUFFIX_PATTERN + r")" + r"(" + _TAIL + r")\s*[.;,]?\s*$"
)

# Words that make a "name" ending in Limited etc. actually a sentence fragment.
_SENTENCE_WORDS = re.compile(
    r"\b(?:the|our|is|are|was|were|has|have|had|which|that|with|by|of the|pursuant|including|"
    r"incorporated|registered|engaged|business|company is|for the|as on|see|page)\b",
    re.IGNORECASE,
)


# Table row labels that PDF text extraction glues onto the front of an entity name.
_LABEL_WORDS = {
    "others", "other", "leased", "total", "less", "add", "balance", "amount", "amounts", "name", "names",
    "particulars", "nature", "recovered", "wholly", "owned", "step", "down", "associate", "associates",
    "subsidiary", "subsidiaries", "joint", "venture", "ventures", "transactions", "transaction", "with",
    "closing", "opening", "outstanding", "sale", "purchase", "purchases", "loan", "loans", "investment",
    "investments", "interest", "income", "expense", "expenses", "payable", "receivable", "trade",
    "reimbursement", "remuneration", "rent", "deposit", "deposits", "advance", "advances", "given", "taken",
    "received", "paid", "guarantee", "guarantees", "equity", "disposal", "service", "services", "fees",
    "key", "management", "personnel", "enterprises", "entities", "relatives", "holding", "company", "companies",
}
_CONNECTORS = {"and", "of", "for", "the", "de", "da", "do", "du", "la", "le", "van", "von", "e", "y", "et", "in", "on"}


def _strip_leading_labels(name: str) -> str:
    tokens = name.split(" ")
    # Drop leading amount fragments ("2,413", "00", "85") left over from table columns.
    while tokens and re.fullmatch(r"\(?[\d,.\-–]+\)?\*?", tokens[0]):
        tokens.pop(0)
    # A label is everything up to the last plain lowercase word before the name proper
    # ("Loan given Zomato ..." -> "Zomato ..."), ignoring connectors inside real names.
    last_lower = -1
    for i, tok in enumerate(tokens):
        word = tok.strip(",.;:()")
        if re.fullmatch(r"[a-z]{2,}", word) and word not in _CONNECTORS:
            last_lower = i
    if last_lower >= 0:
        tokens = tokens[last_lower + 1:]
    # Then capitalized label words at the front ("Others Paytm ...", "Wholly owned subsidiaries ...").
    while len(tokens) > 2 and (
        tokens[0].strip(",.;:").lower() in _LABEL_WORDS or tokens[0].strip(",.;:").lower() in _CONNECTORS
    ):
        tokens.pop(0)
    return " ".join(tokens)


def clean_entity_name(raw: str) -> str:
    """Strips list markers, row labels, parentheticals and quotes so the name can be matched."""
    name = re.sub(r"^\s*(?:\d{1,3}\s*[.)]|[ivx]{1,5}\s*[.)]|[•\-–])\s*", "", raw)
    name = re.sub(r"\([^()]*\)", " ", name)
    name = re.sub(r"[“”\"]", "", name)
    name = re.sub(r"\s+", " ", name).strip(" ,.;")
    name = _strip_leading_labels(name)
    return name.strip(" ,.;-–")


_SPLIT_AFTER_SUFFIX = re.compile(
    r"(\b" + r"(?i:Private\s+Limited|Pvt\.?\s*Ltd\.?|Pte\.?\s*Ltd\.?|Limited|Ltd\.?|LLP|Inc\.?|LLC|FZE|SpA|S\.?R\.?L\.?|GmbH|Lda|WLL|S\.A\.C\.?|Sdn\.?\s*Bhd\.?)"
    r"(?:\s*,\s*(?:India|UAE|USA|UK|Singapore|Srilanka|Sri Lanka|Italy|Brazil|Panama|Mauritius))?)"
    r"\s*[-–]?\s+(?=[A-Z])"
)


def split_merged_names(name: str):
    """Splits a line that holds two entities side by side (two-column PDF lists), e.g.
    "Zomato Ireland Limited - Jordan Zomato Media Private Limited, Singapore"."""
    parts = []
    rest = name
    while True:
        m = _SPLIT_AFTER_SUFFIX.search(rest)
        if not m:
            break
        head = rest[: m.end(1)].strip(" -–,")
        tail = rest[m.end():]
        tail_core = re.sub(r",\s*[A-Za-z .]{2,25}$", "", tail.split("(")[0].strip())
        if len(head.split()) < 2 or not re.search(r"(?i:" + SUFFIX_PATTERN + r")\s*$", tail_core):
            break
        parts.append(head)
        rest = tail
    parts.append(rest.strip())
    return [p for p in parts if p]


def light_normalize(text: str) -> str:
    """Same canonical spelling rules as normalize_name, but without stripping labels or
    parentheticals: used to test whether arbitrary row text *starts with* a known name."""
    n = re.sub(r"\([^()]*\)", " ", text).lower().replace("&", " and ")
    n = re.sub(r"\bpvt\b\.?", "private", n)
    n = re.sub(r"\bltd\b\.?", "limited", n)
    n = re.sub(r"\bco\b\.?", "company", n)
    n = re.sub(r"[^a-z0-9 ]", " ", n)
    return re.sub(r"\s+", " ", n).strip()


def normalize_name(name: str) -> str:
    """Canonical key for comparing company names across documents and the registry."""
    n = clean_entity_name(name).lower()
    n = n.replace("&", " and ")
    n = re.sub(r"\bpvt\b\.?", "private", n)
    n = re.sub(r"\bltd\b\.?", "limited", n)
    n = re.sub(r"\bco\b\.?", "company", n)
    n = re.sub(r"\(india\)", "india", n)
    n = re.sub(r"[^a-z0-9 ]", " ", n)
    n = re.sub(r"\s+", " ", n).strip()
    # Drop a trailing country tail that some DRHPs append (", UAE", ", Italy", ", India")
    n = re.sub(
        r"\s+(?:india|uae|usa|uk|italy|brazil|singapore|srilanka|sri lanka|germany|mauritius|netherlands|"
        r"hong kong|china|japan|canada|australia|new zealand|indonesia|chile|ireland|portugal|turkey)$",
        "",
        n,
    ) if not n.endswith(("limited", "llp")) else n
    return n


def parse_entity_line(line: str):
    """Returns (display_name, tail_text) if the line is a corporate name, else None."""
    s = re.sub(r"\s+", " ", line).strip()
    if len(s) < 6 or len(s) > 260:
        return None
    m = ENTITY_LINE_REGEX.match(s)
    if not m:
        return None
    name = m.group(1).strip()
    if _SENTENCE_WORDS.search(name) and len(name.split()) > 6:
        return None
    cleaned = clean_entity_name(name + m.group(2))
    # A real name has at least one distinctive word besides the legal suffix.
    core = re.sub(SUFFIX_PATTERN + r"\s*$", "", cleaned.split(",")[0]).strip()
    if len(cleaned.split()) < 2 or len(core) < 3 or core.lower() in _LABEL_WORDS:
        return None
    return cleaned, (m.group(2) or "").strip()


def is_indian_company_name(name: str) -> bool:
    """Indian registry only covers Indian companies/LLPs; foreign entities are labeled, not flagged."""
    n = normalize_name(name)
    foreign = re.search(
        r"\b(pte|pty|sdn|bhd|inc|llc|fze|fzco|fz llc|srl|spa|gmbh|bv|nv|ltda|corp|corporation|sa|sas|aps|ag|"
        r"anonim|sirketi|lda|sro|wll|plc|unipessoal)\b",
        n,
    )
    return not foreign


def connect():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(ENTITIES_DB)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS related_entities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id TEXT NOT NULL,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL,
    cin TEXT,
    incorporation_date TEXT,
    is_indian INTEGER NOT NULL,
    UNIQUE(company_id, name_key)
);
CREATE TABLE IF NOT EXISTS entity_relationships (
    entity_id INTEGER NOT NULL REFERENCES related_entities(id) ON DELETE CASCADE,
    relationship TEXT NOT NULL,
    source_page INTEGER NOT NULL,
    evidence TEXT NOT NULL,
    UNIQUE(entity_id, relationship, source_page)
);
CREATE TABLE IF NOT EXISTS related_party_transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id INTEGER NOT NULL REFERENCES related_entities(id) ON DELETE CASCADE,
    transaction_type TEXT NOT NULL,
    fiscal_year TEXT NOT NULL,
    amount_inr_mn REAL,
    source_page INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS registry_cache (
    lookup_key TEXT PRIMARY KEY,
    response_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS registry_matches (
    entity_id INTEGER PRIMARY KEY REFERENCES related_entities(id) ON DELETE CASCADE,
    match_method TEXT NOT NULL,
    match_confidence REAL NOT NULL,
    cin TEXT,
    registry_name TEXT,
    company_status TEXT,
    company_class TEXT,
    company_category TEXT,
    authorized_capital REAL,
    paidup_capital REAL,
    date_of_registration TEXT,
    registered_state TEXT,
    principal_business_activity TEXT,
    registered_office_address TEXT,
    snapshot_date TEXT NOT NULL,
    matched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS entity_flags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id INTEGER NOT NULL REFERENCES related_entities(id) ON DELETE CASCADE,
    flag_code TEXT NOT NULL,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT NOT NULL,
    source_page INTEGER,
    UNIQUE(entity_id, flag_code)
);
"""


def ensure_schema(conn):
    conn.executescript(SCHEMA)
    conn.commit()
