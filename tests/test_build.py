import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class BuiltSchemaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        db = Path(cls.tmp.name) / "chemo.sqlite"
        subprocess.run([sys.executable, ROOT / "scripts" / "build.py", "--sqlite", db], check=True, capture_output=True)
        cls.con = sqlite3.connect(db)

    @classmethod
    def tearDownClass(cls):
        cls.con.close()
        cls.tmp.cleanup()

    def one(self, sql, *args):
        return self.con.execute(sql, args).fetchone()

    def all(self, sql, *args):
        return self.con.execute(sql, args).fetchall()

    def test_reserved_rows_exist_on_every_dimension(self):
        for table, key in (("DrugDim", "DrugKey"), ("DiseaseDim", "DiseaseKey"), ("ApprovalLevelDim", "ApprovalLevelKey")):
            rows = self.all(f"SELECT {key}, Name FROM {table} WHERE {key} < 0 ORDER BY {key} DESC")
            self.assertEqual(rows, [(-1, "*Unspecified"), (-2, "*Not Applicable"), (-3, "*Deleted")], table)

    def test_every_fact_joins_to_real_dimension_rows(self):
        orphans = self.one(
            """SELECT COUNT(*) FROM DrugApprovalFact f
               LEFT JOIN DrugDim d ON d.DrugKey = f.DrugKey AND d.DrugKey > 0
               LEFT JOIN DiseaseDim s ON s.DiseaseKey = f.DiseaseKey AND s.DiseaseKey > 0
               LEFT JOIN ApprovalLevelDim l ON l.ApprovalLevelKey = f.ApprovalLevelKey AND l.ApprovalLevelKey > 0
               WHERE d.DrugKey IS NULL OR s.DiseaseKey IS NULL OR l.ApprovalLevelKey IS NULL"""
        )[0]
        self.assertEqual(orphans, 0)

    def test_date_keys_match_dates(self):
        bad = self.one(
            """SELECT COUNT(*) FROM DrugApprovalFact
               WHERE StartDateKey != CAST(REPLACE(StartDate, '-', '') AS INTEGER)
                  OR (EndDate IS NULL AND EndDateKey != -2)
                  OR (EndDate IS NOT NULL AND EndDateKey != CAST(REPLACE(EndDate, '-', '') AS INTEGER))"""
        )[0]
        self.assertEqual(bad, 0)

    def test_is_current_means_open_ended(self):
        self.assertEqual(self.one("SELECT COUNT(*) FROM DrugApprovalFact WHERE IsCurrent != (EndDate IS NULL)")[0], 0)

    def test_every_drug_has_brand_and_generic_columns(self):
        self.assertEqual(self.one("SELECT COUNT(*) FROM DrugDim WHERE GenericName IS NULL OR BrandName IS NULL")[0], 0)
        self.assertEqual(self.one("SELECT BrandName FROM DrugDim WHERE DrugId = 'methotrexate'")[0], "*Not Applicable")

    def test_every_disease_has_icd10_and_icdo3(self):
        missing = self.one(
            """SELECT COUNT(*) FROM DiseaseDim WHERE DiseaseKey > 0 AND
               (Icd10Code IS NULL OR IcdO3TopographyCode IS NULL OR IcdO3MorphologyCode IS NULL)"""
        )[0]
        self.assertEqual(missing, 0)

    def test_avastin_breast_accelerated_approval_was_revoked(self):
        row = self.one(
            """SELECT l.ApprovalLevelId, f.StartDate, f.EndDate, f.EndReason
               FROM DrugApprovalFact f
               JOIN DrugDim d ON d.DrugKey = f.DrugKey
               JOIN DiseaseDim s ON s.DiseaseKey = f.DiseaseKey
               JOIN ApprovalLevelDim l ON l.ApprovalLevelKey = f.ApprovalLevelKey
               WHERE d.BrandName = 'Avastin' AND s.DiseaseId = 'BREAST'"""
        )
        self.assertEqual(row, ("ACC", "2008-02-22", "2011-11-18", "WITHDRAWN"))

    def test_mylotarg_has_a_gap_between_withdrawal_and_reapproval(self):
        as_of_2014 = self.one(
            """SELECT COUNT(*) FROM DrugApprovalFact f JOIN DrugDim d ON d.DrugKey = f.DrugKey
               WHERE d.BrandName = 'Mylotarg' AND f.StartDate <= '2014-01-01'
                 AND (f.EndDate IS NULL OR f.EndDate > '2014-01-01')"""
        )[0]
        self.assertEqual(as_of_2014, 0)

    def test_osimertinib_conversion_hands_off_same_day(self):
        rows = self.all(
            """SELECT l.ApprovalLevelId, f.StartDate, f.EndDate FROM DrugApprovalFact f
               JOIN DrugDim d ON d.DrugKey = f.DrugKey
               JOIN ApprovalLevelDim l ON l.ApprovalLevelKey = f.ApprovalLevelKey
               WHERE d.GenericName = 'osimertinib' AND f.Population LIKE '%T790M%' ORDER BY f.StartDate"""
        )
        self.assertEqual(rows, [("ACC", "2015-11-13", "2017-03-30"), ("REG", "2017-03-30", None)])

    def test_orig_token_resolves_to_fda_original_approval(self):
        self.assertEqual(
            self.one(
                """SELECT MIN(f.StartDate), d.FdaFirstApprovalDate FROM DrugApprovalFact f
                   JOIN DrugDim d ON d.DrugKey = f.DrugKey WHERE d.BrandName = 'Taxotere'"""
            ),
            ("1996-05-14", "1996-05-14"),
        )


if __name__ == "__main__":
    unittest.main()
