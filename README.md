# chemo-approvals

FDA-approved cancer drugs and cell/gene therapies, with the history of what
each is approved for. The data is stored as TSV in an Epic Caboodle–style star
schema. A T-SQL script loads it into a Caboodle database as global temp tables
and links it to the hospital's own `MedicationDim` rows.

```
DrugDim ──── DrugApprovalFact ──── DiseaseDim
   │
hospital MedicationDim (joined at load time)
```

| Table | Grain | Rows |
|---|---|---|
| `DrugDim` | One FDA-approved product (brand + generic) | 275 |
| `DiseaseDim` | One disease, coded in ICD-10-CM and ICD-O-3 | 81 |
| `DrugApprovalFact` | One drug × disease × approval level × age group × indication × period in effect | 830 |

## What's in it

**Drugs:** 261 CDER products and 14 CBER products.
- **CDER products:** cytotoxic chemotherapy, targeted agents, immunotherapy,
  ADCs, bispecifics and hormonal drugs.
- **CBER products:** CAR-T (Kymriah, Yescarta, Tecartus, Breyanzi, Aucatzyl,
  Abecma, Carvykti), TCR-T (Tecelra), TIL (Amtagvi), Provenge, the gene
  therapies Imlygic and Adstiladrin, and the transplant cell therapies Omisirge
  and Tregzi.

Columns include `GenericName`, `BrandName`, `PharmaceuticalClass`, `IsCytotoxic`,
`MoleculeType` and `RegulatoryCenter`. Each row is a product, so Adriamycin and
Doxil are separate rows.

**Diseases:** each has an ICD-10-CM code and an ICD-O-3 topography + morphology
pair (`C50.919` / `C50.9` / `8500/3`). Biomarkers such as HER2+ or EGFR exon 19
go in the fact's `Population` column, not in the disease.

**Approval facts:**
- `ApprovalLevel` is `Regular approval` or `Accelerated approval`, and `Agency`
  is `FDA`.
- `PatientAgeGroup` is `Adult`, `Pediatric`, `Adult and pediatric`, or
  `Not specified`. `Not specified` is used for older labels that state no age
  limit.
- A pediatric extension is its own row starting on the date of the pediatric
  approval. For example, Gleevec pediatric CML starts 2003-05-20 and Blincyto
  pediatric ALL starts 2016-08-30.
- When an indication changes status, its row ends and a new row starts:

| Event | Recorded as |
|---|---|
| Accelerated → regular conversion | ACC row ends `CONVERTED`; a regular row starts the same day |
| Withdrawn (sponsor or FDA) | `WITHDRAWN` |
| Label narrowed (e.g. erlotinib limited to EGFR-mutant) | `RESTRICTED`, plus a new row for the narrower indication |
| Label replaced by a broader one (e.g. Carvykti 5L+ → 2L+) | `SUPERSEDED`, plus a new row |
| Product discontinued | `DISCONTINUED` |

Periods are half-open: `StartDate <= d < EndDate`. `EndDate` empty or NULL means
the approval is still in effect, and `IsCurrent = 1`.

## Caboodle conventions

- `<Table>Key` and `DurableKey` on dimensions. The fact carries `DrugDurableKey`,
  `DiseaseKey` and `DiseaseDurableKey`.
- Type 2 columns: `StartDate`, `EndDate`, `IsCurrent`.
- Reserved rows: `-1 *Unspecified`, `-2 *Not Applicable`, `-3 *Deleted`.
- `Count = 1` on the fact, plus the `_CreationInstant`, `_LastUpdatedInstant`,
  `_IsInferred` and `_IsDeleted` audit columns.

## Loading into Caboodle

Run `sql/create_global_temp_tables.sql` in the Caboodle database. It is
self-contained: the TSV data is embedded as `INSERT ... VALUES`, so no file
access or `BULK INSERT` permission is needed. It creates:

| Table | Contents |
|---|---|
| `##DrugDim` | One row per reference drug × matching `dbo.MedicationDim` row. Adds `MedicationKey`, `MedicationName`, `MedicationGenericName`, `MedicationMatchedOn` (`GenericName`, `Name`, or `*No match`), and `Investigational`. Drugs with no match keep one row with `MedicationKey = -1`. |
| `##DiseaseDim` | The disease dimension |
| `##DrugApprovalFact` | The approval facts, plus `MedicationPharmaceuticalClass`, `MedicationPharmaceuticalSubclass` and `MedicationTherapeuticClass`. Each is the first real value among the drug's matched `MedicationDim` rows. NULL, blank and `*`-placeholder values (`*Unspecified`, `*Not Applicable`, …) are skipped. Non-investigational medications are tried first, then lowest `MedicationKey`. |

A hospital medication matches a reference drug when:

```sql
   MedicationDim.Name        LIKE '%' + DrugDim.MedicationMatchName + '%'
OR MedicationDim.GenericName LIKE '%' + DrugDim.MedicationMatchName + '%'
```

The match is case-insensitive. For speed, the script reads `MedicationDim`
once into a temp table: each row's `Name` and `GenericName` are lowercased into
one search string, stored in a binary collation. Each drug-vs-medication check
is then a single cheap binary `LIKE`.

`MedicationMatchName` is the drug's first generic ingredient, from the
`medication_match` column in `data/seed/drug.tsv`. It comes from the generic
name as follows:
- **First word, first ingredient:** Rylaze → `asparaginase`, Lonsurf →
  `trifluridine`, Vyxeos → `daunorubicin`, Zytiga → `abiraterone`.
- **FDA 4-letter biologic suffix removed:** Kimmtrak `tebentafusp-tebn` →
  `tebentafusp`, so it matches with or without the suffix.
- **Two manual overrides:** Intron A → `interferon alfa`, so it doesn't match
  interferon beta; Tregzi → `tregzi`, because its generic name starts with the
  generic word "allogeneic".

Edit that column to change how any drug matches.

`Investigational` is 1 when `MedicationDim.Name` starts with `INV` (Epic's
usual prefix for study drugs) or `ZZZ INV` (a retired study-drug record). The check is case-sensitive, so a name that just
begins "Inv…" doesn't count. It is 0 for other matched medications and NULL
when there is no hospital match.

Join the fact to `##DrugDim` on `DurableKey`. One approval then fans out to
every hospital medication matched to that drug:

```sql
SELECT d.MedicationKey, d.MedicationName, s.Name, f.ApprovalLevel,
       f.PatientAgeGroup, f.LineOfTherapy, f.Population
FROM ##DrugApprovalFact f
JOIN ##DrugDim d    ON d.DurableKey = f.DrugDurableKey
JOIN ##DiseaseDim s ON s.DiseaseKey = f.DiseaseKey
WHERE f.IsCurrent = 1 AND s.Icd10Code LIKE 'C50%';
```

To count approvals rather than medications, count `DISTINCT f.DrugApprovalKey`.

The script ends with two review queries. The first lists reference drugs with no
hospital match. The second lists hospital medications that matched more than
one reference drug. Matching on the first ingredient will produce some of
these:

- **Products sharing an ingredient match the same medications.** Taxol and
  Abraxane both match `paclitaxel`, Opdivo and Opdualag both match `nivolumab`,
  and Pepaxto also matches every melphalan order.
- **A name can appear inside a longer name.** `trastuzumab` also matches
  ado-/fam-trastuzumab, and `cytarabine` also matches Vyxeos orders.
- **Unrelated uses.** `tretinoin` also matches topical creams, and `mitomycin`
  also matches the ophthalmic product.

The script prints elapsed seconds after each step (Messages tab in SSMS), so
you can see where the time goes. Rows are inserted one per statement: SQL
Server takes minutes to compile multi-row `VALUES` lists of a few hundred
rows, but a single-row insert compiles almost instantly.

