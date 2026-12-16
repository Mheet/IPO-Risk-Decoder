"""
Script 20: Extract related entities from a DRHP.

Deterministic, no LLM. Reads the sections of the offer document where connected
entities are disclosed and records every entity with the relationship(s) it was
disclosed under and the page it was found on:

  - Our Group Companies               -> group_company
  - Promoter Group (entities)         -> promoter_group
  - Directors' "Other Directorships"  -> director_directorship
  - Related-party notes / summaries   -> subsidiary, associate, joint_venture,
                                         promoter_controlled, related_party, ...
  - Related-party transaction rows    -> amounts per fiscal year (₹ million)

CINs and incorporation dates are picked up wherever the document states them
next to an entity name. Results go to data/related_entities.db (scoped per
company; re-running replaces that company's rows only).

Usage:
    python scripts/20_extract_related_entities.py            # all companies with a PDF
    python scripts/20_extract_related_entities.py paytm      # one company
"""

import re
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd
import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts.entities_common import (  # noqa: E402
    CIN_REGEX,
    COMPANIES_CSV,
    PDF_DIR,
    SUFFIX_PATTERN,
    clean_entity_name,
    connect,
    ensure_schema,
    is_indian_company_name,
    light_normalize,
    normalize_name,
    parse_entity_line,
    split_merged_names,
)

# PDF file names used by the bundled filings; uploads are saved as <company_id>.pdf
PDF_NAMES = {"paytm": "Paytm.pdf"}

MAJOR_HEADERS = [
    "OUR MANAGEMENT", "OUR PROMOTERS AND PROMOTER GROUP", "OUR PROMOTER AND PROMOTER GROUP",
    "OUR GROUP COMPANIES", "GROUP COMPANIES", "DIVIDEND POLICY", "RELATED PARTY TRANSACTIONS",
    "FINANCIAL INFORMATION", "RESTATED FINANCIAL INFORMATION", "RESTATED FINANCIAL STATEMENTS",
    "OTHER FINANCIAL INFORMATION", "CAPITALISATION STATEMENT", "FINANCIAL INDEBTEDNESS",
    "OUTSTANDING LITIGATION AND MATERIAL DEVELOPMENTS", "GOVERNMENT AND OTHER APPROVALS",
    "OTHER REGULATORY AND STATUTORY DISCLOSURES", "HISTORY AND CERTAIN CORPORATE MATTERS",
    "KEY REGULATIONS AND POLICIES", "OUR BUSINESS", "SUMMARY OF RELATED PARTY TRANSACTIONS",
    "SECTION V FINANCIAL INFORMATION", "SECTION IV ABOUT OUR COMPANY", "SUMMARY OF FINANCIAL INFORMATION",
    "MANAGEMENT'S DISCUSSION AND ANALYSIS OF FINANCIAL CONDITION AND RESULTS OF OPERATIONS",
    "MANAGEMENT’S DISCUSSION AND ANALYSIS OF FINANCIAL CONDITION AND RESULTS OF OPERATIONS",
]

# Relationship headings used inside related-party name lists (checked in order).
RELATIONSHIP_HEADINGS = [
    (r"^step[\s-]*down\s+subsidiar", "subsidiary"),
    (r"^(?:wholly[\s-]*owned\s+)?subsidiar(?:y|ies)", "subsidiary"),
    (r"^(?:other\s+)?subsidiar(?:y|ies)", "subsidiary"),
    (r"^joint\s+ventures?", "joint_venture"),
    (r"^associates?", "associate"),
    (r"^(?:key\s+management|kmp|relatives\s+of)", "kmp_related"),
    (r"^(?:entities|enterprises|companies).*(?:control|influence|interest)", "promoter_controlled"),
    (r"^(?:entities|enterprises)\s+(?:controlled|owned)\s+by", "promoter_controlled"),
    (r"^(?:members\s+of\s+)?promoter\s+group", "promoter_group"),
    (r"^(?:ultimate\s+)?holding\s+compan", "holding_company"),
    (r"^fellow\s+subsidiar", "fellow_subsidiary"),
    (r"^trusts?|^trust\s+under|^employee\s+(?:welfare|benefit)\s+trust", "trust"),
    (r"^(?:other\s+)?related\s+part(?:y|ies)", "related_party"),
]

