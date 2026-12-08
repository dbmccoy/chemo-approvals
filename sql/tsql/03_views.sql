/*
  Convenience views over the approval star schema.
*/

CREATE OR ALTER VIEW dbo.DrugApprovalDetail AS
SELECT
    f.DrugApprovalKey,
    drug.GenericName,
    drug.BrandName,
    drug.PharmaceuticalClass,
    drug.IsCytotoxic,
    disease.Name                    AS DiseaseName,
    disease.Icd10Code,
    disease.IcdO3TopographyCode,
    disease.IcdO3MorphologyCode,
    lvl.Agency,
    lvl.Name                        AS ApprovalLevel,
    f.LineOfTherapy,
    f.TherapySetting,
    f.Population,
    f.Regimen,
    f.StartDate,
    f.EndDate,
    f.EndReason,
    f.IsCurrent,
    f.VerificationStatus,
    f.SourceSubmission
FROM dbo.DrugApprovalFact f
JOIN dbo.DrugDim          drug    ON drug.DrugKey = f.DrugKey
JOIN dbo.DiseaseDim       disease ON disease.DiseaseKey = f.DiseaseKey
JOIN dbo.ApprovalLevelDim lvl     ON lvl.ApprovalLevelKey = f.ApprovalLevelKey
WHERE f._IsDeleted = 0;
GO

/*
  Approvals in effect on a given date, e.g.
    SELECT * FROM dbo.DrugApprovalsAsOf('2015-06-30') WHERE Icd10Code = 'C34.90';
*/
CREATE OR ALTER FUNCTION dbo.DrugApprovalsAsOf (@AsOf date)
RETURNS TABLE AS RETURN
SELECT *
FROM dbo.DrugApprovalDetail
WHERE StartDate <= @AsOf
  AND (EndDate IS NULL OR EndDate > @AsOf);
GO
