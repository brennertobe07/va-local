-- 02_locality_district.sql
-- Registered voters per locality x congressional x Senate x House district, from the registrar's own district fields
-- in the voter file (Voter.dbo.RVL: CONG_CODE_VALUE / STSENATE_CODE_VALUE / STHOUSE_CODE_VALUE; current lines).
-- About 320 rows. Read by VA Local's district filter (pipeline\render.py) and the Recruiter app
-- (C:\repos\strategy\recruiter\scripts\recruiter_app.py); each derives its lists from it with a 100-voter minimum.
--
-- meet.usp_LocalityDistrict_Refresh rebuilds the table only when Voter.dbo.RVL is newer than the last build (the
-- monthly RVL load recreates RVL), so callers EXEC it before reading: a no-op in well under a second when current,
-- about 1-1.5 min once after each monthly load. @Force = 1 rebuilds anyway.
-- Run: sqlcmd -S INSTANCE-1 -E -d Elected_VA -I -b -i sql\02_locality_district.sql   (then EXEC the procedure once)

SET NOCOUNT ON;

IF SCHEMA_ID('meet') IS NULL EXEC('CREATE SCHEMA meet');
GO

IF OBJECT_ID('meet.LocalityDistrict') IS NULL
CREATE TABLE meet.LocalityDistrict (
    LocalityCode  VARCHAR(3)  NOT NULL,     -- RVL.LOCALITY_CODE = boards.SourceInventory.LocalityCode
    CD            TINYINT     NOT NULL,
    SD            TINYINT     NOT NULL,
    HD            TINYINT     NOT NULL,
    Voters        INT         NOT NULL,     -- registered voters, active and inactive
    RvlCreated    DATETIME    NOT NULL,     -- Voter.dbo.RVL's create_date when this row was built
    BuiltOn       DATETIME    NOT NULL CONSTRAINT DF_LocalityDistrict_BuiltOn DEFAULT (GETDATE()),
    CONSTRAINT PK_LocalityDistrict PRIMARY KEY (LocalityCode, CD, SD, HD)
);
GO

CREATE OR ALTER PROCEDURE meet.usp_LocalityDistrict_Refresh @Force BIT = 0
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @rvl DATETIME = (SELECT create_date FROM Voter.sys.objects WHERE object_id = OBJECT_ID('Voter.dbo.RVL'));
    IF @rvl IS NULL
    BEGIN
        RAISERROR('Voter.dbo.RVL not found; meet.LocalityDistrict left as it is.', 10, 1);
        RETURN;
    END;
    IF @Force = 0 AND EXISTS (SELECT 1 FROM meet.LocalityDistrict)
                  AND (SELECT MIN(RvlCreated) FROM meet.LocalityDistrict) >= @rvl
        RETURN;                                         -- current: nothing to do

    -- one reader rebuilds; another caller arriving meanwhile waits on the lock, then finds the table current
    BEGIN TRAN;
    DECLARE @lock INT;
    EXEC @lock = sp_getapplock @Resource = 'meet.LocalityDistrict', @LockMode = 'Exclusive', @LockTimeout = 300000;
    IF @lock < 0 BEGIN ROLLBACK; RAISERROR('Could not lock meet.LocalityDistrict for the refresh.', 16, 1); RETURN; END;
    IF @Force = 0 AND EXISTS (SELECT 1 FROM meet.LocalityDistrict)
                  AND (SELECT MIN(RvlCreated) FROM meet.LocalityDistrict) >= @rvl
    BEGIN COMMIT; RETURN; END;

    DELETE meet.LocalityDistrict;
    INSERT meet.LocalityDistrict (LocalityCode, CD, SD, HD, Voters, RvlCreated)
    SELECT LOCALITY_CODE, CAST(CONG_CODE_VALUE AS int), CAST(STSENATE_CODE_VALUE AS int), CAST(STHOUSE_CODE_VALUE AS int),
           COUNT(*), @rvl
    FROM Voter.dbo.RVL
    WHERE LOCALITY_CODE LIKE '[0-9][0-9][0-9]'
      AND CONG_CODE_VALUE LIKE '[0-9]%' AND CONG_CODE_VALUE NOT LIKE '%[^0-9]%'
      AND STSENATE_CODE_VALUE LIKE '[0-9]%' AND STSENATE_CODE_VALUE NOT LIKE '%[^0-9]%'
      AND STHOUSE_CODE_VALUE LIKE '[0-9]%' AND STHOUSE_CODE_VALUE NOT LIKE '%[^0-9]%'
    GROUP BY LOCALITY_CODE, CAST(CONG_CODE_VALUE AS int), CAST(STSENATE_CODE_VALUE AS int), CAST(STHOUSE_CODE_VALUE AS int);
    COMMIT;
END;
GO