NOT_A_PREFIX = {
    "india", "uae", "usa", "uk", "singapore", "italy", "brazil", "panama", "mauritius", "china", "nepal",
    "indonesia", "others", "other", "total", "nil", "na", "subsidiaries", "associates", "trust", "trusts",
}
NUMBER_LINE = re.compile(r"^\(?-?[\d,]+(?:\.\d+)?\)?$|^-$|^–$|^—$|^nil$", re.IGNORECASE)
FY_REGEXES = [
    re.compile(r"(?:31(?:st)?\s+March|March\s+31)(?:st)?,?\s+(20\d\d)", re.IGNORECASE),
    re.compile(r"\b(?:FY|Fiscal|Financial\s+Year)\s*,?\s*(20\d\d)\b", re.IGNORECASE),
]
CEASED_REGEX = re.compile(
    r"ceased\s+(?:being|to\s+be)\s+(?:a\s+)?related\s+part|"
    r"\b(?:till|upto|up\s+to|until)\s+(?:\d{1,2}\s+[A-Za-z]+,?|[A-Za-z]+\s+\d{1,2},?)\s+(?:20\d\d|$)|closed\s+w\.?e\.?f",
    re.IGNORECASE,
)
INCORP_REGEX = re.compile(
    r"incorporated[^.]{0,140}?\bon\s+([A-Z][a-z]+\s+\d{1,2},\s+(?:19|20)\d\d|\d{1,2}\s+[A-Z][a-z]+\s+(?:19|20)\d\d)"
)
INLINE_ENTITY = re.compile(
    r"([A-Z][A-Za-z0-9&.'’\-]*(?:\s+(?:[A-Z(][A-Za-z0-9&.'’()\-]*|and|of|for|&))*?\s+" + SUFFIX_PATTERN + r")"
)


def _clean_lines(text: str):
    return [re.sub(r"\s+", " ", l).strip() for l in text.split("\n") if l.strip()]


def _header_of(page_text: str):
    for l in _clean_lines(page_text)[:8]:
        key = re.sub(r"[\s:–—\-]+", " ", l).strip().upper()
        if key in MAJOR_HEADERS:
            return key
    return None


def section_ranges(doc):
    """Maps each major header to its [start, end) page range (0-based), skipping front matter
    and contents pages, where the same headers appear as definitions or index entries."""
    headers = []
    for p in range(len(doc)):
        text = doc[p].get_text()
        if p < 20 or "TABLE OF CONTENTS" in text.upper():
            continue
        h = _header_of(text)
        if h and (not headers or headers[-1][0] != h):
            headers.append((h, p))
    ranges = {}
    for i, (h, start) in enumerate(headers):
        end = headers[i + 1][1] if i + 1 < len(headers) else min(len(doc), start + 40)
        ranges.setdefault(h, []).append((start, min(end, start + 60)))
    return ranges


def _is_name_prefix(line: str) -> bool:
    """A short Title-Case fragment that is probably the first half of a wrapped name
    ("Saumya Real" / "Estates Private Limited"), not a heading or a label."""
    if len(line) > 45 or NUMBER_LINE.match(line) or parse_entity_line(line):
        return False
    words = re.sub(r"^\d{1,3}\s*[.)]\s*", "", line).split()
    if not words or len(words) > 5:
        return False
    if any(re.fullmatch(r"[a-z]{2,}", w.strip(",.")) for w in words):
        return False
    low = line.lower()
    if len(words) == 1 and low.strip(" ,.") in NOT_A_PREFIX:
        return False
    if re.search(r"(?:limited|ltd\.?|llp|inc\.?|pvt\.?)\s*$", low):
        return False  # the previous line ends a different entity
    return not any(re.search(rx, low) for rx, _ in RELATIONSHIP_HEADINGS) and not low.rstrip(":").endswith(
        ("particulars", "name", "names", "total")
    )


