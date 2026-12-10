-- Machine translations (Gemma) of non-English headlines / summaries / article titles shown in the UI.
-- Keyed by md5 of the source text, so a headline that changes simply gets a new row and the API joins on md5(text): nothing can go stale.
create table if not exists translations (
    h          text primary key,          -- md5(source text)
    lang       text,                      -- detected source language / script
    en         text not null,             -- English translation
    model      text,
    created_at timestamptz not null default now()
);
