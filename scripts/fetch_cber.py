"""Fetch FDA CBER approval letters for every CBER product in data/seed/drug.tsv.

Cell and gene therapies are licensed by CBER and are not in Drugs@FDA, so
openFDA has no history for them. Instead this script:

  1. reads FDA's "Approved Cellular and Gene Therapy Products" list to find
     each product's FDA page (matched on brand name),
  2. collects every approval letter linked from that page, and
  3. downloads each letter PDF and records its date, STN and the sentence
     saying what was approved.

Approvals too old to have letters on the product page (e.g. Provenge 2010,
Imlygic 2015) are curated by hand in data/reference/cber_other_sources.tsv,
each with an FDA source URL.

Writes data/reference/cber_approvals.json; build.py reads only that cache.

Requires pypdf (pip install pypdf); nothing else in the repo does.
Usage: python3 scripts/fetch_cber.py [drug_id ...]
"""

import csv
import html
import io
import json
import re
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import pypdf

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "data" / "seed" / "drug.tsv"
CACHE = ROOT / "data" / "reference" / "cber_approvals.json"
FDA = "https://www.fda.gov"
PRODUCT_LIST = f"{FDA}/vaccines-blood-biologics/cellular-gene-therapy-products/approved-cellular-and-gene-therapy-products"
MONTH_DATE = re.compile(r"(January|February|March|April|May|June|July|August|September|October|November|December) (\d{1,2}), (\d{4})")


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.read()
        except OSError:
            if attempt == 2:
                raise
            time.sleep(5)


def links(page_html):
    for href, text in re.findall(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', page_html, re.S):
        yield href, html.unescape(re.sub(r"<[^>]+>|&nbsp;", " ", text)).strip()


def absolute(href):
    return href if href.startswith("http") else FDA + href


def product_pages():
    """Brand name (upper case) -> product page URL."""
    page = get(PRODUCT_LIST).decode("utf-8", "ignore")
    pages = {}
    for href, text in links(page):
        m = re.match(r"([A-Z][A-Z0-9\- ]+?)\s*(\(|,|$)", text)
        if m and "/vaccines-blood-biologics/" in href:
            pages.setdefault(m.group(1).strip(), absolute(href))
    return pages


def page_text(page_html):
    body = page_html[page_html.find("<main") :]
    body = re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", body)
    body = html.unescape(re.sub(r"<[^>]+>", " ", body))
    return "\n".join(re.sub(r"\s+", " ", line).strip() for line in body.splitlines() if line.strip())


def letter_summary(text):
    flat = re.sub(r"\s+", " ", text)
    stn = re.search(r"STN:?\s*(?:BLA?)?\s*#?\s*(\d{6})\s*/\s*(\d+)", flat)
    # Supplements say "We have approved your request ... to <change>";
    # original licenses say "... which is indicated for <indication>".
    for pattern in (r"We have approved your (?:request|supplement).*?\.(?= [A-Z])", r"(?:which is )?indicated for .*?\.(?= [A-Z])"):
        approved = re.search(pattern, flat)
        if approved:
            break
    return (f"{stn.group(1)}/{stn.group(2)}" if stn else None), (approved.group(0) if approved else None)


def fetch_product(url):
    page = get(url).decode("utf-8", "ignore")
    text = page_text(page)
    stn = re.search(r"STN:?\s*(?:BLA?\s*)?(\d{6})", text)
    indication = re.search(r"\nIndications?\s*:?\s*\n(.*?)\n(?:Product Information|Package Insert)", text, re.S)
    letters = []
    for href, title in links(page):
        if "/media/" not in href or "Letter" not in title or "History" in title or "Letters," in title:
            continue
        m = MONTH_DATE.search(title)
        if not m:
            continue
        letter_url = absolute(href).split("?")[0]
        pdf = pypdf.PdfReader(io.BytesIO(get(letter_url)))
        letter_stn, approved = letter_summary("\n".join(p.extract_text() or "" for p in pdf.pages[:4]))
        letters.append(
            {
                "date": datetime.strptime(m.group(0), "%B %d, %Y").date().isoformat(),
                "title": title,
                "stn": letter_stn,
                "approved": approved,
                "url": letter_url,
            }
        )
    letters.sort(key=lambda x: x["date"])
    return {
        "product_page": url,
        "stn": stn.group(1) if stn else None,
        "current_indication": indication.group(1).strip() if indication else None,
        "letters": letters,
    }


def main(only):
    cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}
    with SEED.open() as f:
        drugs = [d for d in csv.DictReader(f, delimiter="\t") if d["regulatory_center"] == "CBER"]
    pages = product_pages()
    for d in drugs:
        if only and d["drug_id"] not in only:
            continue
        url = pages.get(d["brand_name"].upper())
        if not url:
            print(f"{d['drug_id']:<14} NOT FOUND on FDA's approved cellular and gene therapy list")
            continue
        cache[d["drug_id"]] = fetch_product(url)
        print(f"{d['drug_id']:<14} {len(cache[d['drug_id']]['letters'])} approval letter(s)")
    CACHE.write_text(json.dumps(cache, indent=1, sort_keys=True, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main(set(sys.argv[1:]))
