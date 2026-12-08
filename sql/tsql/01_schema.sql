/*
  Chemotherapy approval star schema, modeled on Epic Caboodle conventions.

  Conventions
    * <Table>Key        surrogate key; facts join on it.
    * DurableKey        stable identifier across Type 2 versions of a dimension row.
    * StartDate/EndDate/IsCurrent on dimensions track Type 2 history
                        (EndDate NULL = current version).
    * Keys -1/-2/-3     reserved rows: *Unspecified / *Not Applicable / *Deleted.
    * <x>DateKey        int yyyymmdd joining to DateDim; -2 = no date (open-ended).
    * _Columns          load audit metadata.

  Run order: 01_schema.sql -> 02_load.sql (generated) -> 03_views.sql
*/

SET NOCOUNT ON;

IF OBJECT_ID('dbo.DrugApprovalFact') IS NOT NULL DROP TABLE dbo.DrugApprovalFact;
IF OBJECT_ID('dbo.DrugDim')          IS NOT NULL DROP TABLE dbo.DrugDim;
IF OBJECT_ID('dbo.DiseaseDim')       IS NOT NULL DROP TABLE dbo.DiseaseDim;
IF OBJECT_ID('dbo.ApprovalLevelDim') IS NOT NULL DROP TABLE dbo.ApprovalLevelDim;
IF OBJECT_ID('dbo.DateDim')          IS NOT NULL DROP TABLE dbo.DateDim;
GO

CREATE TABLE dbo.DateDim (
    DateKey             int           NOT NULL CONSTRAINT PK_DateDim PRIMARY KEY,
    DateValue           date          NULL,
    DisplayString       nvarchar(50)  NOT NULL,
    [Year]              smallint      NULL,
    QuarterNumber       tinyint       NULL,
    MonthNumber         tinyint       NULL,
    MonthName           nvarchar(20)  NULL,
    DayOfMonth          tinyint       NULL,
    DayOfWeek           nvarchar(20)  NULL,
    YearMonthString     char(7)       NULL
);

CREATE TABLE dbo.ApprovalLevelDim (
    ApprovalLevelKey          int            NOT NULL CONSTRAINT PK_ApprovalLevelDim PRIMARY KEY,
    ApprovalLevelId           nvarchar(20)   NOT NULL,
    Agency                    nvarchar(20)   NOT NULL,
    AgencyName                nvarchar(100)  NOT NULL,
    Name                      nvarchar(100)  NOT NULL,
    Description               nvarchar(500)  NOT NULL,
    IsFullApproval            bit            NOT NULL,
    RequiresConfirmatoryTrial bit            NOT NULL,
    _CreationInstant          datetime2(0)   NOT NULL,
    _LastUpdatedInstant       datetime2(0)   NOT NULL,
    _IsInferred               bit            NOT NULL,
    _IsDeleted                bit            NOT NULL
);

CREATE TABLE dbo.DrugDim (
    DrugKey                 int            NOT NULL CONSTRAINT PK_DrugDim PRIMARY KEY,
    DurableKey              int            NOT NULL,
    DrugId                  nvarchar(50)   NOT NULL,
    Name                    nvarchar(300)  NOT NULL,
    GenericName             nvarchar(200)  NOT NULL,
    BrandName               nvarchar(100)  NOT NULL,
    PharmaceuticalClass     nvarchar(100)  NOT NULL,
    PharmaceuticalSubclass  nvarchar(100)  NOT NULL,
    Route                   nvarchar(50)   NOT NULL,
    IsCytotoxic             bit            NOT NULL,
    MoleculeType            nvarchar(50)   NOT NULL,
    FdaApplicationNumber    nvarchar(20)   NULL,
    FdaSponsorName          nvarchar(200)  NULL,
    FdaFirstApprovalDate    date           NULL,
    StartDate               date           NOT NULL,
    EndDate                 date           NULL,
    IsCurrent               bit            NOT NULL,
    _CreationInstant        datetime2(0)   NOT NULL,
    _LastUpdatedInstant     datetime2(0)   NOT NULL,
    _IsInferred             bit            NOT NULL,
    _IsDeleted              bit            NOT NULL
);
CREATE INDEX IX_DrugDim_DurableKey  ON dbo.DrugDim (DurableKey, IsCurrent);
CREATE INDEX IX_DrugDim_GenericName ON dbo.DrugDim (GenericName);
CREATE INDEX IX_DrugDim_BrandName   ON dbo.DrugDim (BrandName);

