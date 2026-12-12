-- 01_create_meet_tables.sql
-- VA Local: meetings and their documents, collected from each locality's meeting platform
-- (boards.SourceInventory.MeetingsPlatform, from elections\va-boards\sql\05_meetings_platform.sql).
-- One row per meeting, one row per agenda / minutes / packet file. Re-runnable: creates only what is missing.
-- Run: sqlcmd -S INSTANCE-1 -E -d Elected_VA -I -b -i sql\01_create_meet_tables.sql

SET NOCOUNT ON;

IF SCHEMA_ID('meet') IS NULL EXEC('CREATE SCHEMA meet');
GO

IF OBJECT_ID('meet.Meeting') IS NULL
CREATE TABLE meet.Meeting (
    MeetingId     INT IDENTITY(1,1) NOT NULL PRIMARY KEY,
    LocalityCode  VARCHAR(3)     NOT NULL,              -- boards.SourceInventory.LocalityCode (RVL.LOCALITY_CODE)
    Platform      VARCHAR(30)    NOT NULL,              -- AgendaCenter / CivicClerk / ...
    SourceId      VARCHAR(60)    NOT NULL,              -- the platform's own meeting id (unique within locality + platform)
    Body          NVARCHAR(200)  NOT NULL,              -- board / council name as the platform shows it
    BodyGroup     VARCHAR(20)    NOT NULL,              -- Governing / Electoral / Planning / School / Other (name rules in collect.py)
    MeetingDate   DATE           NOT NULL,
    MeetingTime   VARCHAR(10)    NULL,                  -- local time, when the platform gives one
    Title         NVARCHAR(300)  NOT NULL,
    Cancelled     BIT            NOT NULL DEFAULT 0,    -- title says cancelled
    SourceUrl     VARCHAR(500)   NULL,                  -- public page for the meeting (or its agenda)
    FirstSeen     DATETIME2(0)   NOT NULL DEFAULT SYSDATETIME(),
    LastSeen      DATETIME2(0)   NOT NULL DEFAULT SYSDATETIME(),
    CONSTRAINT UQ_Meeting_Source UNIQUE (LocalityCode, Platform, SourceId)
);
GO

IF OBJECT_ID('meet.Document') IS NULL
CREATE TABLE meet.Document (
    DocumentId    INT IDENTITY(1,1) NOT NULL PRIMARY KEY,
    MeetingId     INT            NOT NULL REFERENCES meet.Meeting (MeetingId),
    DocType       VARCHAR(20)    NOT NULL,              -- Agenda / Minutes / Packet / Other
    Name          NVARCHAR(300)  NULL,                  -- file name as published (CivicClerk), else NULL
    Url           VARCHAR(500)   NOT NULL,              -- direct file URL
    FirstSeen     DATETIME2(0)   NOT NULL DEFAULT SYSDATETIME(),
    LastSeen      DATETIME2(0)   NOT NULL DEFAULT SYSDATETIME(),
    -- phase 2: text
    FetchedOn     DATETIME2(0)   NULL,
    Pages         SMALLINT       NULL,
    TextChars     INT            NULL,
    DocText       NVARCHAR(MAX)  NULL,
    -- phase 3: analysis
    Summary       NVARCHAR(2000) NULL,
    Flags         VARCHAR(200)   NULL,                  -- comma list: elections, budget, landuse, schools, appointments
    AnalyzedOn    DATETIME2(0)   NULL,
    CONSTRAINT UQ_Document UNIQUE (MeetingId, DocType, Url)
);
GO

-- phase 2 (2026-12-10): outcome of the file download. OK / HTML (Agenda Center HTML agenda) / Sparse (< 150 chars a page: mostly scanned) /
-- NoText (scanned, no text layer) / NotPDF / Robots /
-- HTTP <code> / Error. fetch_docs.py retries NULL, HTTP 5xx and Error.
IF COL_LENGTH('meet.Document', 'FetchStatus') IS NULL
    ALTER TABLE meet.Document ADD FetchStatus VARCHAR(20) NULL;
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'IX_Meeting_Date')
    CREATE INDEX IX_Meeting_Date ON meet.Meeting (MeetingDate, LocalityCode);
GO

-- phase 5 (2026-12-11): board appointments pulled from files flagged "appointments" (analyze.py --appointments).
-- One row per board seat action the file states. Feeds the Recruiter's "Board openings" list (step 2).
IF COL_LENGTH('meet.Document', 'AppointmentsOn') IS NULL
    ALTER TABLE meet.Document ADD AppointmentsOn DATETIME2(0) NULL;   -- extraction done (even when it found no rows)
GO

IF OBJECT_ID('meet.Appointment') IS NULL
CREATE TABLE meet.Appointment (
    AppointmentId INT IDENTITY(1,1) NOT NULL PRIMARY KEY,
    DocumentId    INT            NOT NULL REFERENCES meet.Document (DocumentId),
    LocalityCode  VARCHAR(3)     NOT NULL,
    Board         NVARCHAR(200)  NOT NULL,              -- board / commission / authority the seat is on
    Action        VARCHAR(20)    NOT NULL,              -- Vacancy / TermEnding / Pending / Appointed / Reappointed / Resigned
    PersonName    NVARCHAR(150)  NULL,                  -- as written; NULL when the file names no one
    District      NVARCHAR(100)  NULL,                  -- magisterial district / ward / seat type, when stated
    TermEnd       NVARCHAR(40)   NULL,                  -- as written (e.g. "12/31/2030", "June 2027")
    Detail        NVARCHAR(400)  NULL,                  -- short plain note from the text
    ExtractedOn   DATETIME2(0)   NOT NULL DEFAULT SYSDATETIME()
);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'IX_Appointment_Locality')
    CREATE INDEX IX_Appointment_Locality ON meet.Appointment (LocalityCode, Action);
GO

-- phase 6 (2026-12-11): local issues tagged on each analyzed agenda / minutes (analyze.py --issues). Up to 5 per file.
-- Feeds the page's Issues view (across Virginia, spotlights, only here, locality brief) and later the Recruiter.
-- The category list lives in analyze.py (ISSUE_CATS), so it can change without a schema change.
IF COL_LENGTH('meet.Document', 'IssuesOn') IS NULL
    ALTER TABLE meet.Document ADD IssuesOn DATETIME2(0) NULL;         -- tagging done (even when it found none)
GO

IF OBJECT_ID('meet.Issue') IS NULL
CREATE TABLE meet.Issue (
    IssueId       INT IDENTITY(1,1) NOT NULL PRIMARY KEY,
    DocumentId    INT            NOT NULL REFERENCES meet.Document (DocumentId),
    LocalityCode  VARCHAR(3)     NOT NULL,
    Rank          TINYINT        NOT NULL,              -- 1 = most significant in the file
    Category      VARCHAR(40)    NOT NULL,              -- from analyze.py ISSUE_CATS (Data centers, Housing, ...)
    Label         NVARCHAR(200)  NOT NULL,              -- 4-12 words, specific: project, place, size, dollars
    Stage         VARCHAR(20)    NOT NULL,              -- Public hearing / Vote / Decided / Discussion / Presentation
    Major         BIT            NOT NULL,              -- public hearing, large or contested item, or new policy
    ExtractedOn   DATETIME2(0)   NOT NULL DEFAULT SYSDATETIME()
);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'IX_Issue_Locality')
    CREATE INDEX IX_Issue_Locality ON meet.Issue (LocalityCode, Category);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'IX_Issue_Category')
    CREATE INDEX IX_Issue_Category ON meet.Issue (Category, Major);
GO
