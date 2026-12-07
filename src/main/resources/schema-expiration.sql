CREATE TABLE IF NOT EXISTS public.short_link_expirations (
    code varchar(8) COLLATE "C" PRIMARY KEY REFERENCES public.short_links(code) ON DELETE CASCADE,
    expires_at timestamp(6) with time zone NOT NULL
);
