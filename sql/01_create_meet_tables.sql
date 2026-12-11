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