def _iter_entity_lines(lines):
    """Yields (index, name, tail) for each corporate name in the lines. Handles names that
    wrap onto the next line, names whose first words sit on the previous line, and two
    entities printed side by side on one line."""
    i = 0
    while i < len(lines):
        parsed = None
        if i > 0 and _is_name_prefix(lines[i - 1]):
            parsed = parse_entity_line(lines[i - 1] + " " + lines[i])
        parsed = parsed or parse_entity_line(lines[i])
        step = 1
        if not parsed and i + 1 < len(lines) and len(lines[i]) < 90 and len(lines[i + 1]) < 60:
            parsed = parse_entity_line(lines[i] + " " + lines[i + 1])
            step = 2 if parsed else 1
        if parsed:
            for part in split_merged_names(parsed[0]):
                if len(part.split()) >= 2:
                    yield i, part, parsed[1]
        i += step


class Collector:
    def __init__(self, company_id: str, issuer_name: str):
        self.company_id = company_id
        self.issuer_keys = {normalize_name(issuer_name), normalize_name(issuer_name.split("(")[0])}
        self.entities = {}  # name_key -> dict
        self.relationships = set()  # (name_key, relationship, page, evidence)
        self.transactions = []  # (name_key, type, fy, amount, page)

    def add(self, name, relationship, page, evidence):
        key = normalize_name(name)
        if not key or key in self.issuer_keys or len(key) < 5:
            return None
        ent = self.entities.setdefault(
            key, {"name": clean_entity_name(name), "cin": None, "incorporation_date": None}
        )
        # Prefer the longest written form of the name as the display name.
        if len(clean_entity_name(name)) > len(ent["name"]):
            ent["name"] = clean_entity_name(name)
        self.relationships.add((key, relationship, page + 1, evidence[:300]))
        return key


GROUP_SECTION_STOP = re.compile(
    r"^(?:SECTION\s+[IVX]+|DIVIDEND POLICY|RESTATED|FINANCIAL INFORMATION|FINANCIAL STATEMENTS|"
    r"OUR PROMOTERS?|OUR MANAGEMENT|RELATED PARTY TRANSACTIONS)",
)


def extract_group_companies(doc, ranges, col):
    """Only numbered list items ("1. Name" or "1." on its own line, then the name) inside the
    Group Companies section count, and the section ends at the next major heading."""
    for header in ("OUR GROUP COMPANIES", "GROUP COMPANIES"):
        for start, _end in ranges.get(header, []):
            for p in range(start, min(len(doc), start + 15)):
                lines = _clean_lines(doc[p].get_text())
                if p > start and any(GROUP_SECTION_STOP.match(l.upper()) for l in lines[:6]):
                    break
                for idx, line in enumerate(lines):
                    numbered = re.match(r"^\d{1,2}\s*[.)]\s+\S", line)
                    after_marker = idx > 0 and re.fullmatch(r"\d{1,2}\s*[.)]?|[IVX]{1,4}\.", lines[idx - 1])
                    if not (numbered or after_marker):
                        continue
                    parsed = parse_entity_line(line) or (
                        parse_entity_line(line + " " + lines[idx + 1]) if idx + 1 < len(lines) else None
                    )
                    if parsed:
                        for part in split_merged_names(parsed[0]):
                            col.add(part, "group_company", p, "Listed under 'Our Group Companies'.")


def extract_promoter_group(doc, ranges, col):
    for header in ("OUR PROMOTERS AND PROMOTER GROUP", "OUR PROMOTER AND PROMOTER GROUP"):
        for start, end in ranges.get(header, []):
            active = False
            for p in range(start, end):
                lines = _clean_lines(doc[p].get_text())
                for idx, line in enumerate(lines):
                    if re.search(r"(?:entities|body\s+corporates?|companies)\s+forming\s+part\s+of", line, re.I):
                        active = True
                    elif active and re.search(r"^(?:C\.|other confirmations|shareholding of the promoter group)", line, re.I):
                        active = False
                if not active and not any(
                    re.search(r"forming\s+part\s+of", l, re.I) for l in lines
                ):
                    continue
                on = False
                for idx, line in enumerate(lines):
                    if re.search(r"(?:entities|body\s+corporates?|companies)\s+forming\s+part\s+of", line, re.I):
                        on = True
                        continue
                    if not on and p > start and active:
                        on = True
                    if on:
                        parsed = parse_entity_line(line) or (
                            parse_entity_line(line + " " + lines[idx + 1]) if idx + 1 < len(lines) else None
                        )
                        if parsed:
                            col.add(parsed[0], "promoter_group", p, f"Listed as a Promoter Group entity. {parsed[1]}".strip())