CREATE TABLE dbo.DiseaseDim (
    DiseaseKey                  int            NOT NULL CONSTRAINT PK_DiseaseDim PRIMARY KEY,
    DurableKey                  int            NOT NULL,
    DiseaseId                   nvarchar(50)   NOT NULL,
    Name                        nvarchar(200)  NOT NULL,
    DiseaseGroup                nvarchar(50)   NOT NULL,
    Icd10Code                   nvarchar(10)   NOT NULL,
    Icd10Description            nvarchar(300)  NOT NULL,
    IcdO3TopographyCode         nvarchar(10)   NOT NULL,
    IcdO3TopographyDescription  nvarchar(200)  NOT NULL,
    IcdO3MorphologyCode         nvarchar(10)   NOT NULL,
    IcdO3MorphologyDescription  nvarchar(200)  NOT NULL,
    IcdO3HistologyCode          nvarchar(10)   NOT NULL,
    IcdO3BehaviorCode           nvarchar(10)   NOT NULL,
    IcdO3BehaviorDescription    nvarchar(100)  NULL,
    StartDate                   date           NOT NULL,
    EndDate                     date           NULL,
    IsCurrent                   bit            NOT NULL,
    _CreationInstant            datetime2(0)   NOT NULL,
    _LastUpdatedInstant         datetime2(0)   NOT NULL,
    _IsInferred                 bit            NOT NULL,
    _IsDeleted                  bit            NOT NULL
);
CREATE INDEX IX_DiseaseDim_DurableKey ON dbo.DiseaseDim (DurableKey, IsCurrent);
CREATE INDEX IX_DiseaseDim_Icd10      ON dbo.DiseaseDim (Icd10Code);
CREATE INDEX IX_DiseaseDim_IcdO3      ON dbo.DiseaseDim (IcdO3TopographyCode, IcdO3MorphologyCode);

/*
  Grain: one row per drug x disease x approval level x indication
  (line of therapy, setting, population, regimen) x period in effect.
  A period runs StartDate <= d < EndDate; EndDate NULL means still in effect.
  An accelerated approval that converts ends on the day its regular-approval
  row begins.
*/
CREATE TABLE dbo.DrugApprovalFact (
    DrugApprovalKey      int            NOT NULL CONSTRAINT PK_DrugApprovalFact PRIMARY KEY,
    DrugKey              int            NOT NULL CONSTRAINT FK_DrugApprovalFact_Drug          REFERENCES dbo.DrugDim (DrugKey),
    DrugDurableKey       int            NOT NULL,
    DiseaseKey           int            NOT NULL CONSTRAINT FK_DrugApprovalFact_Disease       REFERENCES dbo.DiseaseDim (DiseaseKey),
    DiseaseDurableKey    int            NOT NULL,
    ApprovalLevelKey     int            NOT NULL CONSTRAINT FK_DrugApprovalFact_ApprovalLevel REFERENCES dbo.ApprovalLevelDim (ApprovalLevelKey),
    StartDateKey         int            NOT NULL CONSTRAINT FK_DrugApprovalFact_StartDate     REFERENCES dbo.DateDim (DateKey),
    EndDateKey           int            NOT NULL CONSTRAINT FK_DrugApprovalFact_EndDate       REFERENCES dbo.DateDim (DateKey),
    StartDate            date           NOT NULL,
    EndDate              date           NULL,
    DatePrecision        nvarchar(10)   NOT NULL,
    IsCurrent            bit            NOT NULL,
    EndReason            nvarchar(20)   NULL,
    LineOfTherapy        nvarchar(20)   NULL,
    TherapySetting       nvarchar(100)  NULL,
    Population           nvarchar(300)  NULL,
    Regimen              nvarchar(200)  NULL,
    SourceSubmission     nvarchar(50)   NULL,
    VerificationStatus   nvarchar(30)   NOT NULL,
    Notes                nvarchar(500)  NULL,
    [Count]              int            NOT NULL,
    _CreationInstant     datetime2(0)   NOT NULL,
    _LastUpdatedInstant  datetime2(0)   NOT NULL,
    _IsInferred          bit            NOT NULL,
    _IsDeleted           bit            NOT NULL,
    CONSTRAINT CK_DrugApprovalFact_Period CHECK (EndDate IS NULL OR EndDate > StartDate)
);
CREATE INDEX IX_DrugApprovalFact_Drug    ON dbo.DrugApprovalFact (DrugDurableKey, StartDate, EndDate);
CREATE INDEX IX_DrugApprovalFact_Disease ON dbo.DrugApprovalFact (DiseaseDurableKey, StartDate, EndDate);
GO

-- DateDim: reserved rows plus every day 1940-01-01 .. 2050-12-31.
INSERT INTO dbo.DateDim (DateKey, DisplayString) VALUES
    (-1, N'*Unspecified'), (-2, N'*Not Applicable'), (-3, N'*Deleted');

WITH d AS (
    SELECT CAST('1940-01-01' AS date) AS dt
    UNION ALL
    SELECT DATEADD(day, 1, dt) FROM d WHERE dt < '2050-12-31'
)
INSERT INTO dbo.DateDim
SELECT CONVERT(int, CONVERT(char(8), dt, 112)),
       dt,
       CONVERT(nvarchar(50), dt, 101),
       YEAR(dt),
       DATEPART(quarter, dt),
       MONTH(dt),
       DATENAME(month, dt),
       DAY(dt),
       DATENAME(weekday, dt),
       CONVERT(char(7), dt, 126)
FROM d
OPTION (MAXRECURSION 0);
GO
