-- Apply BEFORE deploying the manual-order executor/web together. UI origin never
-- changes; management mode is durable in the shared trading-control volume.
CREATE TABLE IF NOT EXISTS public.manual_position_ownership (
    ticker TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    con_id BIGINT NOT NULL CHECK (con_id > 0),
    request_id TEXT NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE public.manual_position_ownership ENABLE ROW LEVEL SECURITY;
-- No anon/authenticated policy: the server must use its service-role credential.
REVOKE ALL ON public.manual_position_ownership FROM anon, authenticated;
GRANT SELECT, INSERT ON public.manual_position_ownership TO service_role;

CREATE TABLE IF NOT EXISTS public.manual_order_schema (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    version INTEGER NOT NULL CHECK (version = 1)
);
INSERT INTO public.manual_order_schema(id, version) VALUES (1, 1) ON CONFLICT (id) DO NOTHING;
ALTER TABLE public.manual_order_schema ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.manual_order_schema FROM anon, authenticated;
GRANT SELECT ON public.manual_order_schema TO service_role;

SELECT CASE WHEN to_regclass('public.manual_position_ownership') IS NOT NULL
    AND (SELECT relrowsecurity FROM pg_class
         WHERE oid = 'public.manual_position_ownership'::regclass)
    THEN 'OK: manual ownership table with RLS'
    ELSE 'FAIL: manual ownership schema' END AS verification;

SELECT CASE WHEN (SELECT version FROM public.manual_order_schema WHERE id=1) = 1
    AND (SELECT relrowsecurity FROM pg_class WHERE oid='public.manual_order_schema'::regclass)
    THEN 'OK: protocol 1 capability with RLS' ELSE 'FAIL: manual order capability' END AS verification;
