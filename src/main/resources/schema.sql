CREATE TABLE IF NOT EXISTS public.short_links (
    code varchar(8) COLLATE "C" PRIMARY KEY CHECK (code ~ '^[0-9A-Za-z]{8}$'),
    destination text NOT NULL,
    redirect_count bigint NOT NULL DEFAULT 0 CHECK (redirect_count >= 0)
);
