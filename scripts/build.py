"""Build the Caboodle-style star schema from the seed CSVs.

Reads   data/seed/*.csv and data/reference/openfda_applications.json
Writes  data/caboodle/{DrugDim,DiseaseDim,ApprovalLevelDim,DrugApprovalFact}.csv
        sql/tsql/02_load.sql
        build/chemo.sqlite  (with --sqlite; used by the tests)

Validation errors abort the build, so a green build means the seed is
internally consistent.

Usage: python3 scripts/build.py [--sqlite PATH]
"""

import csv
import json
import re
import sqlite3
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "data" / "seed"
OUT = ROOT / "data" / "caboodle"
CACHE = ROOT / "data" / "reference" / "openfda_applications.json"
LOAD_SQL = ROOT / "sql" / "tsql" / "02_load.sql"

# Fixed so regenerated outputs only change when the data does.
SNAPSHOT = (SEED / "SNAPSHOT").read_text().strip()
INSTANT = f"{SNAPSHOT}T00:00:00"

# Caboodle reserved rows.
SPECIAL_ROWS = [(-1, "*Unspecified"), (-2, "*Not Applicable"), (-3, "*Deleted")]
OPEN_ENDED_DATE_KEY = -2

ICD10CM = re.compile(r"^[A-Z][0-9][0-9A-Z](\.[0-9A-Z]{1,4})?$")
ICDO3_TOPO = re.compile(r"^C\d\d\.\d$")
ICDO3_MORPH = re.compile(r"^\d{4}/[0-3]$")
BEHAVIOR = {"0": "Benign", "1": "Uncertain whether benign or malignant", "2": "In situ", "3": "Malignant, primary site"}
END_REASONS = {"CONVERTED", "WITHDRAWN", "RESTRICTED", "SUPERSEDED", "DISCONTINUED"}
PRECISION = {"D": "Day", "M": "Month", "Y": "Year"}


class SeedError(Exception):
    pass


def read(name):
    with (SEED / name).open(newline="") as f:
        return list(csv.DictReader(f))


def date_key(d):
    return int(d.replace("-", "")) if d else OPEN_ENDED_DATE_KEY


def check(cond, msg, errors):
    if not cond:
        errors.append(msg)


# ---------------------------------------------------------------- dimensions


def build_drug_dim(drugs, cache, errors):
    rows = []
    for key, d in enumerate(drugs, start=1):
        apps = cache.get(d["drug_id"])
        check(apps is not None, f"drug {d['drug_id']}: missing from openFDA cache; run scripts/fetch_openfda.py", errors)
        apps = apps or []
        origs = sorted(
            (s["date"], a["application_number"], a["sponsor_name"])
            for a in apps
            for s in a["submissions"]
            if s["type"] == "ORIG"
        )
        first = origs[0] if origs else (None, None, None)
        generic = d["generic_name"]
        brand = d["brand_name"] or None
        rows.append(
            {
                "DrugKey": key,
                "DurableKey": key,
                "DrugId": d["drug_id"],
                "Name": f"{brand} ({generic})" if brand else generic,
                "GenericName": generic,
                "BrandName": brand or "*Not Applicable",
                "PharmaceuticalClass": d["pharmaceutical_class"],
                "PharmaceuticalSubclass": d["pharmaceutical_subclass"],
                "Route": d["route"],
                "IsCytotoxic": int(d["is_cytotoxic"]),
                "MoleculeType": d["molecule_type"],
                "FdaApplicationNumber": first[1],
                "FdaSponsorName": first[2],
                "FdaFirstApprovalDate": first[0],
                "StartDate": "1900-01-01",
                "EndDate": None,
                "IsCurrent": 1,
                **audit(),
            }
        )
    return rows


