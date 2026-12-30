-- Durable private video blobs stored in PostgreSQL while Supabase Storage is quota-restricted.
CREATE TABLE IF NOT EXISTS public.hermes_video_blobs (
    video_id UUID PRIMARY KEY REFERENCES public.hermes_video_assets(id) ON DELETE CASCADE,
    mp4 BYTEA NOT NULL,
    thumbnail BYTEA,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT hermes_video_blobs_mp4_size CHECK (octet_length(mp4) BETWEEN 1 AND 16777216),
    CONSTRAINT hermes_video_blobs_thumbnail_size CHECK (thumbnail IS NULL OR octet_length(thumbnail) <= 2097152)
);
ALTER TABLE public.hermes_video_blobs ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.hermes_video_blobs FROM anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.hermes_video_blobs TO service_role;
