"""Fetch Drugs@FDA application history for every drug in data/seed/drug.tsv.

Writes data/reference/openfda_applications.json, a cache keyed by drug_id that
holds each matching NDA/BLA with its original approval and every approved
EFFICACY supplement. build.py reads only this cache, so builds stay offline and
reproducible; rerun this script to refresh it.

Usage: python3 scripts/fetch_openfda.py [drug_id ...]
"""

import csv
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "data" / "seed" / "drug.tsv"
CACHE = ROOT / "data" / "reference" / "openfda_applications.json"
ENDPOINT = "https://api.fda.gov/drug/drugsfda.json"


def query(search):
    url = f"{ENDPOINT}?search={urllib.parse.quote(search)}&limit=100"
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=30) as resp:
                return json.load(resp)["results"]
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return []
            if e.code in (429, 500, 502, 503):
                time.sleep(5 * (attempt + 1))
                continue
            raise
    raise RuntimeError(f"openFDA kept rate-limiting: {search}")


def iso(d):
    return f"{d[0:4]}-{d[4:6]}-{d[6:8]}"


def summarize(app):
    subs = [
        s
        for s in app.get("submissions", [])
        if s.get("submission_status") == "AP"
        and (s["submission_type"] == "ORIG" or s.get("submission_class_code") == "EFFICACY")
    ]
    subs.sort(key=lambda s: s["submission_status_date"])
    return {
        "application_number": app["application_number"],
        "sponsor_name": app.get("sponsor_name"),
        "brand_names": sorted({p.get("brand_name", "") for p in app.get("products", [])}),
        "submissions": [
            {
                "type": s["submission_type"],
                "number": s["submission_number"],
                "date": iso(s["submission_status_date"]),
                "class": s.get("submission_class_code"),
                "priority": s.get("review_priority"),
            }
            for s in subs
        ],
    }


def fetch(brand):
    # The quoted search finds hyphenated brands ("CYTOSAR-U"); the unquoted one
    # finds brands carrying a suffix ("DOXIL (LIPOSOMAL)").
    results = query(f'products.brand_name:"{brand.upper()}"')
    seen = {r["application_number"] for r in results}
    results += [r for r in query(f"products.brand_name:{brand.upper().replace(' ', '+')}") if r["application_number"] not in seen]
    # ANDAs are generic copies; their approval dates say nothing about the
    # innovator's indications, so only NDAs and BLAs are kept.
    apps = [r for r in results if r["application_number"].startswith(("NDA", "BLA"))]
    return [summarize(a) for a in apps if any(brand_matches(p.get("brand_name", ""), brand) for p in a.get("products", []))]


def brand_matches(product_brand, brand):
    """Exact match, or the brand followed by a packaging suffix ("JEVTANA KIT")."""
    product_brand, brand = product_brand.upper(), brand.upper()
    return product_brand == brand or product_brand.startswith(brand + " ")


def main(only):
    cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}
    with SEED.open() as f:
        drugs = list(csv.DictReader(f, delimiter="\t"))
    for d in drugs:
        if only and d["drug_id"] not in only:
            continue
        # CBER-regulated products (cell and gene therapies) are not in Drugs@FDA.
        if not d["brand_name"] or d["regulatory_center"] == "CBER":
            cache[d["drug_id"]] = []
            continue
        cache[d["drug_id"]] = fetch(d["brand_name"])
        n = len(cache[d["drug_id"]])
        print(f"{d['drug_id']:<16} {n} application(s)" + ("  <-- NOT FOUND" if n == 0 else ""))
        time.sleep(0.3)
    CACHE.write_text(json.dumps(cache, indent=1, sort_keys=True) + "\n")


if __name__ == "__main__":
    main(set(sys.argv[1:]))
