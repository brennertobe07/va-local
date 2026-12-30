-- VA Local: a short, reusable topic per issue (analyze.py --topics), for "Rising this month" on the Issues view.
-- The 18 categories are too broad to trend (Development and rezoning is in most localities every month); the topic
-- is one level down, e.g. "Cannabis retail zoning", "Battery storage ordinance". NULL = not tagged yet.
-- Run: sqlcmd -S INSTANCE-1 -d Elected_VA -E -I -i sql\03_issue_topic.sql
IF COL_LENGTH('meet.Issue', 'Topic') IS NULL
    ALTER TABLE meet.Issue ADD Topic nvarchar(80) NULL;
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'IX_Issue_Topic' AND object_id = OBJECT_ID('meet.Issue'))
    CREATE INDEX IX_Issue_Topic ON meet.Issue (Topic) INCLUDE (Category, LocalityCode, DocumentId);
GO