def extract_director_directorships(doc, ranges, col):
    for start, end in ranges.get("OUR MANAGEMENT", []):
        for p in range(start, min(end, start + 12)):
            text = doc[p].get_text()
            if not re.search(r"other\s+directorships", text, re.I):
                continue
            lines = _clean_lines(text)
            for _, name, tail in _iter_entity_lines(lines):
                col.add(name, "director_directorship", p, "Named among a director's other directorships.")


PERIOD_REGEX = re.compile(
    r"(?:31(?:st)?|30(?:th)?)\s+(March|December|September|June)(?:st)?,?\s+(20\d\d)|"
    r"(March|December|September|June)\s+(?:31|30)(?:st|th)?,?\s+(20\d\d)",
    re.IGNORECASE,
)


def _fiscal_years(page_text: str):
    """Column periods in the order they appear: "FY2021" for March year-ends, and e.g.
    "Dec-2020" for interim periods (stub-period columns are common in DRHPs)."""
    head = page_text[:2500]
    periods = []
    for m in PERIOD_REGEX.finditer(head):
        month = (m.group(1) or m.group(3)).lower()
        year = m.group(2) or m.group(4)
        label = f"FY{year}" if month == "march" else f"{month[:3].title()}-{year}"
        if label not in periods:
            periods.append(label)
    if periods:
        return periods
    for rx in FY_REGEXES[1:]:
        years = []
        for y in rx.findall(head):
            if y not in years:
                years.append(y)
        if years:
            return [f"FY{y}" for y in years]
    return []


def _unit_multiplier(page_text: str):
    t = page_text.lower()
    cur = r"(?:₹|rs\.?|inr|rupees)?"
    if re.search(r"in\s+" + cur + r"\s*lakhs?\b", t):
        return 0.1
    if re.search(r"in\s+" + cur + r"\s*crores?\b", t):
        return 10.0
    if re.search(r"in\s+" + cur + r"\s*millions?\b", t):
        return 1.0
    return None


def _to_number(s: str):
    s = s.strip().lower()
    if s in ("-", "–", "—", "nil"):
        return 0.0
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()").replace(",", "")
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


def extract_related_party_pages(doc, col, ranges):
    """Related-party name lists (with relationship headings) and transaction rows.
    Amounts are only read inside the related-party summary and financial statement
    sections; elsewhere (e.g. risk factors) figures near a name aren't transactions."""
    amount_pages = set()
    for header, spans in ranges.items():
        if "RELATED PARTY" in header or "FINANCIAL" in header or "RESTATED" in header:
            for start, end in spans:
                amount_pages.update(range(start, end))
    for p in range(20, len(doc)):
        text = doc[p].get_text()
        if not re.search(r"related\s+part(?:y|ies)", text, re.I):
            continue
        lines = _clean_lines(text)
        entity_lines = list(_iter_entity_lines(lines))
        if len(entity_lines) < 2:
            continue

        years = _fiscal_years(text)
        multiplier = _unit_multiplier(text)
        relationship = "related_party"
        last_label = None
        entity_at = {idx: (name, tail) for idx, name, tail in entity_lines}

        for idx, line in enumerate(lines):
            low = re.sub(r"^(?:[a-z]|[ivx]{1,4}|\d{1,2})\s*[.)]\s*|^\([a-z0-9]{1,4}\)\s*", "", line.lower())
            if idx not in entity_at:
                followed_by_number = idx + 1 < len(lines) and NUMBER_LINE.match(lines[idx + 1])
                for rx, rel in RELATIONSHIP_HEADINGS:
                    if len(line) < 110 and not followed_by_number and re.search(rx, low):
                        relationship = rel
                        break
                continue

            name, tail = entity_at[idx]
            evidence = "Disclosed in the related-party note."
            context = " ".join(lines[idx: idx + 2])
            ceased = CEASED_REGEX.search(tail) or CEASED_REGEX.search(context)
            if ceased:
                evidence += f" Relationship ended: {(tail or context)[:200]}"
            col.add(name, relationship, p, evidence)

        is_financial_page = p in amount_pages or FINANCIAL_PAGE_REGEX.search(text[:600])
        if years and multiplier is not None and is_financial_page:
            extract_transaction_rows(doc[p], p, years, multiplier, col)


