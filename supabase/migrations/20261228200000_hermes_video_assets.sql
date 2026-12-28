DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hermes_runtime') THEN
        CREATE ROLE hermes_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS public.hermes_video_assets (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id uuid NOT NULL UNIQUE REFERENCES public.hermes_jobs(id) ON DELETE CASCADE,
    topic text NOT NULL,
    idempotency_key text,
    aspect_ratio text NOT NULL DEFAULT '16:9' CHECK (aspect_ratio IN ('16:9', '9:16')),
    target_duration_seconds integer NOT NULL DEFAULT 90 CHECK (target_duration_seconds BETWEEN 30 AND 180),
    title text,
    description text,
    tags text[] NOT NULL DEFAULT '{}',
    script jsonb NOT NULL DEFAULT '{}'::jsonb,
    captions_srt text,
    thumbnail_path text,
    thumbnail_uploaded boolean NOT NULL DEFAULT false,
    video_path text,
    duration_seconds numeric(12,3),
    video_bytes bigint,
    status text NOT NULL DEFAULT 'queued'
        CHECK (status IN (
            'queued', 'researching', 'scripting', 'narrating', 'rendering',
            'auditing', 'ready_for_review', 'uploading_private',
            'processing', 'uploaded_private', 'approved_publication',
            'publishing', 'published', 'failed', 'paused'
        )),
    audit_report jsonb NOT NULL DEFAULT '{}'::jsonb,
    youtube_video_id text UNIQUE,
    youtube_upload_session_url text,
    youtube_processing_status text,
    privacy_status text NOT NULL DEFAULT 'private'
        CHECK (privacy_status IN ('private', 'unlisted', 'public')),
    approval_status text NOT NULL DEFAULT 'pending'
        CHECK (approval_status IN ('pending', 'approved', 'rejected')),
    approved_at timestamptz,
    error_message text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_hermes_video_assets_status_created
    ON public.hermes_video_assets (status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_hermes_video_assets_job
    ON public.hermes_video_assets (job_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_hermes_video_assets_idempotency
    ON public.hermes_video_assets (idempotency_key)
    WHERE idempotency_key IS NOT NULL;

ALTER TABLE public.hermes_video_assets ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'hermes_video_assets'
          AND policyname = 'hermes_runtime_service_access'
    ) THEN
        CREATE POLICY hermes_runtime_service_access
            ON public.hermes_video_assets
            FOR ALL TO hermes_runtime
            USING (true)
            WITH CHECK (true);
    END IF;
END $$;

GRANT SELECT, INSERT, UPDATE, DELETE ON public.hermes_video_assets TO hermes_runtime;
