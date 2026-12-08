import csv
import re
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "caboodle"
SQL = ROOT / "sql" / "create_global_temp_tables.sql"


def load(con, name):
    with (OUT / f"{name}.tsv").open(newline="") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    cols = list(rows[0])
    con.execute(f"CREATE TABLE {name} ({', '.join(cols)})")
    con.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * len(cols))})", [[r[c] or None for c in cols] for r in rows])


class BuiltDataTest(unittest.TestCase):
    """Queries the generated TSVs (loaded into an in-memory SQLite database)."""

    @classmethod
    def setUpClass(cls):
        subprocess.run([sys.executable, ROOT / "scripts" / "build.py"], check=True, capture_output=True)
        cls.con = sqlite3.connect(":memory:")
        for name in ("DrugDim", "DiseaseDim", "DrugApprovalFact"):
            load(cls.con, name)

    @classmethod
    def tearDownClass(cls):
        cls.con.close()

    def one(self, sql, *args):
        return self.con.execute(sql, args).fetchone()

    def all(self, sql, *args):
        return self.con.execute(sql, args).fetchall()

    def approvals(self, brand, where="1=1"):
        return self.all(
            f"""SELECT f.ApprovalLevel, f.PatientAgeGroup, f.StartDate, f.EndDate, f.EndReason
                FROM DrugApprovalFact f
                JOIN DrugDim d ON d.DurableKey = f.DrugDurableKey
                JOIN DiseaseDim s ON s.DiseaseKey = f.DiseaseKey
                WHERE d.BrandName = ? AND {where} ORDER BY f.StartDate""",
            brand,
        )

    def test_reserved_rows_exist_on_every_dimension(self):
        for table, key in (("DrugDim", "DrugKey"), ("DiseaseDim", "DiseaseKey")):
            rows = self.all(f"SELECT CAST({key} AS INT), Name FROM {table} WHERE CAST({key} AS INT) < 0 ORDER BY 1 DESC")
            self.assertEqual(rows, [(-1, "*Unspecified"), (-2, "*Not Applicable"), (-3, "*Deleted")], table)

    def test_every_fact_joins_to_real_dimension_rows(self):
        orphans = self.one(
            """SELECT COUNT(*) FROM DrugApprovalFact f
               LEFT JOIN DrugDim d ON d.DurableKey = f.DrugDurableKey AND CAST(d.DrugKey AS INT) > 0
               LEFT JOIN DiseaseDim s ON s.DiseaseKey = f.DiseaseKey AND CAST(s.DiseaseKey AS INT) > 0
               WHERE d.DrugKey IS NULL OR s.DiseaseKey IS NULL"""
        )[0]
        self.assertEqual(orphans, 0)

    def test_is_current_means_open_ended(self):
        self.assertEqual(self.one("SELECT COUNT(*) FROM DrugApprovalFact WHERE CAST(IsCurrent AS INT) != (EndDate IS NULL)")[0], 0)

    def test_every_drug_has_brand_and_generic_and_an_approval(self):
        self.assertEqual(self.one("SELECT COUNT(*) FROM DrugDim WHERE GenericName IS NULL OR BrandName IS NULL")[0], 0)
        self.assertEqual(self.one("SELECT BrandName FROM DrugDim WHERE DrugId = 'methotrexate'")[0], "*Not Applicable")
        no_facts = self.all(
            """SELECT DrugId FROM DrugDim d WHERE CAST(DrugKey AS INT) > 0
               AND NOT EXISTS (SELECT 1 FROM DrugApprovalFact f WHERE f.DrugDurableKey = d.DurableKey)"""
        )
        self.assertEqual(no_facts, [])

    def test_combination_and_salt_products_match_on_first_generic(self):
        rows = dict(self.all("SELECT DrugId, MedicationMatchName FROM DrugDim WHERE CAST(DrugKey AS INT) > 0"))
        self.assertEqual(rows["rylaze"], "asparaginase")
        self.assertEqual(rows["lonsurf"], "trifluridine")
        self.assertEqual(rows["vyxeos"], "daunorubicin")
        self.assertEqual(rows["zytiga"], "abiraterone")
        self.assertEqual(rows["kimmtrak"], "tebentafusp")
        self.assertEqual(rows["keytruda"], "pembrolizumab")

    def test_every_disease_has_icd10_and_icdo3(self):
        missing = self.one(
            """SELECT COUNT(*) FROM DiseaseDim WHERE CAST(DiseaseKey AS INT) > 0 AND
               (Icd10Code IS NULL OR IcdO3TopographyCode IS NULL OR IcdO3MorphologyCode IS NULL)"""
        )[0]
        self.assertEqual(missing, 0)

    def test_avastin_breast_accelerated_approval_was_revoked(self):
        self.assertEqual(
            self.approvals("Avastin", "s.DiseaseId = 'BREAST'"),
            [("Accelerated approval", "Adult", "2008-02-22", "2011-11-18", "WITHDRAWN")],
        )

    def test_osimertinib_conversion_hands_off_same_day(self):
        self.assertEqual(
            self.approvals("Tagrisso", "f.Population LIKE '%T790M%'"),
            [
                ("Accelerated approval", "Adult", "2015-11-13", "2017-03-30", "CONVERTED"),
                ("Regular approval", "Adult", "2017-03-30", None, None),
            ],
        )

    def test_pediatric_extension_is_its_own_row(self):
        self.assertEqual(
            self.approvals("Gleevec", "s.DiseaseId = 'CML' AND f.PatientAgeGroup = 'Pediatric'"),
            [("Regular approval", "Pediatric", "2003-05-20", None, None)],
        )

    def test_cber_dates_are_verified_against_fda_letters_or_press_releases(self):
        self.assertEqual(
            self.one("SELECT RegulatoryCenter, MoleculeType, FdaApplicationNumber FROM DrugDim WHERE BrandName = 'Kymriah'"),
            ("CBER", "Autologous CAR-T cell therapy", "BL 125646"),
        )
        statuses = {r[0] for r in self.all(
            """SELECT f.VerificationStatus FROM DrugApprovalFact f
               JOIN DrugDim d ON d.DurableKey = f.DrugDurableKey WHERE d.RegulatoryCenter = 'CBER'"""
        )}
        self.assertEqual(statuses, {"Date verified (FDA CBER letter)", "Date verified (FDA press release)"})

    def test_cber_conversion_from_approval_letter(self):
        self.assertEqual(
            self.approvals("Breyanzi", "s.DiseaseId = 'FL'"),
            [
                ("Accelerated approval", "Adult", "2024-05-15", "2026-02-20", "CONVERTED"),
                ("Regular approval", "Adult", "2026-02-20", None, None),
            ],
        )

    def test_orig_token_resolves_to_fda_original_approval(self):
        self.assertEqual(
            self.one(
                """SELECT MIN(f.StartDate), d.FdaFirstApprovalDate FROM DrugApprovalFact f
                   JOIN DrugDim d ON d.DurableKey = f.DrugDurableKey WHERE d.BrandName = 'Taxotere'"""
            ),
            ("1996-05-14", "1996-05-14"),
        )


