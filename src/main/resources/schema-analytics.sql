CREATE TABLE IF NOT EXISTS public.short_link_daily_redirects (
    code varchar(8) COLLATE "C" NOT NULL REFERENCES public.short_links(code) ON DELETE CASCADE,
    redirect_date date NOT NULL,
    redirect_count bigint NOT NULL CHECK (redirect_count > 0),
    PRIMARY KEY (code, redirect_date)
);
