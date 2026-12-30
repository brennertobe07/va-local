-- VA Local: local news (pipeline/news.py). Headline, feed summary and link only -- never article text.
-- meet.NewsItem: one story per URL, from the outlets in pipeline/news_sources.json. TaggedOn NULL = not tagged yet.
-- meet.NewsLocality: the localities a tagged story is about (0..n per story).
-- Run: sqlcmd -S INSTANCE-1 -d Elected_VA -E -I -i sql\04_news.sql   (re-runnable)
IF OBJECT_ID('meet.NewsItem') IS NULL
CREATE TABLE meet.NewsItem (
    NewsId      int IDENTITY(1,1) NOT NULL CONSTRAINT PK_NewsItem PRIMARY KEY,
    Url         nvarchar(850)  NOT NULL CONSTRAINT UQ_NewsItem_Url UNIQUE,
    OutletId    varchar(40)    NOT NULL,           -- news_sources.json id
    Outlet      nvarchar(100)  NOT NULL,
    Title       nvarchar(500)  NOT NULL,
    Summary     nvarchar(1000) NULL,                -- the feed's own summary, trimmed
    PublishedOn datetime2(0)   NULL,                -- feed time, UTC
    FetchedOn   datetime2(0)   NOT NULL,
    TaggedOn    datetime2(0)   NULL,
    LocalGov    bit            NULL,                -- about a local public body's business
    Category    varchar(40)    NULL,                -- analyze.py ISSUE_CATS
    Topic       nvarchar(80)   NULL                 -- same vocabulary as meet.Issue.Topic
);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'IX_NewsItem_Published' AND object_id = OBJECT_ID('meet.NewsItem'))
    CREATE INDEX IX_NewsItem_Published ON meet.NewsItem (PublishedOn) INCLUDE (LocalGov, TaggedOn, Topic);
GO
IF OBJECT_ID('meet.NewsLocality') IS NULL
CREATE TABLE meet.NewsLocality (
    NewsId       int        NOT NULL CONSTRAINT FK_NewsLocality_Item REFERENCES meet.NewsItem (NewsId) ON DELETE CASCADE,
    LocalityCode varchar(3) NOT NULL,
    CONSTRAINT PK_NewsLocality PRIMARY KEY (NewsId, LocalityCode)
);
GO
