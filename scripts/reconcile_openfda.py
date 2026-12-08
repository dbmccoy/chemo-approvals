"""Check approval-fact dates against the cached Drugs@FDA submission history.

Every regulatory event in drug_approval.tsv -- an approval (start_date) or a
conversion/label change (end_date with reason CONVERTED, RESTRICTED or
SUPERSEDED) -- should coincide with an approved ORIG or EFFICACY submission on
the drug's NDA/BLA. This prints each date that does not, with the nearest
candidate dates, so the seed can be corrected. Withdrawals and
discontinuations are not FDA approval actions and are not checked.

Usage: python3 scripts/reconcile_openfda.py [--all]
"""

import bisect
import csv
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "data" / "reference" / "openfda_applications.json"
FACTS = ROOT / "data" / "seed" / "drug_approval.tsv"
CHECKED_END_REASONS = {"CONVERTED", "RESTRICTED", "SUPERSEDED"}


def event_dates(apps):
    return sorted({s["date"] for a in apps for s in a["submissions"]})


def nearest(dates, d, n=3):
    i = bisect.bisect_left(dates, d)
    window = dates[max(0, i - n) : i + n]
    return sorted(window, key=lambda x: abs((date.fromisoformat(x) - date.fromisoformat(d)).days))[:n]


def main(show_all):
    cache = json.loads(CACHE.read_text())
    with FACTS.open() as f:
        facts = list(csv.DictReader(f, delimiter="\t"))
    misses = 0
    for line, r in enumerate(facts, start=2):
        dates = event_dates(cache.get(r["drug_id"], []))
        if not dates:
            continue
        checks = [("start", r["start_date"])]
        if r["end_reason"] in CHECKED_END_REASONS:
            checks.append(("end", r["end_date"]))
        for which, d in checks:
            if d == "ORIG":
                continue
            ok = d in dates
            if ok and not show_all:
                continue
            misses += not ok
            hint = ", ".join(nearest(dates, d.replace("?", "01"))) if "-" in d else ""
            print(f"{'OK ' if ok else 'MISS'} line {line:<4} {r['drug_id']:<14} {r['disease_id']:<14} {which}={d:<11} nearest: {hint}")
    print(f"\n{misses} date(s) without a matching ORIG/EFFICACY submission")


if __name__ == "__main__":
    main("--all" in sys.argv)
