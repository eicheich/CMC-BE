-- Phase 5B.2 (Revised v2): PostgreSQL Schema, RLS, Least-Privilege Grants & Atomic Quota/Guest RPCs
-- Target: Supabase PostgreSQL (Free Tier)

-- ============================================================================
-- 1. TABLES
-- ============================================================================

CREATE TABLE IF NOT EXISTS public.profiles (
    id uuid PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
    display_name text CHECK (display_name IS NULL OR char_length(display_name) <= 100),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.verification_history (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    citation_text text NOT NULL CHECK (char_length(btrim(citation_text)) >= 1 AND char_length(citation_text) <= 2000),
    style text NOT NULL CHECK (style IN ('apa', 'ieee', 'mla', 'chicago', 'harvard', 'vancouver')),
    status text NOT NULL CHECK (status IN ('verified_match', 'possible_match', 'metadata_mismatch', 'not_found', 'verification_unavailable')),
    match_score numeric(5, 2) CHECK (match_score IS NULL OR (match_score >= 0 AND match_score <= 100)),
    parsed_input jsonb NOT NULL,
    best_match jsonb,
    comparison jsonb NOT NULL,
    reasons jsonb NOT NULL DEFAULT '[]'::jsonb,
    identity_assessment jsonb,
    metadata_assessment jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.daily_usage_quotas (
    user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    quota_date date NOT NULL DEFAULT ((now() AT TIME ZONE 'UTC')::date),
    used_count integer NOT NULL DEFAULT 0 CHECK (used_count >= 0 AND used_count <= 10),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_daily_usage_quotas PRIMARY KEY (user_id, quota_date)
);

CREATE TABLE IF NOT EXISTS public.quota_reservations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    quota_date date NOT NULL,
    status text NOT NULL DEFAULT 'reserved' CHECK (status IN ('reserved', 'refunded')),
    created_at timestamptz NOT NULL DEFAULT now(),
    refunded_at timestamptz
);

-- Append-only per-attempt guest trial ledger: every attempt gets its own immutable reservation id.
CREATE TABLE IF NOT EXISTS public.guest_trials (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cookie_token_hash text NOT NULL CHECK (cookie_token_hash ~ '^[0-9a-f]{64}$'),
    ip_hash text NOT NULL CHECK (ip_hash ~ '^[0-9a-f]{64}$'),
    status text NOT NULL DEFAULT 'reserved' CHECK (status IN ('reserved', 'refunded')),
    created_at timestamptz NOT NULL DEFAULT now(),
    refunded_at timestamptz
);

-- ============================================================================
-- 2. INDEXES
-- ============================================================================

CREATE INDEX IF NOT EXISTS idx_verification_history_user_created
    ON public.verification_history (user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_quota_reservations_user_date
    ON public.quota_reservations (user_id, quota_date);

-- Enforces at most one active/completed ('reserved') trial per cookie at the DB level.
CREATE UNIQUE INDEX IF NOT EXISTS uq_guest_trials_active_cookie
    ON public.guest_trials (cookie_token_hash)
    WHERE status = 'reserved';

CREATE INDEX IF NOT EXISTS idx_guest_trials_cookie_created
    ON public.guest_trials (cookie_token_hash, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_guest_trials_ip_window
    ON public.guest_trials (ip_hash, created_at DESC);

-- ============================================================================
-- 3. ROW LEVEL SECURITY (RLS) & LEAST-PRIVILEGE TABLE GRANTS
-- ============================================================================

ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.verification_history ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.daily_usage_quotas ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.quota_reservations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.guest_trials ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.profiles FROM PUBLIC, anon, authenticated;
REVOKE ALL ON public.verification_history FROM PUBLIC, anon, authenticated;
REVOKE ALL ON public.daily_usage_quotas FROM PUBLIC, anon, authenticated;
REVOKE ALL ON public.quota_reservations FROM PUBLIC, anon, authenticated;
REVOKE ALL ON public.guest_trials FROM PUBLIC, anon, authenticated;

-- profiles: trigger-provisioned; authenticated user may SELECT & UPDATE only own display_name
GRANT SELECT ON public.profiles TO authenticated;
GRANT UPDATE (display_name) ON public.profiles TO authenticated;
GRANT ALL ON public.profiles TO service_role;

DROP POLICY IF EXISTS "profiles_select_own" ON public.profiles;
CREATE POLICY "profiles_select_own"
    ON public.profiles FOR SELECT
    TO authenticated
    USING ((select auth.uid()) = id);

DROP POLICY IF EXISTS "profiles_insert_own" ON public.profiles;

DROP POLICY IF EXISTS "profiles_update_own" ON public.profiles;
CREATE POLICY "profiles_update_own"
    ON public.profiles FOR UPDATE
    TO authenticated
    USING ((select auth.uid()) = id)
    WITH CHECK ((select auth.uid()) = id);

-- verification_history: backend-only INSERT (service_role); user may only SELECT & DELETE own rows
GRANT SELECT, DELETE ON public.verification_history TO authenticated;
GRANT ALL ON public.verification_history TO service_role;

DROP POLICY IF EXISTS "history_select_own" ON public.verification_history;
CREATE POLICY "history_select_own"
    ON public.verification_history FOR SELECT
    TO authenticated
    USING ((select auth.uid()) = user_id);

DROP POLICY IF EXISTS "history_insert_own" ON public.verification_history;

DROP POLICY IF EXISTS "history_delete_own" ON public.verification_history;
CREATE POLICY "history_delete_own"
    ON public.verification_history FOR DELETE
    TO authenticated
    USING ((select auth.uid()) = user_id);

-- daily_usage_quotas: read-only for owner; all mutations backend-only via service_role RPCs
GRANT SELECT ON public.daily_usage_quotas TO authenticated;
GRANT ALL ON public.daily_usage_quotas TO service_role;

DROP POLICY IF EXISTS "quotas_select_own" ON public.daily_usage_quotas;
CREATE POLICY "quotas_select_own"
    ON public.daily_usage_quotas FOR SELECT
    TO authenticated
    USING ((select auth.uid()) = user_id);

-- quota_reservations & guest_trials: backend-only
GRANT ALL ON public.quota_reservations TO service_role;
GRANT ALL ON public.guest_trials TO service_role;

-- ============================================================================
-- 4. PROFILE AUTO-PROVISIONING TRIGGER
-- ============================================================================

CREATE OR REPLACE FUNCTION public.handle_new_user()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    INSERT INTO public.profiles (id)
    VALUES (NEW.id)
    ON CONFLICT (id) DO NOTHING;
    RETURN NEW;
END;
$$;

REVOKE ALL ON FUNCTION public.handle_new_user() FROM PUBLIC, anon, authenticated;

DROP TRIGGER IF EXISTS on_auth_user_created ON auth.users;
CREATE TRIGGER on_auth_user_created
    AFTER INSERT ON auth.users
    FOR EACH ROW
    EXECUTE FUNCTION public.handle_new_user();

CREATE OR REPLACE FUNCTION public.set_updated_at()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

REVOKE ALL ON FUNCTION public.set_updated_at() FROM PUBLIC, anon, authenticated;

DROP TRIGGER IF EXISTS on_profiles_updated ON public.profiles;
CREATE TRIGGER on_profiles_updated
    BEFORE UPDATE ON public.profiles
    FOR EACH ROW
    EXECUTE FUNCTION public.set_updated_at();

-- ============================================================================
-- 5. ATOMIC DAILY QUOTA RESERVATION & IDEMPOTENT REFUND RPCS (BACKEND-ONLY)
-- ============================================================================

DROP FUNCTION IF EXISTS public.consume_daily_quota();
CREATE OR REPLACE FUNCTION public.consume_daily_quota(p_user_id uuid)
RETURNS TABLE (
    allowed boolean,
    reservation_id uuid,
    used_count integer,
    remaining integer,
    quota_date date
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
#variable_conflict use_column
DECLARE
    v_today date := (now() AT TIME ZONE 'UTC')::date;
    v_used integer;
    v_res_id uuid;
BEGIN
    IF p_user_id IS NULL THEN
        RAISE EXCEPTION 'invalid_user_id' USING ERRCODE = '22023';
    END IF;

    INSERT INTO public.daily_usage_quotas (user_id, quota_date, used_count, updated_at)
    VALUES (p_user_id, v_today, 1, now())
    ON CONFLICT ON CONSTRAINT pk_daily_usage_quotas
    DO UPDATE SET
        used_count = public.daily_usage_quotas.used_count + 1,
        updated_at = now()
    WHERE public.daily_usage_quotas.used_count < 10
    RETURNING public.daily_usage_quotas.used_count INTO v_used;

    IF v_used IS NULL THEN
        RETURN QUERY SELECT false, NULL::uuid, 10, 0, v_today;
        RETURN;
    END IF;

    INSERT INTO public.quota_reservations (user_id, quota_date, status)
    VALUES (p_user_id, v_today, 'reserved')
    RETURNING id INTO v_res_id;

    RETURN QUERY SELECT true, v_res_id, v_used, (10 - v_used), v_today;
END;
$$;

REVOKE ALL ON FUNCTION public.consume_daily_quota(uuid) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.consume_daily_quota(uuid) TO service_role;

DROP FUNCTION IF EXISTS public.refund_daily_quota(uuid);
CREATE OR REPLACE FUNCTION public.refund_daily_quota(
    p_reservation_id uuid,
    p_user_id uuid
)
RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_quota_date date;
BEGIN
    IF p_reservation_id IS NULL OR p_user_id IS NULL THEN
        RETURN false;
    END IF;

    UPDATE public.quota_reservations
    SET status = 'refunded',
        refunded_at = now()
    WHERE id = p_reservation_id
      AND user_id = p_user_id
      AND status = 'reserved'
    RETURNING quota_date INTO v_quota_date;

    IF v_quota_date IS NULL THEN
        RETURN false;
    END IF;

    UPDATE public.daily_usage_quotas
    SET used_count = GREATEST(used_count - 1, 0),
        updated_at = now()
    WHERE user_id = p_user_id
      AND quota_date = v_quota_date;

    RETURN true;
END;
$$;

REVOKE ALL ON FUNCTION public.refund_daily_quota(uuid, uuid) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.refund_daily_quota(uuid, uuid) TO service_role;

-- ============================================================================
-- 6. ATOMIC GUEST TRIAL RESERVATION & BOUNDED REFUND RPCS (BACKEND-ONLY)
-- ============================================================================
-- Policy:
--   * 1 successful/active ('reserved') verification per cookie.
--   * Up to 2 retries when providers fail (max 3 attempts total per cookie: 1 initial + 2 retries).
--   * Max 3 unique active guests ('reserved') per ip_hash in 24 hours.
--   * Max 9 actual attempts ('reserved' + 'refunded') per ip_hash in 24 hours.

CREATE OR REPLACE FUNCTION public.reserve_guest_trial(
    p_cookie_token_hash text,
    p_ip_hash text
)
RETURNS TABLE (
    allowed boolean,
    reason text,
    reservation_id uuid
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_cookie_reserved integer;
    v_cookie_refunded integer;
    v_ip_unique_guests integer;
    v_ip_total_attempts integer;
    v_res_id uuid;
BEGIN
    IF p_cookie_token_hash IS NULL OR p_cookie_token_hash !~ '^[0-9a-f]{64}$'
       OR p_ip_hash IS NULL OR p_ip_hash !~ '^[0-9a-f]{64}$' THEN
        RAISE EXCEPTION 'invalid_guest_hash' USING ERRCODE = '22023';
    END IF;

    -- Acquire in strict hierarchy (namespace 1 = cookie, namespace 2 = IP) to prevent deadlocks.
    PERFORM pg_advisory_xact_lock(1, hashtext(p_cookie_token_hash));
    PERFORM pg_advisory_xact_lock(2, hashtext(p_ip_hash));

    SELECT
        count(*) FILTER (WHERE status = 'reserved')::integer,
        count(*) FILTER (WHERE status = 'refunded')::integer
    INTO v_cookie_reserved, v_cookie_refunded
    FROM public.guest_trials
    WHERE cookie_token_hash = p_cookie_token_hash;

    IF v_cookie_reserved > 0 THEN
        RETURN QUERY SELECT false, 'cookie_used'::text, NULL::uuid;
        RETURN;
    END IF;

    IF v_cookie_refunded >= 3 THEN
        RETURN QUERY SELECT false, 'retry_limit_exceeded'::text, NULL::uuid;
        RETURN;
    END IF;

    SELECT
        count(DISTINCT cookie_token_hash) FILTER (WHERE status = 'reserved')::integer,
        count(*)::integer
    INTO v_ip_unique_guests, v_ip_total_attempts
    FROM public.guest_trials
    WHERE ip_hash = p_ip_hash
      AND created_at > now() - interval '24 hours';

    IF v_ip_unique_guests >= 3 THEN
        RETURN QUERY SELECT false, 'ip_limit_exceeded'::text, NULL::uuid;
        RETURN;
    END IF;

    IF v_ip_total_attempts >= 9 THEN
        RETURN QUERY SELECT false, 'ip_attempt_limit_exceeded'::text, NULL::uuid;
        RETURN;
    END IF;

    INSERT INTO public.guest_trials (cookie_token_hash, ip_hash, status, created_at, refunded_at)
    VALUES (p_cookie_token_hash, p_ip_hash, 'reserved', now(), NULL)
    RETURNING id INTO v_res_id;

    RETURN QUERY SELECT true, 'ok'::text, v_res_id;
END;
$$;

REVOKE ALL ON FUNCTION public.reserve_guest_trial(text, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.reserve_guest_trial(text, text) TO service_role;

CREATE OR REPLACE FUNCTION public.refund_guest_trial(p_reservation_id uuid)
RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_res_id uuid;
BEGIN
    IF p_reservation_id IS NULL THEN
        RETURN false;
    END IF;

    UPDATE public.guest_trials
    SET status = 'refunded',
        refunded_at = now()
    WHERE id = p_reservation_id
      AND status = 'reserved'
    RETURNING id INTO v_res_id;

    RETURN v_res_id IS NOT NULL;
END;
$$;

REVOKE ALL ON FUNCTION public.refund_guest_trial(uuid) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.refund_guest_trial(uuid) TO service_role;