def build_disease_dim(diseases, errors):
    rows = []
    for key, d in enumerate(diseases, start=1):
        check(ICD10CM.match(d["icd10_code"]), f"disease {d['disease_id']}: bad ICD-10-CM code {d['icd10_code']}", errors)
        check(ICDO3_TOPO.match(d["icdo3_topography_code"]), f"disease {d['disease_id']}: bad ICD-O-3 topography {d['icdo3_topography_code']}", errors)
        check(ICDO3_MORPH.match(d["icdo3_morphology_code"]), f"disease {d['disease_id']}: bad ICD-O-3 morphology {d['icdo3_morphology_code']}", errors)
        histology, _, behavior = d["icdo3_morphology_code"].partition("/")
        rows.append(
            {
                "DiseaseKey": key,
                "DurableKey": key,
                "DiseaseId": d["disease_id"],
                "Name": d["disease_name"],
                "DiseaseGroup": d["disease_group"],
                "Icd10Code": d["icd10_code"],
                "Icd10Description": d["icd10_description"],
                "IcdO3TopographyCode": d["icdo3_topography_code"],
                "IcdO3TopographyDescription": d["icdo3_topography_description"],
                "IcdO3MorphologyCode": d["icdo3_morphology_code"],
                "IcdO3MorphologyDescription": d["icdo3_morphology_description"],
                "IcdO3HistologyCode": histology,
                "IcdO3BehaviorCode": behavior,
                "IcdO3BehaviorDescription": BEHAVIOR.get(behavior),
                "StartDate": "1900-01-01",
                "EndDate": None,
                "IsCurrent": 1,
                **audit(),
            }
        )
    return rows


def build_level_dim(levels):
    return [
        {
            "ApprovalLevelKey": key,
            "ApprovalLevelId": lv["approval_level_id"],
            "Agency": lv["agency"],
            "AgencyName": lv["agency_name"],
            "Name": lv["level_name"],
            "Description": lv["level_description"],
            "IsFullApproval": int(lv["is_full_approval"]),
            "RequiresConfirmatoryTrial": int(lv["requires_confirmatory_trial"]),
            **audit(),
        }
        for key, lv in enumerate(levels, start=1)
    ]


def audit():
    return {"_CreationInstant": INSTANT, "_LastUpdatedInstant": INSTANT, "_IsInferred": 0, "_IsDeleted": 0}


# ---------------------------------------------------------------------- fact


def find_submission(apps, d):
    """The ORIG/EFFICACY submission approved on date d, if any."""
    for a in apps:
        for s in a["submissions"]:
            if s["date"] == d:
                kind = "ORIG" if s["type"] == "ORIG" else f"SUPPL-{s['number']}"
                return f"{a['application_number']} {kind}"
    return None


def first_orig(apps):
    origs = sorted((s["date"], a["application_number"]) for a in apps for s in a["submissions"] if s["type"] == "ORIG")
    return origs[0] if origs else (None, None)


