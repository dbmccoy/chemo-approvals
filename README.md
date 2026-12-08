# chemo-approvals

FDA-approved antineoplastic drugs and the history of what each one is approved
for, built as an Epic Caboodle–style star schema.

```
                 ApprovalLevelDim
                        │
DrugDim ──── DrugApprovalFact ──── DiseaseDim
                        │
                     DateDim
```

| Table | Grain | Rows |
|---|---|---|
| `DrugDim` | One FDA-approved product (brand + generic) | 257 |
| `DiseaseDim` | One disease, coded in ICD-10-CM and ICD-O-3 | 74 |
| `ApprovalLevelDim` | One regulatory level (FDA regular, FDA accelerated) | 2 |
| `DrugApprovalFact` | One drug × disease × level × indication × period in effect | 780 |
| `DateDim` | One day, 1940–2050 (generated in SQL) | — |

## What's in it

**Drugs:** cytotoxic chemotherapy plus targeted agents, immunotherapy, ADCs,
bispecifics and hormonal antineoplastics. `IsCytotoxic` separates classic
chemotherapy from the rest. Each row is a product, so `doxorubicin`/Adriamycin
and `doxorubicin liposomal`/Doxil are separate rows. They have different
approvals.

**Diseases:** each has an ICD-10-CM code and an ICD-O-3 topography + morphology
pair (`C50.9` / `8500/3`). Biomarkers and subtypes such as HER2+, EGFR exon 19
or MSI-H are not separate diseases. They go in the fact's `Population` column.

**Approval facts:** every labeled indication has a `StartDate`/`EndDate`
period. When an indication changes status, a new row starts:

| Event | How it's recorded |
|---|---|
| Accelerated → regular conversion | ACC row ends with `EndReason = CONVERTED`; a REG row starts the same day |
| Withdrawn (sponsor or FDA) | Row ends with `WITHDRAWN` |
| Label narrowed (e.g. erlotinib restricted to EGFR-mutant) | Row ends with `RESTRICTED`; the narrower indication is a new row |
| Product discontinued | Row ends with `DISCONTINUED` |

Periods are half-open: `StartDate <= d < EndDate`, and `EndDate IS NULL` means
the approval is still in effect. So "what was approved for NSCLC on
2015-06-30" is one predicate:

```sql
SELECT * FROM dbo.DrugApprovalsAsOf('2015-06-30') WHERE Icd10Code = 'C34.90';
```

## Caboodle conventions followed

- `<Table>Key` surrogate keys, plus `DurableKey` on dimensions. Facts carry both
  (`DrugKey`, `DrugDurableKey`).
- Type 2 columns on dimensions: `StartDate`, `EndDate`, `IsCurrent`.
- Reserved rows `-1 *Unspecified`, `-2 *Not Applicable`, `-3 *Deleted` on every
  dimension.
- `DateDim` with `yyyymmdd` integer `DateKey`. An open-ended `EndDateKey` is `-2`.
- `Count = 1` on the fact, plus the `_CreationInstant`, `_LastUpdatedInstant`,
  `_IsInferred` and `_IsDeleted` audit columns.

## How accurate is it

The approval facts were curated by hand, then checked against FDA's own
records:

- `scripts/fetch_openfda.py` downloads each product's NDA/BLA submission
  history from the [openFDA Drugs@FDA API](https://open.fda.gov/apis/drug/drugsfda/)
  into `data/reference/openfda_applications.json`.
- Every approval date and conversion date is matched against an approved
  original (ORIG) or efficacy-supplement (EFFICACY) submission on that
  product's application. **743 of 780** start dates match exactly. The matched
  submission is stored in `SourceSubmission`, and `VerificationStatus` is set to
  `Date verified (openFDA)`.
- In the seed file, `ORIG` as a start date means "this product's original FDA
  approval date". The build fills in the actual date from FDA data.

Limits you should know about:

- **A verified date is not a verified indication.** It confirms that FDA
  approved something on that application that day. It does not confirm that the
  `Population` or `Regimen` text matches the label exactly.
- **Withdrawal and discontinuation dates are not FDA approval actions**, so
  they can't be checked this way. Approximate ones are marked
  `DatePrecision = Month` and explained in `Notes`.
- **37 rows are `Unverified`.** These are mostly pre-1980 generics whose
  innovator application isn't in Drugs@FDA (methotrexate, cytarabine,
  doxorubicin, fluorouracil, mitomycin), plus a few approvals recorded on a
  different application.
- **Coverage is broad but not exhaustive.** It includes the major labeled
  indications. It does not include every pediatric extension, dosing change or
  wording change. Products with dozens of indications (Keytruda, Opdivo) have
  their main ones. CAR-T and other cell or gene therapies (CBER-regulated),
  radiopharmaceuticals, biosimilars and supportive-care drugs are not included.
- **One code per disease.** `Icd10Code` is a representative, usually
  unspecified-site, ICD-10-CM code. To match real patient diagnoses, map by
  category (for example `C50.%` → breast) or by ICD-O-3 morphology (for example
  NSCLC vs. SCLC within `C34`).
- **FDA only.** `ApprovalLevelDim` has an `Agency` column, so EMA or other
  agencies can be added without changing the schema.

This is a reference dataset for analytics, **not clinical decision support**.
Use current FDA labeling for treatment decisions.

## Layout

```
data/seed/                     hand-curated source of truth (edit these)
  drug.csv                     products: generic, brand, class, route
  disease.csv                  diseases: ICD-10-CM + ICD-O-3
  approval_level.csv           FDA regular / accelerated
  drug_approval.csv            indication periods
  SNAPSHOT                     snapshot date stamped into audit columns
data/reference/                cached openFDA application histories
data/caboodle/                 GENERATED star-schema CSVs
sql/tsql/01_schema.sql         SQL Server DDL + DateDim
sql/tsql/02_load.sql           GENERATED inserts
sql/tsql/03_views.sql          DrugApprovalDetail view, DrugApprovalsAsOf()
scripts/                       fetch, reconcile, build
tests/                         schema and data-integrity tests
```

## Usage

Load into SQL Server:

```
sqlcmd -d <db> -i sql/tsql/01_schema.sql -i sql/tsql/02_load.sql -i sql/tsql/03_views.sql
```

Or use the CSVs in `data/caboodle/` directly.

To change the data, edit `data/seed/*.csv`, then:

```
python3 scripts/fetch_openfda.py <drug_id>   # only for a newly added drug
python3 scripts/reconcile_openfda.py         # lists dates that don't match an FDA action
python3 scripts/build.py                     # validates, regenerates data/caboodle and 02_load.sql
python3 -m unittest discover -s tests
```

`build.py` stops with an error on: unknown ids, malformed ICD codes, overlapping
periods for the same indication, a `CONVERTED` row with no regular approval
starting that day, or an end date without an end reason. Surrogate keys follow
row order in the seed files, so add new rows at the end.

No dependencies beyond Python 3.9+.
