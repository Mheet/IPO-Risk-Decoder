"""
Script 14: Fetch recent IPO draft offer documents filed with SEBI.

Discovery-only. Does NOT trigger any LLM/processing -- it just refreshes the
cached snapshot at data/active_ipos.json so the frontend can browse it.

Source: SEBI's official "Draft Offer Documents filed with SEBI" listing
(Filings > Public Issues). It's server-rendered HTML, and every entry links to
a SEBI filing page that embeds the DRHP PDF itself. The previous source was a
third-party site's undocumented JSON API, which broke without notice.

Per project convention: if the page can't be parsed cleanly, this fails loudly
(raises / non-zero exit) rather than writing an empty or partial file.
"""

import json
import re
import sys
from datetime import datetime, timezone
from html import unescape
from pathlib import Path

import requests

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
OUTPUT_JSON = DATA_DIR / "active_ipos.json"

LISTING_URL = "https://www.sebi.gov.in/sebiweb/home/HomeAction.do?doListing=yes&sid=3&ssid=15&smid=10"
PAGINATION_URL = "https://www.sebi.gov.in/sebiweb/ajax/home/getnewslistinfo.jsp"
DATA_API_URL = LISTING_URL  # kept for callers that report the source
PAGES_TO_FETCH = 4  # 25 filings per page, roughly the last 4-5 months

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Referer": LISTING_URL,
}

# Order matters: the first pattern found in the title wins.
DOC_TYPES = [
    (r"addendum", "Addendum to DRHP"),
    (r"corrigendum", "Corrigendum"),
    (r"notice", "Notice to investors"),
    (r"\budrhp\b|updated\s+draft", "Updated DRHP (pre-filed)"),
    (r"\bdrhp\b|draft\s+red\s+herring", "DRHP filed"),
    (r"\bdlof\b|draft\s+letter\s+of\s+offer", "Draft letter of offer"),
]
SPLIT_REGEX = re.compile(
    r"\s*(?:[-–—_:]|\s)\s*(?=(?:addendum|corrigendum|notice|udrhp|drhp|draft|dlof|updated)\b)",
    re.IGNORECASE,
)


def _classify(title: str) -> str:
    lower = title.lower()
    for pattern, label in DOC_TYPES:
        if re.search(pattern, lower):
            return label
    return "Other filing"


def _company_from_title(title: str) -> str:
    parts = SPLIT_REGEX.split(title, maxsplit=1)
    name = parts[0] if parts else title
    return re.sub(r"[\s\-–—_:]+$", "", name).strip()


def _parse_rows(html: str, page_label: str):
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S)
    if len(rows) < 2:
        raise RuntimeError(
            f"SEBI listing {page_label} has no table rows -- the page layout has likely changed."
        )
    parsed = []
    for row in rows[1:]:  # first row is the header
        # SEBI's markup leaves the second <td> unclosed, so only the date cell is
        # read as a cell; the link and title are matched directly.
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        # Page 1 uses double-quoted attributes, the paginated pages single quotes.
        link = re.search(r"<a href=[\"']([^\"']+)[\"']", row)
        title = re.search(r"class=[\"']points[\"']>\s*([^<]+)", row)
        if not cells or not link or not title:
            raise RuntimeError(
                f"Unexpected row shape on SEBI listing {page_label} -- the table structure may have changed. "
                f"Row preview: {row[:200]!r}"
            )
        date_text = re.sub(r"<[^>]+>", "", cells[0]).strip()
        try:
            filed = datetime.strptime(date_text, "%b %d, %Y")
        except ValueError as exc:
            raise RuntimeError(f"Unparseable filing date {date_text!r} on SEBI listing {page_label}.") from exc
        title_text = unescape(title.group(1)).strip()
        url = link.group(1)
        id_match = re.search(r"_(\d+)\.html", url)
        parsed.append(
            {
                "id": int(id_match.group(1)) if id_match else url,
                "company_name": _company_from_title(title_text),
                "document_title": title_text,
                "is_confidential_filing": False,
                "filing_status": _classify(title_text),
                "drhp_filing_date": filed.strftime("%d-%b-%Y"),
                "filed_on": filed.date().isoformat(),
                "industry": "",
                "source_url": url,
            }
        )
    return parsed


def fetch_active_ipos(pages: int = PAGES_TO_FETCH) -> dict:
    """Fetches and normalizes recent draft offer documents filed with SEBI.

    Raises RuntimeError with a clear message if the listing can't be parsed --
    never returns a silently empty or partial result.
    """
    session = requests.Session()
    try:
        first = session.get(LISTING_URL, headers=HEADERS, timeout=20)
    except requests.exceptions.RequestException as exc:
        raise RuntimeError(f"Could not reach SEBI's filings listing: {exc}") from exc
    if first.status_code != 200:
        raise RuntimeError(f"SEBI's filings listing returned HTTP {first.status_code} (expected 200).")

    filings = _parse_rows(first.content.decode("utf-8", errors="replace"), "page 1")

    ajax_headers = {**HEADERS, "X-Requested-With": "XMLHttpRequest"}
    for page in range(1, pages):
        form = {
            "nextValue": page, "next": "n", "search": "", "fromDate": "", "toDate": "",
            "fromYear": "", "toYear": "", "deptId": "", "sid": "3", "ssid": "15", "smid": "10",
            "ssidhidden": "15", "intmid": "-1", "sText": "", "ssText": "", "smText": "", "doDirect": page,
        }
        try:
            resp = session.post(PAGINATION_URL, data=form, headers=ajax_headers, timeout=20)
        except requests.exceptions.RequestException as exc:
            raise RuntimeError(f"Could not fetch page {page + 1} of SEBI's filings listing: {exc}") from exc
        if resp.status_code != 200:
            raise RuntimeError(f"Page {page + 1} of SEBI's filings listing returned HTTP {resp.status_code}.")
        filings.extend(_parse_rows(resp.content.decode("utf-8", errors="replace"), f"page {page + 1}"))

    # Keep only the most recent document per company (listing is newest-first).
    seen = set()
    latest = []
    for f in filings:
        key = f["company_name"].lower()
        if key not in seen:
            seen.add(key)
            latest.append(f)

    if not latest:
        raise RuntimeError("SEBI's filings listing returned zero filings -- refusing to write an empty list.")

    return {
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "source": LISTING_URL,
        "count": len(latest),
        "ipos": latest,
    }


def main():
    print("=" * 70)
    print("IPO Risk Decoder - Recent SEBI draft offer documents")
    print(f"Source: {LISTING_URL}")
    print("=" * 70)

    result = fetch_active_ipos()

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT_JSON, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)

    print(f"\nFetched {result['count']} companies with recent filings.")
    print(f"Saved to: {OUTPUT_JSON}\n")
    for ipo in result["ipos"][:5]:
        print(f"  - {ipo['company_name']} | {ipo['filing_status']} | Filed {ipo['drhp_filing_date']}")
    print("=" * 70)
    return result


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"\nFailed to fetch the SEBI filings list: {exc}", file=sys.stderr)
        sys.exit(1)