def build_fact(facts, drug_by_id, disease_by_id, level_by_id, cache, errors):
    rows = []
    for key, f in enumerate(facts, start=1):
        where = f"drug_approval.csv line {key + 1} ({f['drug_id']}/{f['disease_id']})"
        drug = drug_by_id.get(f["drug_id"])
        disease = disease_by_id.get(f["disease_id"])
        level = level_by_id.get(f["approval_level"])
        check(drug, f"{where}: unknown drug_id", errors)
        check(disease, f"{where}: unknown disease_id", errors)
        check(level, f"{where}: unknown approval_level {f['approval_level']}", errors)
        if not (drug and disease and level):
            continue
        apps = cache.get(f["drug_id"], [])

        start = f["start_date"]
        if start == "ORIG":
            start, _ = first_orig(apps)
            check(start, f"{where}: start_date ORIG but no original application in openFDA cache", errors)
            if not start:
                continue
        end = f["end_date"] or None
        for label, d in (("start_date", start), ("end_date", end)):
            if d:
                try:
                    date.fromisoformat(d)
                except ValueError:
                    errors.append(f"{where}: {label} {d!r} is not YYYY-MM-DD")
                    end = None if label == "end_date" else end
        if end:
            check(start < end, f"{where}: start_date {start} is not before end_date {end}", errors)
        check(bool(end) == bool(f["end_reason"]), f"{where}: end_date and end_reason must be given together", errors)
        check(not f["end_reason"] or f["end_reason"] in END_REASONS, f"{where}: unknown end_reason {f['end_reason']}", errors)
        check(f["date_precision"] in PRECISION, f"{where}: date_precision must be D, M or Y", errors)

        source = find_submission(apps, start)
        rows.append(
            {
                "DrugApprovalKey": key,
                "DrugKey": drug["DrugKey"],
                "DrugDurableKey": drug["DurableKey"],
                "DiseaseKey": disease["DiseaseKey"],
                "DiseaseDurableKey": disease["DurableKey"],
                "ApprovalLevelKey": level["ApprovalLevelKey"],
                "StartDateKey": date_key(start),
                "EndDateKey": date_key(end),
                "StartDate": start,
                "EndDate": end,
                "DatePrecision": PRECISION[f["date_precision"]],
                "IsCurrent": int(end is None),
                "EndReason": f["end_reason"] or None,
                "LineOfTherapy": f["line_of_therapy"] or None,
                "TherapySetting": f["therapy_setting"] or None,
                "Population": f["population"] or None,
                "Regimen": f["regimen"] or None,
                "SourceSubmission": source,
                "VerificationStatus": "Date verified (openFDA)" if source else "Unverified",
                "Notes": f["notes"] or None,
                "Count": 1,
                **audit(),
            }
        )
    check_periods(rows, errors)
    return rows


def check_periods(rows, errors):
    """No two rows for the same approval grain may overlap in time, and every
    CONVERTED row must hand off to a regular approval starting that day."""
    grain = defaultdict(list)
    starts = defaultdict(set)
    for r in rows:
        k = (r["DrugKey"], r["DiseaseKey"], r["ApprovalLevelKey"], r["LineOfTherapy"], r["TherapySetting"], r["Population"], r["Regimen"])
        grain[k].append(r)
        starts[(r["DrugKey"], r["DiseaseKey"])].add((r["StartDate"], r["ApprovalLevelKey"]))
    for k, rs in grain.items():
        rs.sort(key=lambda r: r["StartDate"])
        for a, b in zip(rs, rs[1:]):
            if a["EndDate"] is None or a["EndDate"] > b["StartDate"]:
                errors.append(f"fact rows {a['DrugApprovalKey']} and {b['DrugApprovalKey']} overlap")
    regular = 1  # ApprovalLevelKey of REG; asserted in main()
    for r in rows:
        if r["EndReason"] == "CONVERTED":
            if (r["EndDate"], regular) not in starts[(r["DrugKey"], r["DiseaseKey"])]:
                errors.append(f"fact row {r['DrugApprovalKey']}: CONVERTED on {r['EndDate']} but no regular approval starts that day")


# -------------------------------------------------------------------- output


def write_csv(name, rows):
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / f"{name}.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def special_rows(table, key_col, rows):
    """Caboodle's reserved -1/-2/-3 rows, with every text column set to the label."""
    out = []
    for key, label in SPECIAL_ROWS:
        r = {}
        for col, val in rows[0].items():
            if col in (key_col, "DurableKey"):
                r[col] = key
            elif col.startswith("_") or col in ("IsCurrent",):
                r[col] = val
            elif col in ("StartDate",):
                r[col] = "1900-01-01"
            elif isinstance(val, int):
                r[col] = 0
            elif col.endswith("Date") or col.startswith("Fda") or val is None:
                r[col] = None
            else:
                r[col] = label
        if label == "*Deleted":
            r["_IsDeleted"] = 1
        out.append(r)
    return out