def _table_rows(page, y_tolerance=2.5):
    """Rebuilds table rows from word coordinates: words whose vertical centers line up
    belong to the same row. Plain text order can't be trusted for these tables, as
    PDF extraction often emits a whole column of amounts before the names."""
    words = page.get_text("words")
    rows = []
    for w in sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0])):
        yc = (w[1] + w[3]) / 2
        if rows and abs(rows[-1]["y"] - yc) <= y_tolerance:
            rows[-1]["words"].append(w)
        else:
            rows.append({"y": yc, "words": [w]})
    out = []
    for r in rows:
        ws = sorted(r["words"], key=lambda w: w[0])
        numbers, text = [], []
        for w in ws:
            token = w[4]
            if NUMBER_LINE.match(token) and (numbers or text):
                numbers.append((w[0], _to_number(token)))
            elif not numbers:
                text.append(token)
            # text that appears after the amounts (footnote markers etc.) is ignored
        out.append((" ".join(text).strip(), [n for _, n in numbers]))
    return out


def _leading_entity(text: str, col):
    """If the row text starts with a known entity's name, returns (key, remainder)."""
    norm = light_normalize(text)
    best = None
    for key in col.entities:
        if norm.startswith(key + " ") or norm == key:
            if best is None or len(key) > len(best):
                best = key
    if not best:
        return None
    # Remainder = the row text after the name: drop as many normalized words as the key has.
    words = light_normalize(text).split()
    remainder_words = words[len(best.split()):]
    original = re.sub(r"\([^()]*\)", " ", text).split()
    remainder = " ".join(original[len(original) - len(remainder_words):]) if remainder_words else ""
    return best, remainder.strip(" *#")


# Running headers of financial-statement pages (e.g. "Notes to the Restated Consolidated
# Financial Information", "Annexure V") and of the related-party summary.
FINANCIAL_PAGE_REGEX = re.compile(
    r"notes\s+to\s+the\s+restated|restated\s+(?:consolidated|standalone)|annexure\s+[ivx]+|"
    r"summary\s+of\s+related\s+party|related\s+party\s+transactions\s*\(continued\)",
    re.IGNORECASE,
)

_NOT_A_TRANSACTION = re.compile(
    r"\btotal\b|sub-?total|revenue from operations|percentage|%|^\(?[a-e]\)|\([a-e]\)\s*$|set out|"
    r"\bduring\b|value less than|\bnote\b|\bended\b|\byear\b|\bmarch\b|\bdecember\b|particulars|"
    r"^nature of|^name of",
    re.IGNORECASE,
)


def _valid_label(label) -> bool:
    """A transaction type must read like one ("Sale of goods", "Loan given"), not a total,
    a footnote, a column header or a wrapped name fragment such as "Limited"."""
    if not label or len(label) > 80 or not label[0].isalpha():
        return False
    if not re.search(r"\b[a-z]{4,}\b", label.lower()) or re.fullmatch(r"(?i)(?:private\s+)?limited|ltd\.?|llp|inc\.?", label.strip()):
        return False
    return not _NOT_A_TRANSACTION.search(label)


def _leading_name_run(text: str) -> str:
    """The run of capitalized / name-like tokens at the start of a row."""
    run = []
    for tok in text.split():
        if re.match(r"^(?:[A-Z][\w.&'’-]*|[A-Z]{2,}|PT\.?|Sp|z\.o\.o|S\.?R\.?O\.?)$", tok) or tok.lower() in {"of", "and", "&"}:
            run.append(tok)
        else:
            break
    return " ".join(run)


FOREIGN_TAIL_TOKENS = {"z.o.o", "zoo", "sac", "s.a.c", "sa", "as", "oy", "kft", "sro", "s.r.o", "bdn", "bhd", "spa", "ltda", "gmbh", "bv", "ab", "pte", "llc", "inc"}


def _foreign_tail_index(run):
    """Index of a foreign legal-form token inside a name run ("Zomato Slovakia SRO ..."), if any."""
    for k, tok in enumerate(run[1:], start=1):
        if tok.lower().strip(".,").replace(".", "") in {t.replace(".", "") for t in FOREIGN_TAIL_TOKENS}:
            return k
    return None


