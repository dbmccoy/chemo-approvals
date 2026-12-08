"""Build the Caboodle-style star schema from the seed TSVs.

Reads   data/seed/*.tsv and data/reference/openfda_applications.json
Writes  data/caboodle/{DrugDim,DiseaseDim,DrugApprovalFact}.tsv
        sql/create_global_temp_tables.sql

Validation errors abort the build, so a green build means the seed is
internally consistent.

Usage: python3 scripts/build.py
"""

import csv
import json
import re
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

from fda_events import load_events

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "data" / "seed"
OUT = ROOT / "data" / "caboodle"
CACHE = ROOT / "data" / "reference" / "openfda_applications.json"
CBER_CACHE = ROOT / "data" / "reference" / "cber_approvals.json"
SQL = ROOT / "sql" / "create_global_temp_tables.sql"

# Fixed so regenerated outputs only change when the data does.
SNAPSHOT = (SEED / "SNAPSHOT").read_text().strip()
INSTANT = f"{SNAPSHOT}T00:00:00"

# Caboodle reserved rows.
SPECIAL_ROWS = [(-1, "*Unspecified"), (-2, "*Not Applicable"), (-3, "*Deleted")]

ICD10CM = re.compile(r"^[A-Z][0-9][0-9A-Z](\.[0-9A-Z]{1,4})?$")
ICDO3_TOPO = re.compile(r"^C\d\d\.\d$")
ICDO3_MORPH = re.compile(r"^\d{4}/[0-3]$")
BEHAVIOR = {"0": "Benign", "1": "Uncertain whether benign or malignant", "2": "In situ", "3": "Malignant, primary site"}
LEVELS = {"REG": ("Regular approval", 1), "ACC": ("Accelerated approval", 0)}
AGE_GROUPS = {"Adult", "Pediatric", "Adult and pediatric", "Not specified"}
END_REASONS = {"CONVERTED", "WITHDRAWN", "RESTRICTED", "SUPERSEDED", "DISCONTINUED"}
PRECISION = {"D": "Day", "M": "Month", "Y": "Year"}


class SeedError(Exception):
    pass


def read(name):
    with (SEED / name).open(newline="") as f:
        return list(csv.DictReader(f, delimiter="\t"))


def check(cond, msg, errors):
    if not cond:
        errors.append(msg)


def audit():
    return {"_CreationInstant": INSTANT, "_LastUpdatedInstant": INSTANT, "_IsInferred": 0, "_IsDeleted": 0}


# ---------------------------------------------------------------- dimensions


