"""FDA approval events per drug, from every cached FDA source.

An event is a date on which FDA took an approval action on a drug's
application. build.py uses events to verify approval-fact dates, and
reconcile.py lists fact dates that match no event.
"""

import csv
import json
from pathlib import Path

REFERENCE = Path(__file__).resolve().parent.parent / "data" / "reference"


class Event:
    def __init__(self, date, source, status, kind):
        self.date = date
        self.source = source  # e.g. "NDA020449 SUPPL-5" or "BL 125643/248"
        self.status = status  # VerificationStatus written to the fact
        self.kind = kind  # "ORIG" or "SUPPL"


def load_events():
    """drug_id -> list of Event, sorted by date."""
    events = {}

    openfda = json.loads((REFERENCE / "openfda_applications.json").read_text())
    for drug_id, apps in openfda.items():
        for a in apps:
            for s in a["submissions"]:
                kind = "ORIG" if s["type"] == "ORIG" else "SUPPL"
                source = f"{a['application_number']} {'ORIG' if kind == 'ORIG' else 'SUPPL-' + s['number']}"
                events.setdefault(drug_id, []).append(Event(s["date"], source, "Date verified (openFDA)", kind))

    cber = json.loads((REFERENCE / "cber_approvals.json").read_text())
    for drug_id, product in cber.items():
        for letter in product["letters"]:
            kind = "ORIG" if (letter["stn"] or "").endswith("/0") else "SUPPL"
            source = f"BL {letter['stn'] or product['stn']}"
            events.setdefault(drug_id, []).append(Event(letter["date"], source, "Date verified (FDA CBER letter)", kind))

    with (REFERENCE / "cber_other_sources.tsv").open(newline="") as f:
        for r in csv.DictReader(f, delimiter="\t"):
            kind = "ORIG" if r["stn"].endswith("/0") else "SUPPL"
            events.setdefault(r["drug_id"], []).append(Event(r["date"], f"BL {r['stn']}", "Date verified (FDA press release)", kind))

    for evs in events.values():
        evs.sort(key=lambda e: e.date)
    return events