def _starts_with_name(text: str, col=None) -> bool:
    """True when a row starts with an entity name rather than a transaction-type label:
    a dangling legal suffix carried over from a wrapped name ("Limited ..."), a run of
    capitalized words ending in a foreign legal form ("One97 Benin SA"), or opening
    words that match the start of a known entity ("Zomato Entertainment Private ...")."""
    run = _leading_name_run(text).split()
    if not run:
        return False
    if run[0].lower().strip(".") in {"limited", "ltd", "lda", "llp", "private"}:
        return True
    if text.startswith("("):
        return True  # a parenthetical carried over from a wrapped name, e.g. "(Lebanon ..."
    if len(run) >= 2 and _foreign_tail_index(run) is not None:
        return True
    if col is not None and len(run) >= 2:
        prefix = light_normalize(" ".join(run[:2]))
        return any(key.startswith(prefix + " ") for key in col.entities)
    return False


def extract_transaction_rows(page, p, years, multiplier, col):
    """Reads related-party amount rows. Two layouts are common:
      - label-first (Lohia, Paytm balances): a transaction-type row, then one row per
        counterparty with amounts per period;
      - entity-first (Zomato): "<counterparty> <transaction type> amounts", followed by
        more "<transaction type> amounts" rows for the same counterparty.
    """
    rows = []
    for text, numbers in _table_rows(page):
        stripped = re.sub(r"^\d{1,3}\s*[.)]?\s+", "", text).strip(" *#")
        if stripped:
            rows.append((stripped, numbers))
    entity_first = sum(
        1
        for text, numbers in rows
        if numbers and (lead := _leading_entity(text, col)) and _valid_label(lead[1])
    ) >= 2

    def record(key, label, numbers):
        if not _valid_label(label) or not numbers or len(numbers) > len(years):
            return
        if any(float(n).is_integer() and 1990 <= n <= 2035 for n in numbers if n):
            return  # a header row of years, not amounts
        for fy, amt in zip(years, numbers):
            if amt is not None:
                col.transactions.append((key, label[:120], fy, round(amt * multiplier, 4), p + 1))

    label, current = None, None
    skip_next_prefix = 0
    for i, (text, numbers) in enumerate(rows):
        parsed = parse_entity_line(text)
        lead = _leading_entity(text, col)
        if entity_first:
            if skip_next_prefix:
                # Second half of a name that wrapped from the previous row: drop the name
                # words and read the rest of the row as a transaction type.
                words = text.split()
                rest = " ".join(words[skip_next_prefix:])
                skip_next_prefix = 0
                if current and numbers:
                    record(current, rest, numbers)
                continue
            if lead and lead[1] and re.search(r"[a-z]{3}", lead[1]):
                current = lead[0]
                record(current, lead[1], numbers)
            elif lead:
                current = lead[0]
            elif _starts_with_name(text, col):
                # An entity name we don't know, or one wrapped onto the next row
                # ("Zomato Entertainment Private" / "Limited ..."): try to rejoin it.
                current = None
                run = _leading_name_run(text)
                run_tokens = run.split()
                k = _foreign_tail_index(run_tokens) if run_tokens else None
                if k is not None:
                    # "Zomato Slovakia SRO Investment in equity": the name ends at the legal form.
                    name = " ".join(run_tokens[: k + 1])
                    key = col.add(name, "related_party", p, "Named in a related-party transaction table.")
                    if key:
                        current = key
                        record(current, " ".join(text.split()[k + 1:]), numbers)
                    continue
                if i + 1 < len(rows):
                    nxt = rows[i + 1][0].split()
                    for take in (1, 2):
                        candidate = run + " " + " ".join(nxt[:take])
                        hit = _leading_entity(candidate, col)
                        if hit and not hit[1]:
                            current = hit[0]
                            record(current, " ".join(text.split()[len(run.split()):]), numbers)
                            skip_next_prefix = take
                            break
            elif current and numbers and re.search(r"[a-z]{3}", text) and not parsed:
                if re.match(r"[A-Z(]", text):  # labels start with a capital; fragments don't
                    record(current, text, numbers)
            elif not numbers and not re.search(r"[a-z]", text):
                current = None  # a heading such as a new numbered group
            continue

        if parsed and numbers:
            key = normalize_name(parsed[0])
            if key in col.entities:
                record(key, label, numbers)
            continue
        if not parsed and not lead and not _starts_with_name(text, col) and re.search(r"[a-z]{3}", text) and len(text) < 120:
            label = text