class GeneratedSqlTest(unittest.TestCase):
    """Structural checks on the generated T-SQL (no SQL Server needed)."""

    @classmethod
    def setUpClass(cls):
        cls.sql = SQL.read_text()

    def test_creates_the_three_global_temp_tables(self):
        for t in ("##DrugDim", "##DiseaseDim", "##DrugApprovalFact"):
            self.assertIn(f"DROP TABLE IF EXISTS {t};", self.sql)
        self.assertIn("INTO ##DrugDim", self.sql)
        self.assertIn("CREATE TABLE ##DiseaseDim (", self.sql)
        self.assertIn("CREATE TABLE ##DrugApprovalFact (", self.sql)

    def test_medication_join_matches_name_or_generic_name(self):
        # MedicationDim is staged once as a lowercase binary-collation search
        # string over Name and GenericName, matched against each drug's
        # lowercased MedicationMatchName.
        self.assertIn("SearchText  = CAST(LOWER(CONCAT(m.Name, N' | ', m.GenericName)) AS nvarchar(2000)) COLLATE Latin1_General_BIN2", self.sql)
        self.assertIn("FROM dbo.MedicationDim m\nWHERE m.MedicationKey > 0;", self.sql)
        self.assertIn("Pattern = CAST(N'%' + LOWER(r.MedicationMatchName) + N'%' AS nvarchar(200)) COLLATE Latin1_General_BIN2", self.sql)
        self.assertIn("LEFT JOIN #Medication m ON m.SearchText LIKE p.Pattern;", self.sql)
        self.assertEqual(self.sql.count("dbo.MedicationDim"), 1, "MedicationDim should be read exactly once")

    def test_every_tsv_row_is_inserted_one_row_per_statement(self):
        for table, tsv in (("#ReferenceDrug", "DrugDim"), ("##DiseaseDim", "DiseaseDim"), ("##DrugApprovalFact", "DrugApprovalFact")):
            with (OUT / f"{tsv}.tsv").open() as f:
                expected = sum(1 for _ in f) - 1
            inserts = re.findall(rf"^INSERT INTO {re.escape(table)} VALUES \((.*)\);$", self.sql, re.M)
            self.assertEqual(len(inserts), expected, table)

    def test_insert_value_counts_match_table_columns(self):
        literal = re.compile(r"N'(?:[^']|'')*'|NULL|-?\d+")
        for table in ("#ReferenceDrug", "##DiseaseDim", "##DrugApprovalFact"):
            create = re.search(rf"CREATE TABLE {re.escape(table)} \((.*?)\n\);", self.sql, re.S).group(1)
            columns = len(re.findall(r"^    \[", create, re.M))
            for values in re.findall(rf"^INSERT INTO {re.escape(table)} VALUES \((.*)\);$", self.sql, re.M):
                self.assertEqual(len(literal.findall(values)), columns, f"{table}: {values[:80]}")

    def test_reports_progress_after_each_step(self):
        self.assertEqual(self.sql.count("WITH NOWAIT;"), 6)

    def test_investigational_flags_inv_prefix_case_sensitively(self):
        self.assertIn("WHEN LEFT(m.Name, 3) COLLATE Latin1_General_CS_AS = N'INV' THEN 1", self.sql)
        self.assertIn("WHEN LEFT(m.Name, 7) COLLATE Latin1_General_CS_AS = N'ZZZ INV' THEN 1", self.sql)
        self.assertRegex(self.sql, r"Investigational\s+= CAST\(CASE")

    def test_fact_gets_first_real_medication_classes(self):
        create = re.search(r"CREATE TABLE ##DrugApprovalFact \((.*?)\n\);", self.sql, re.S).group(1)
        section = self.sql[self.sql.index("INTO #DrugMedicationClass") - 400 : self.sql.index("DROP TABLE #DrugMedicationClass;")]
        for fact_col, med_col in (
            ("MedicationPharmaceuticalClass", "PharmaceuticalClass"),
            ("MedicationPharmaceuticalSubclass", "PharmaceuticalSubclass"),
            ("MedicationTherapeuticClass", "TherapeuticClass"),
        ):
            self.assertIn(f"[{fact_col}] nvarchar", create)
            self.assertIn(f"SELECT TOP (1) m.{med_col} AS Value", section)
            self.assertIn(f"m.{med_col} NOT LIKE N'*%'", section)
            self.assertIn(f"{fact_col} = c.{fact_col}", section)
        # The update must come after the fact rows are inserted.
        self.assertGreater(self.sql.index("UPDATE f SET"), self.sql.rindex("INSERT INTO ##DrugApprovalFact"))

    def test_text_columns_use_database_collation(self):
        create_blocks = re.findall(r"CREATE TABLE \S+ \((.*?)\n\);", self.sql, re.S)
        for block in create_blocks:
            for line in block.splitlines():
                if "nvarchar" in line:
                    self.assertIn("COLLATE DATABASE_DEFAULT", line)


if __name__ == "__main__":
    unittest.main()