def build_drug_dim(drugs, cache, cber, errors):
    rows = []
    for key, d in enumerate(drugs, start=1):
        check(d["regulatory_center"] in ("CDER", "CBER"), f"drug {d['drug_id']}: regulatory_center must be CDER or CBER", errors)
        if d["regulatory_center"] == "CBER":
            product = cber.get(d["drug_id"])
            check(product, f"drug {d['drug_id']}: missing from CBER cache; run scripts/fetch_cber.py {d['drug_id']}", errors)
            first = (None, f"BL {product['stn']}" if product else None, None)
        else:
            apps = cache.get(d["drug_id"])
            check(apps is not None, f"drug {d['drug_id']}: missing from openFDA cache; run scripts/fetch_openfda.py {d['drug_id']}", errors)
            first = min(
                ((s["date"], a["application_number"], a["sponsor_name"]) for a in apps or [] for s in a["submissions"] if s["type"] == "ORIG"),
                default=(None, None, None),
            )
        generic = d["generic_name"]
        brand = d["brand_name"] or None
        match = d["medication_match"].strip()
        check(match, f"drug {d['drug_id']}: medication_match is required", errors)
        check(not re.search(r"[%_\[\]]", match), f"drug {d['drug_id']}: medication_match must not contain LIKE wildcards", errors)
        rows.append(
            {
                "DrugKey": key,
                "DurableKey": key,
                "DrugId": d["drug_id"],
                "Name": f"{brand} ({generic})" if brand else generic,
                "GenericName": generic,
                "BrandName": brand or "*Not Applicable",
                "MedicationMatchName": match,
                "PharmaceuticalClass": d["pharmaceutical_class"],
                "PharmaceuticalSubclass": d["pharmaceutical_subclass"],
                "Route": d["route"],
                "IsCytotoxic": int(d["is_cytotoxic"]),
                "MoleculeType": d["molecule_type"],
                "RegulatoryCenter": d["regulatory_center"],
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


def special_rows(key_col, rows):
    """Caboodle's reserved -1/-2/-3 rows, with every text column set to the label."""
    out = []
    for key, label in SPECIAL_ROWS:
        r = {}
        for col, val in rows[0].items():
            if col in (key_col, "DurableKey"):
                r[col] = key
            elif col.startswith("_") or col == "IsCurrent":
                r[col] = val
            elif col == "StartDate":
                r[col] = "1900-01-01"
            elif isinstance(val, int):
                r[col] = 0
            elif col.endswith("Date") or col.startswith("Fda") or val is None:
                r[col] = None
            else:
                r[col] = label
        r["_IsDeleted"] = int(label == "*Deleted")
        out.append(r)
    return out


# ---------------------------------------------------------------------- fact


def find_event(events, d):
    """The FDA approval event on date d, if any."""
    return next((e for e in events if e.date == d), None)


def first_orig(events):
    return next((e.date for e in events if e.kind == "ORIG"), None)


def build_fact(facts, drug_by_id, disease_by_id, all_events, errors):
    rows = []
    for key, f in enumerate(facts, start=1):
        where = f"drug_approval.tsv line {key + 1} ({f['drug_id']}/{f['disease_id']})"
        drug = drug_by_id.get(f["drug_id"])
        disease = disease_by_id.get(f["disease_id"])
        check(drug, f"{where}: unknown drug_id", errors)
        check(disease, f"{where}: unknown disease_id", errors)
        check(f["approval_level"] in LEVELS, f"{where}: approval_level must be REG or ACC", errors)
        check(f["patient_age_group"] in AGE_GROUPS, f"{where}: patient_age_group must be one of {sorted(AGE_GROUPS)}", errors)
        if not (drug and disease and f["approval_level"] in LEVELS):
            continue
        events = all_events.get(f["drug_id"], [])

        start = f["start_date"]
        if start == "ORIG":
            start = first_orig(events)
            check(start, f"{where}: start_date ORIG but no original approval in the FDA caches", errors)
            if not start:
                continue
        end = f["end_date"] or None
        for label, d in (("start_date", start), ("end_date", end)):
            if d:
                try:
                    date.fromisoformat(d)
                except ValueError:
                    errors.append(f"{where}: {label} {d!r} is not YYYY-MM-DD")
        if end:
            check(start < end, f"{where}: start_date {start} is not before end_date {end}", errors)
        check(bool(end) == bool(f["end_reason"]), f"{where}: end_date and end_reason must be given together", errors)
        check(not f["end_reason"] or f["end_reason"] in END_REASONS, f"{where}: unknown end_reason {f['end_reason']}", errors)
        check(f["date_precision"] in PRECISION, f"{where}: date_precision must be D, M or Y", errors)

        level, is_full = LEVELS[f["approval_level"]]
        event = find_event(events, start)
        rows.append(
            {
                "DrugApprovalKey": key,
                "DrugDurableKey": drug["DurableKey"],
                "DiseaseKey": disease["DiseaseKey"],
                "DiseaseDurableKey": disease["DurableKey"],
                "Agency": "FDA",
                "ApprovalLevel": level,
                "IsFullApproval": is_full,
                "StartDate": start,
                "EndDate": end,
                "DatePrecision": PRECISION[f["date_precision"]],
                "IsCurrent": int(end is None),
                "EndReason": f["end_reason"] or None,
                "PatientAgeGroup": f["patient_age_group"],
                "LineOfTherapy": f["line_of_therapy"] or None,
                "TherapySetting": f["therapy_setting"] or None,
                "Population": f["population"] or None,
                "Regimen": f["regimen"] or None,
                "SourceSubmission": event.source if event else None,
                "VerificationStatus": event.status if event else "Unverified",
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
    regular_starts = defaultdict(set)
    for r in rows:
        k = tuple(r[c] for c in ("DrugDurableKey", "DiseaseKey", "ApprovalLevel", "PatientAgeGroup", "LineOfTherapy", "TherapySetting", "Population", "Regimen"))
        grain[k].append(r)
        if r["IsFullApproval"]:
            regular_starts[(r["DrugDurableKey"], r["DiseaseKey"])].add(r["StartDate"])
    for rs in grain.values():
        rs.sort(key=lambda r: r["StartDate"])
        for a, b in zip(rs, rs[1:]):
            if a["EndDate"] is None or a["EndDate"] > b["StartDate"]:
                errors.append(f"fact rows {a['DrugApprovalKey']} and {b['DrugApprovalKey']} overlap")
    for r in rows:
        if r["EndReason"] == "CONVERTED" and r["EndDate"] not in regular_starts[(r["DrugDurableKey"], r["DiseaseKey"])]:
            errors.append(f"fact row {r['DrugApprovalKey']}: CONVERTED on {r['EndDate']} but no regular approval starts that day")


def build():
    cache = json.loads(CACHE.read_text())
    cber = json.loads(CBER_CACHE.read_text())
    errors = []
    drugs = build_drug_dim(read("drug.tsv"), cache, cber, errors)
    diseases = build_disease_dim(read("disease.tsv"), errors)
    for label, rows, col in (("drug", drugs, "DrugId"), ("disease", diseases, "DiseaseId")):
        ids = [r[col] for r in rows]
        dupes = {i for i in ids if ids.count(i) > 1}
        check(not dupes, f"duplicate {label} ids: {sorted(dupes)}", errors)
    fact = build_fact(
        read("drug_approval.tsv"),
        {r["DrugId"]: r for r in drugs},
        {r["DiseaseId"]: r for r in diseases},
        load_events(),
        errors,
    )
    if errors:
        raise SeedError("\n".join(errors))
    # Drugs with no original-approval event fall back to their earliest approval.
    earliest = {}
    for r in fact:
        earliest[r["DrugDurableKey"]] = min(r["StartDate"], earliest.get(r["DrugDurableKey"], r["StartDate"]))
    for d in drugs:
        d["FdaFirstApprovalDate"] = d["FdaFirstApprovalDate"] or earliest.get(d["DurableKey"])
    return (
        special_rows("DrugKey", drugs) + drugs,
        special_rows("DiseaseKey", diseases) + diseases,
        fact,
    )


# -------------------------------------------------------------------- output


def write_tsv(name, rows):
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / f"{name}.tsv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), delimiter="\t", lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


# T-SQL type for each generated column; text columns get COLLATE DATABASE_DEFAULT
# so comparisons against Caboodle tables never hit a tempdb collation conflict.
def sql_type(col, rows):
    if col.startswith("_") and col.endswith("Instant"):
        return "datetime2(0) NOT NULL"
    if col.endswith("Date"):
        return "date NULL"
    values = [r[col] for r in rows]
    nullable = "NULL" if any(v is None for v in values) else "NOT NULL"
    if all(isinstance(v, int) for v in values if v is not None):
        bit = col.startswith(("Is", "_Is"))
        return f"{'bit' if bit else 'int'} {nullable}"
    width = max(len(str(v)) for v in values if v is not None)
    return f"nvarchar({max(20, -(-width * 3 // 2 // 10) * 10)}) COLLATE DATABASE_DEFAULT {nullable}"


def sql_literal(v):
    if v is None:
        return "NULL"
    if isinstance(v, int):
        return str(v)
    return "N'" + str(v).replace("'", "''") + "'"


def create_and_insert(table, rows, primary_key, extra_columns=()):
    """CREATE TABLE plus batched INSERTs. extra_columns are (name, type) pairs
    declared on the table but filled later by the script, not from the TSV."""
    cols = list(rows[0])
    lines = [f"CREATE TABLE {table} ("]
    lines += [f"    [{c}] {sql_type(c, rows)}," for c in cols]
    lines += [f"    [{c}] {t}," for c, t in extra_columns]
    lines += [f"    PRIMARY KEY ([{primary_key}])", ");", ""]
    # One row per INSERT: SQL Server compiles a multi-row VALUES list
    # super-linearly in its row count (minutes for a few hundred rows of
    # literals), while single-row inserts compile almost instantly. Column
    # lists are omitted because the values follow the CREATE TABLE order;
    # extra columns get NULL and are filled in later by the script.
    extra_nulls = ", NULL" * len(extra_columns)
    lines += [f"INSERT INTO {table} VALUES (" + ", ".join(sql_literal(r[c]) for c in cols) + extra_nulls + ");" for r in rows]
    lines += ["", progress(f"Loaded {table} ({len(rows)} rows)"), ""]
    return lines


def progress(message):
    """Print elapsed seconds immediately (RAISERROR ... WITH NOWAIT is not buffered)."""
    return (
        "SET @Elapsed = DATEDIFF(second, @Started, SYSDATETIME());\n"
        f"RAISERROR(N'%4d s  {message}', 0, 1, @Elapsed) WITH NOWAIT;"
    )


SQL_HEADER = """\
/*
  GENERATED by scripts/build.py from data/caboodle/*.tsv -- do not edit by hand.
  Snapshot {snapshot}.

  Run in the Caboodle database. Creates three global temp tables:

    ##DrugDim           one row per reference drug x matching hospital MedicationDim row
                        (drugs with no hospital match keep one row with MedicationKey = -1).
                        Investigational = 1 when MedicationDim.Name starts with "INV" or "ZZZ INV".
    ##DiseaseDim        one row per disease (ICD-10-CM + ICD-O-3)
    ##DrugApprovalFact  one row per approval period, plus the hospital's
                        MedicationDim PharmaceuticalClass / PharmaceuticalSubclass /
                        TherapeuticClass for the drug (first non-placeholder value)

  A hospital medication matches a reference drug when
      MedicationDim.Name        LIKE '%' + DrugDim.MedicationMatchName + '%'
   OR MedicationDim.GenericName LIKE '%' + DrugDim.MedicationMatchName + '%'
  MedicationMatchName is the drug's first generic ingredient (Rylaze ->
  'asparaginase', Lonsurf -> 'trifluridine'); see data/seed/drug.tsv.

  Join the fact to drugs on DurableKey, which fans out to every matched
  hospital medication:

    SELECT d.MedicationKey, d.MedicationName, s.Name AS Disease, f.ApprovalLevel,
           f.PatientAgeGroup, f.LineOfTherapy, f.Population, f.StartDate, f.EndDate
    FROM ##DrugApprovalFact f
    JOIN ##DrugDim d    ON d.DurableKey = f.DrugDurableKey
    JOIN ##DiseaseDim s ON s.DiseaseKey = f.DiseaseKey
    WHERE f.IsCurrent = 1 AND s.Icd10Code LIKE 'C50%';

  Approvals in effect on a date:  f.StartDate <= @d AND (f.EndDate IS NULL OR f.EndDate > @d)
*/

SET NOCOUNT ON;
DECLARE @Started datetime2 = SYSDATETIME(), @Elapsed int;

DROP TABLE IF EXISTS ##DrugApprovalFact;
DROP TABLE IF EXISTS ##DrugDim;
DROP TABLE IF EXISTS ##DiseaseDim;
DROP TABLE IF EXISTS #ReferenceDrug;
DROP TABLE IF EXISTS #MatchPattern;
DROP TABLE IF EXISTS #Medication;
DROP TABLE IF EXISTS #DrugMedicationClass;

-- Reference drugs (from DrugDim.tsv), staged before the MedicationDim join.
"""

DRUG_DIM_SQL = """\
-- Stage MedicationDim once. Name and GenericName are lowercased into a single
-- search string in a binary collation, so matching is one cheap binary LIKE
-- per drug/medication pair instead of two LIKEs under the database's
-- (Unicode, case-insensitive) collation. Lowercasing both sides keeps the
-- match case-insensitive.
SELECT
    m.MedicationKey,
    m.Name,
    m.GenericName,
    m.PharmaceuticalClass,
    m.PharmaceuticalSubclass,
    m.TherapeuticClass,
    SearchText  = CAST(LOWER(CONCAT(m.Name, N' | ', m.GenericName)) AS nvarchar(2000)) COLLATE Latin1_General_BIN2,
    GenericText = CAST(LOWER(m.GenericName) AS nvarchar(2000)) COLLATE Latin1_General_BIN2
INTO #Medication
FROM dbo.MedicationDim m
WHERE m.MedicationKey > 0;

CREATE CLUSTERED INDEX IX_Medication_Key ON #Medication (MedicationKey);

SELECT
    r.DurableKey,
    Pattern = CAST(N'%' + LOWER(r.MedicationMatchName) + N'%' AS nvarchar(200)) COLLATE Latin1_General_BIN2
INTO #MatchPattern
FROM #ReferenceDrug r
WHERE r.DurableKey > 0;

{staged_progress}

-- ##DrugDim: reference drug joined to the hospital's MedicationDim rows where
-- MedicationDim.Name or .GenericName contains the drug's MedicationMatchName.
SELECT
    DrugKey               = CAST(ROW_NUMBER() OVER (ORDER BY r.DurableKey, m.MedicationKey) AS int),
    r.DurableKey,
    MedicationKey         = COALESCE(m.MedicationKey, -1),
    MedicationName        = m.Name,
    MedicationGenericName = m.GenericName,
    MedicationMatchedOn   = CAST(CASE
                                WHEN m.MedicationKey IS NULL THEN N'*No match'
                                WHEN m.GenericText LIKE p.Pattern THEN N'GenericName'
                                ELSE N'Name'
                            END AS nvarchar(20)),
    -- Epic names investigational (study) medications with an "INV" prefix,
    -- or "ZZZ INV" once retired. Case-sensitive, so ordinary names beginning
    -- "Inv..." don't count.
    Investigational       = CAST(CASE
                                WHEN m.MedicationKey IS NULL THEN NULL
                                WHEN LEFT(m.Name, 3) COLLATE Latin1_General_CS_AS = N'INV' THEN 1
                                WHEN LEFT(m.Name, 7) COLLATE Latin1_General_CS_AS = N'ZZZ INV' THEN 1
                                ELSE 0
                            END AS bit),
    {ref_columns}
INTO ##DrugDim
FROM #ReferenceDrug r
JOIN #MatchPattern p ON p.DurableKey = r.DurableKey
LEFT JOIN #Medication m ON m.SearchText LIKE p.Pattern;

-- Caboodle reserved rows keep their negative keys.
INSERT INTO ##DrugDim
SELECT r.DurableKey, r.DurableKey, r.DurableKey, r.Name, r.Name, r.Name, NULL,
       {ref_columns}
FROM #ReferenceDrug r
WHERE r.DurableKey < 0;

ALTER TABLE ##DrugDim ALTER COLUMN DrugKey int NOT NULL;
ALTER TABLE ##DrugDim ADD PRIMARY KEY (DrugKey);
CREATE INDEX IX_DrugDim_DurableKey    ON ##DrugDim (DurableKey);
CREATE INDEX IX_DrugDim_MedicationKey ON ##DrugDim (MedicationKey);

DROP TABLE #MatchPattern;
DROP TABLE #ReferenceDrug;

{progress}

"""

# Hospital MedicationDim classes stamped onto the fact.
MEDICATION_CLASS_COLUMNS = [
    ("MedicationPharmaceuticalClass", "PharmaceuticalClass"),
    ("MedicationPharmaceuticalSubclass", "PharmaceuticalSubclass"),
    ("MedicationTherapeuticClass", "TherapeuticClass"),
]

MEDICATION_CLASS_SQL = """\
-- Stamp each approval with the hospital's own classes for the drug: for each
-- class column, the first value among the drug's matched MedicationDim rows
-- that is not NULL, blank or a Caboodle placeholder (*Unspecified etc.).
-- Non-investigational medications are preferred, then lowest MedicationKey.
-- Resolved once per drug from the staged #Medication copy, then applied.
SELECT
    drug.DurableKey,
{selects}
INTO #DrugMedicationClass
FROM (SELECT DISTINCT DurableKey FROM ##DrugDim WHERE MedicationKey > 0) drug
{applies};

UPDATE f SET
{assignments}
FROM ##DrugApprovalFact f
JOIN #DrugMedicationClass c ON c.DurableKey = f.DrugDurableKey;

DROP TABLE #DrugMedicationClass;
DROP TABLE #Medication;

"""

SQL_FOOTER = """\
CREATE INDEX IX_DrugApprovalFact_Drug    ON ##DrugApprovalFact (DrugDurableKey, StartDate, EndDate);
CREATE INDEX IX_DrugApprovalFact_Disease ON ##DrugApprovalFact (DiseaseKey, StartDate, EndDate);

-- Match review: reference drugs with no hospital medication, and hospital
-- medications that matched more than one reference drug.
SELECT d.DrugId, d.GenericName, d.BrandName
FROM ##DrugDim d
WHERE d.MedicationMatchedOn = N'*No match'
ORDER BY d.GenericName;

SELECT d.MedicationKey, d.MedicationName, d.MedicationGenericName,
       STRING_AGG(d.Name, N'; ') AS MatchedReferenceDrugs
FROM ##DrugDim d
WHERE d.MedicationKey > 0
GROUP BY d.MedicationKey, d.MedicationName, d.MedicationGenericName
HAVING COUNT(*) > 1
ORDER BY d.MedicationName;
"""


def medication_class_sql():
    selects, assignments, applies = [], [], []
    for i, (fact_col, med_col) in enumerate(MEDICATION_CLASS_COLUMNS, start=1):
        selects.append(f"    {fact_col} = c{i}.Value")
        assignments.append(f"    {fact_col} = c.{fact_col}")
        applies.append(
            f"""OUTER APPLY (
    SELECT TOP (1) m.{med_col} AS Value
    FROM ##DrugDim d
    JOIN #Medication m ON m.MedicationKey = d.MedicationKey
    WHERE d.DurableKey = drug.DurableKey
      AND NULLIF(LTRIM(RTRIM(m.{med_col})), N'') IS NOT NULL
      AND m.{med_col} NOT LIKE N'*%'
    ORDER BY d.Investigational, d.MedicationKey
) c{i}"""
        )
    return MEDICATION_CLASS_SQL.format(
        selects=",\n".join(selects), assignments=",\n".join(assignments), applies="\n".join(applies)
    )


def write_sql(drugs, diseases, fact):
    ref = [{k: v for k, v in r.items() if k != "DrugKey"} for r in drugs]
    ref_cols = [c for c in ref[0] if c != "DurableKey"]
    lines = [SQL_HEADER.format(snapshot=SNAPSHOT)]
    lines += create_and_insert("#ReferenceDrug", ref, "DurableKey")
    lines.append(
        DRUG_DIM_SQL.format(
            ref_columns=",\n    ".join(f"r.[{c}]" for c in ref_cols),
            staged_progress=progress("Staged MedicationDim"),
            progress=progress("Built ##DrugDim (MedicationDim match)"),
        )
    )
    lines += create_and_insert("##DiseaseDim", diseases, "DiseaseKey")
    class_type = "nvarchar(400) COLLATE DATABASE_DEFAULT NULL"
    lines += create_and_insert(
        "##DrugApprovalFact", fact, "DrugApprovalKey", [(c, class_type) for c, _ in MEDICATION_CLASS_COLUMNS]
    )
    lines.append(medication_class_sql())
    lines += [progress("Stamped MedicationDim classes onto ##DrugApprovalFact"), ""]
    lines.append(SQL_FOOTER)
    SQL.parent.mkdir(parents=True, exist_ok=True)
    SQL.write_text("\n".join(lines))


def main():
    try:
        drugs, diseases, fact = build()
    except SeedError as e:
        sys.exit(f"Seed validation failed:\n{e}")
    write_tsv("DrugDim", drugs)
    write_tsv("DiseaseDim", diseases)
    write_tsv("DrugApprovalFact", fact)
    write_sql(drugs, diseases, fact)
    verified = sum(r["VerificationStatus"].startswith("Date verified") for r in fact)
    print(
        f"DrugDim {len(drugs) - 3} | DiseaseDim {len(diseases) - 3} | "
        f"DrugApprovalFact {len(fact)} ({verified} start dates verified against FDA sources)"
    )


if __name__ == "__main__":
    main()