def attach_cins_and_dates(doc, col):
    """Links CINs and incorporation dates stated in the text to the nearest preceding entity name."""
    keys = set(col.entities)
    for p in range(len(doc)):
        text = re.sub(r"\s+", " ", doc[p].get_text())
        for m in CIN_REGEX.finditer(text):
            window = text[max(0, m.start() - 700): m.start()]
            names = [n for n in INLINE_ENTITY.findall(window)]
            for n in reversed(names):
                key = normalize_name(n)
                if key in keys and not col.entities[key]["cin"]:
                    col.entities[key]["cin"] = m.group(1)
                    inc = INCORP_REGEX.search(text[max(0, m.start() - 500): m.end() + 200])
                    if inc:
                        col.entities[key]["incorporation_date"] = _parse_date(inc.group(1))
                    break


def _parse_date(s: str):
    for fmt in ("%B %d, %Y", "%d %B %Y"):
        try:
            return datetime.strptime(s.strip(), fmt).date().isoformat()
        except ValueError:
            pass
    return None


def save(col):
    conn = connect()
    ensure_schema(conn)
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM related_entities WHERE company_id = ?", (col.company_id,))
        ids = {}
        for key, e in col.entities.items():
            cur.execute(
                "INSERT INTO related_entities (company_id, name, name_key, cin, incorporation_date, is_indian) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (col.company_id, e["name"], key, e["cin"], e["incorporation_date"],
                 1 if (e["cin"] or is_indian_company_name(e["name"])) else 0),
            )
            ids[key] = cur.lastrowid
        for key, rel, page, evidence in sorted(col.relationships):
            cur.execute(
                "INSERT OR IGNORE INTO entity_relationships (entity_id, relationship, source_page, evidence) VALUES (?, ?, ?, ?)",
                (ids[key], rel, page, evidence),
            )
        seen = set()
        for key, ttype, fy, amt, page in col.transactions:
            sig = (key, ttype, fy, amt)
            if sig in seen:  # standalone and consolidated notes often repeat the same rows
                continue
            seen.add(sig)
            cur.execute(
                "INSERT INTO related_party_transactions (entity_id, transaction_type, fiscal_year, amount_inr_mn, source_page) "
                "VALUES (?, ?, ?, ?, ?)",
                (ids[key], ttype, fy, amt, page),
            )
        conn.commit()
    finally:
        conn.close()


def pdf_path_for(company_id: str) -> Path:
    return PDF_DIR / PDF_NAMES.get(company_id, f"{company_id}.pdf")


def run(company_id: str):
    companies = pd.read_csv(COMPANIES_CSV)
    row = companies[companies["company_id"].str.lower() == company_id.lower()]
    if row.empty:
        raise ValueError(f"Unknown company_id '{company_id}'.")
    pdf = pdf_path_for(company_id)
    if not pdf.exists():
        raise FileNotFoundError(f"DRHP PDF not found at {pdf}.")

    doc = pymupdf.open(pdf)
    try:
        col = Collector(company_id, str(row.iloc[0]["name"]))
        ranges = section_ranges(doc)
        extract_group_companies(doc, ranges, col)
        extract_promoter_group(doc, ranges, col)
        extract_director_directorships(doc, ranges, col)
        extract_related_party_pages(doc, col, ranges)
        attach_cins_and_dates(doc, col)
    finally:
        doc.close()
    save(col)
    return {
        "company_id": company_id,
        "entities": len(col.entities),
        "with_cin": sum(1 for e in col.entities.values() if e["cin"]),
        "relationships": len(col.relationships),
        "transactions": len(col.transactions),
    }


def main(argv):
    targets = argv[1:] or [
        c for c in pd.read_csv(COMPANIES_CSV)["company_id"] if pdf_path_for(c).exists()
    ]
    for cid in targets:
        print(run(cid))


if __name__ == "__main__":
    main(sys.argv)