def sql_literal(v):
    if v is None:
        return "NULL"
    if isinstance(v, int):
        return str(v)
    return "N'" + str(v).replace("'", "''") + "'"


def write_tsql(tables):
    lines = [
        "-- GENERATED by scripts/build.py -- do not edit by hand.",
        f"-- Snapshot {SNAPSHOT}. Run 01_schema.sql first.",
        "SET NOCOUNT ON;",
        "BEGIN TRANSACTION;",
        "DELETE FROM dbo.DrugApprovalFact;",
        "DELETE FROM dbo.DrugDim;",
        "DELETE FROM dbo.DiseaseDim;",
        "DELETE FROM dbo.ApprovalLevelDim;",
        "",
    ]
    for name, rows in tables:
        cols = list(rows[0])
        collist = ", ".join(f"[{c}]" for c in cols)
        for i in range(0, len(rows), 500):
            lines.append(f"INSERT INTO dbo.{name} ({collist}) VALUES")
            chunk = rows[i : i + 500]
            lines.extend(
                "  (" + ", ".join(sql_literal(r[c]) for c in cols) + (")," if j < len(chunk) - 1 else ");")
                for j, r in enumerate(chunk)
            )
            lines.append("")
    lines += ["COMMIT TRANSACTION;", ""]
    LOAD_SQL.write_text("\n".join(lines))


def write_sqlite(path, tables):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    con = sqlite3.connect(path)
    for name, rows in tables:
        cols = list(rows[0])
        con.execute(f"CREATE TABLE {name} ({', '.join(cols)})")
        con.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * len(cols))})", [[r[c] for c in cols] for r in rows])
    con.commit()
    con.close()


def build():
    cache = json.loads(CACHE.read_text())
    errors = []
    levels = build_level_dim(read("approval_level.csv"))
    if levels[0]["ApprovalLevelId"] != "REG":
        raise SeedError("approval_level.csv must list REG first (it is ApprovalLevelKey 1)")
    drugs = build_drug_dim(read("drug.csv"), cache, errors)
    diseases = build_disease_dim(read("disease.csv"), errors)
    for label, rows, col in (("drug", drugs, "DrugId"), ("disease", diseases, "DiseaseId"), ("approval level", levels, "ApprovalLevelId")):
        ids = [r[col] for r in rows]
        dupes = {i for i in ids if ids.count(i) > 1}
        check(not dupes, f"duplicate {label} ids: {sorted(dupes)}", errors)
    fact = build_fact(
        read("drug_approval.csv"),
        {r["DrugId"]: r for r in drugs},
        {r["DiseaseId"]: r for r in diseases},
        {r["ApprovalLevelId"]: r for r in levels},
        cache,
        errors,
    )
    if errors:
        raise SeedError("\n".join(errors))
    return [
        ("ApprovalLevelDim", special_rows("ApprovalLevelDim", "ApprovalLevelKey", levels) + levels),
        ("DrugDim", special_rows("DrugDim", "DrugKey", drugs) + drugs),
        ("DiseaseDim", special_rows("DiseaseDim", "DiseaseKey", diseases) + diseases),
        ("DrugApprovalFact", fact),
    ]


def main(argv):
    try:
        tables = build()
    except SeedError as e:
        sys.exit(f"Seed validation failed:\n{e}")
    for name, rows in tables:
        write_csv(name, rows)
    write_tsql(tables)
    if "--sqlite" in argv:
        write_sqlite(Path(argv[argv.index("--sqlite") + 1]), tables)
    fact = tables[-1][1]
    verified = sum(r["VerificationStatus"] != "Unverified" for r in fact)
    print(
        f"DrugDim {len(tables[1][1]) - 3} | DiseaseDim {len(tables[2][1]) - 3} | "
        f"DrugApprovalFact {len(fact)} ({verified} start dates verified against openFDA)"
    )


if __name__ == "__main__":
    main(sys.argv[1:])