Text columns are created `COLLATE DATABASE_DEFAULT` to avoid tempdb collation
conflicts. The script needs SQL Server 2017 or later (`STRING_AGG`,
`DROP TABLE IF EXISTS`).

## How accurate is it

Approval facts were curated by hand, then every date was checked against FDA
records. **793 of 830** start dates match an FDA approval action, and the
matching document is stored in `SourceSubmission`.

| Source | Products | Script | `VerificationStatus` |
|---|---|---|---|
| [openFDA Drugs@FDA](https://open.fda.gov/apis/drug/drugsfda/): NDA/BLA original and efficacy-supplement approvals | CDER drugs | `fetch_openfda.py` → `data/reference/openfda_applications.json` | `Date verified (openFDA)` (764) |
| FDA CBER approval letters: the script reads [FDA's approved cellular and gene therapy list](https://www.fda.gov/vaccines-blood-biologics/cellular-gene-therapy-products/approved-cellular-and-gene-therapy-products), follows each product page, and parses every approval letter PDF for its date, STN and what it approved | Cell and gene therapies | `fetch_cber.py` → `data/reference/cber_approvals.json` | `Date verified (FDA CBER letter)` (27) |
| FDA press releases, for approvals that predate the letters on the product pages (Provenge 2010, Imlygic 2015) | 2 products | hand-curated in `data/reference/cber_other_sources.tsv`, with URLs | `Date verified (FDA press release)` (2) |

Conversion dates are checked the same way. For example, the 2026-02-20 Breyanzi
letter converts its follicular lymphoma approval from accelerated to
traditional. `ORIG` as a seed start date means "this product's original
approval date". The build fills it in from these sources.

Limits:

- **A verified date is not a verified indication.** FDA approved something on
  that application that day. The `Population` and `Regimen` wording is curated,
  although for CBER products the cache also stores each letter's approval
  sentence and the current label indication, so they can be compared.
- **37 CDER rows are `Unverified`.** Mostly pre-1980 generics whose innovator
  application isn't in Drugs@FDA.
- **Withdrawal and discontinuation dates can't be checked** against FDA
  records. Approximate ones are marked `DatePrecision = Month`.
- **Coverage is broad but not exhaustive.** Major labeled indications and
  pediatric extensions are included, but not every dosing or wording change.
  Radiopharmaceuticals, biosimilars, supportive-care drugs and cord-blood HPC
  products are not included.
- **One representative ICD-10-CM code per disease.** To match patient
  diagnoses, use code ranges (`C50%`) or ICD-O-3 morphology (for example NSCLC
  vs. SCLC within `C34`).

This is a reference dataset for analytics, **not clinical decision support**.

## Layout

```
data/seed/                        hand-curated source of truth (edit these)
  drug.tsv                        products
  disease.tsv                     diseases: ICD-10-CM + ICD-O-3
  drug_approval.tsv               indication periods
  SNAPSHOT                        date stamped into audit columns
data/reference/                   cached FDA sources (openFDA, CBER letters, press releases)
data/caboodle/                    GENERATED DrugDim / DiseaseDim / DrugApprovalFact TSVs
sql/create_global_temp_tables.sql GENERATED loader for Caboodle
scripts/                          fetch, reconcile, build
tests/
```

## Editing the data

```
python3 scripts/fetch_openfda.py <drug_id>   # newly added CDER drug
python3 scripts/fetch_cber.py <drug_id>      # newly added CBER product (needs: pip install pypdf)
python3 scripts/reconcile.py                 # dates that don't match an FDA approval action
python3 scripts/build.py                     # validates; regenerates data/caboodle and the SQL
python3 -m unittest discover -s tests
```

`build.py` stops with an error on any of these:

- unknown ids
- malformed ICD codes
- an invalid approval level or age group
- overlapping periods for the same indication
- a `CONVERTED` row with no regular approval starting that day
- an end date without an end reason

Surrogate keys follow row order, so add new rows at the end of the seed files.

The build and tests need only Python 3.9+. `fetch_cber.py` also needs `pypdf`,
to read the approval letter PDFs.
