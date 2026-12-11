-- Apply 20261211_manual_position_ownership.sql FIRST, then this file.
-- Deploy web and executor together. Neither migration places/cancels broker orders.
BEGIN;
ALTER TABLE public.manual_order_schema DROP CONSTRAINT IF EXISTS manual_order_schema_version_check;
UPDATE public.manual_order_schema SET version=2 WHERE id=1 AND version=1;
ALTER TABLE public.manual_position_ownership ADD COLUMN IF NOT EXISTS management_policy TEXT
    CHECK (management_policy IN ('BOT','MANUAL'));
ALTER TABLE public.manual_position_ownership ADD COLUMN IF NOT EXISTS entry_origin TEXT NOT NULL DEFAULT 'MANUAL';
GRANT SELECT, INSERT, UPDATE ON public.manual_position_ownership TO service_role;

-- NULL preserves honest legacy provenance. Existing strategy-ledger positions
-- remain bot-managed unless the executor's verified UI ownership says otherwise.
ALTER TABLE public.portfolio_positions ADD COLUMN IF NOT EXISTS entry_origin TEXT;
ALTER TABLE public.portfolio_positions ADD COLUMN IF NOT EXISTS management_policy TEXT;
ALTER TABLE public.portfolio_positions ADD COLUMN IF NOT EXISTS manual_sell_exec_ids TEXT[] NOT NULL DEFAULT '{}';
ALTER TABLE public.trade_history ADD COLUMN IF NOT EXISTS entry_origin TEXT;
ALTER TABLE public.trade_history ADD COLUMN IF NOT EXISTS management_policy TEXT;
ALTER TABLE public.trade_history ADD COLUMN IF NOT EXISTS exit_origin TEXT;
ALTER TABLE public.trade_history ADD COLUMN IF NOT EXISTS manual_order_id TEXT;
ALTER TABLE public.ibkr_fills ADD COLUMN IF NOT EXISTS order_origin TEXT;
ALTER TABLE public.ibkr_fills ADD COLUMN IF NOT EXISTS order_ref TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS trade_history_manual_order ON public.trade_history(manual_order_id)
    WHERE manual_order_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS public.manual_order_audit (
    request_id TEXT PRIMARY KEY, ticker TEXT NOT NULL, account_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('BUY','SELL')),
    order_origin TEXT NOT NULL CHECK (order_origin='MANUAL'),
    entry_origin TEXT, management_policy TEXT NOT NULL,
    plan JSONB NOT NULL, state TEXT NOT NULL DEFAULT 'submitting',
    filled NUMERIC NOT NULL DEFAULT 0, average_price NUMERIC, commission NUMERIC,
    executions JSONB NOT NULL DEFAULT '[]', applied BOOLEAN NOT NULL DEFAULT false,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), completed_at TIMESTAMPTZ
);
ALTER TABLE public.manual_order_audit ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.manual_order_audit FROM anon, authenticated;
GRANT SELECT, INSERT ON public.manual_order_audit TO service_role;

CREATE OR REPLACE FUNCTION public.freeze_manual_management()
RETURNS trigger LANGUAGE plpgsql SET search_path=public AS $$
BEGIN
    IF OLD.management_policy IS NOT NULL AND
       (NEW.management_policy IS DISTINCT FROM OLD.management_policy OR
        NEW.entry_origin IS DISTINCT FROM OLD.entry_origin OR
        NEW.account_id IS DISTINCT FROM OLD.account_id OR
        NEW.con_id IS DISTINCT FROM OLD.con_id OR
        NEW.request_id IS DISTINCT FROM OLD.request_id) THEN
        RAISE EXCEPTION 'Purchase ownership is immutable';
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS freeze_manual_management ON public.manual_position_ownership;
CREATE TRIGGER freeze_manual_management BEFORE UPDATE ON public.manual_position_ownership
    FOR EACH ROW EXECUTE FUNCTION public.freeze_manual_management();

-- Single transaction: terminal audit + ledger quantity + one realized sale row.
-- The durable request row is locked before checking applied, so response loss
-- and concurrent retries cannot double-book a partial sale.
CREATE OR REPLACE FUNCTION public.apply_manual_order(p JSONB)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=public AS $$
DECLARE
    a public.manual_order_audit%ROWTYPE;
    pos public.portfolio_positions%ROWTYPE;
    q NUMERIC := (p->>'filled')::numeric;
    px NUMERIC := (p->>'average_price')::numeric;
    remaining NUMERIC;
    last_fill TIMESTAMPTZ := (p->>'last_fill')::timestamptz;
    basis NUMERIC;
    evidence JSONB;
    fee NUMERIC;
BEGIN
    SELECT * INTO STRICT a FROM public.manual_order_audit
        WHERE request_id=p->>'request_id' FOR UPDATE;
    IF a.applied THEN RETURN true; END IF;
    IF p->>'state' NOT IN ('filled','cancelled') OR q IS NULL OR q<0 OR q<>trunc(q)
       OR q>(a.plan->>'shares')::numeric OR (q>0 AND (px IS NULL OR px<=0 OR last_fill IS NULL)) THEN
        RAISE EXCEPTION 'Invalid terminal execution evidence';
    END IF;
    -- Terminal local evidence can predate the commission callback. The persisted
    -- execution is authoritative only when its account, ticker and request match.
    SELECT coalesce(jsonb_agg(incoming.e || jsonb_build_object('commission',
        coalesce(CASE WHEN f.commission>0 THEN f.commission END,
                 CASE WHEN (old.e->>'commission')::numeric>0 THEN (old.e->>'commission')::numeric END,
                 CASE WHEN (incoming.e->>'commission')::numeric>0
                      THEN (incoming.e->>'commission')::numeric END))), '[]')
        INTO evidence
        FROM jsonb_array_elements(p->'executions') AS incoming(e)
        LEFT JOIN public.ibkr_fills f ON f.exec_id=incoming.e->>'exec_id'
            AND f.account_id=a.account_id AND f.ticker=a.ticker
            AND f.side=CASE WHEN a.action='BUY' THEN 'BOT' ELSE 'SLD' END
            AND f.order_ref='manual:'||a.request_id
            AND f.shares=(incoming.e->>'shares')::numeric AND f.price=(incoming.e->>'price')::numeric
        LEFT JOIN LATERAL (SELECT x AS e FROM jsonb_array_elements(a.executions) x
                           WHERE x->>'exec_id'=incoming.e->>'exec_id') old ON true;
    SELECT CASE WHEN count(*)>0 AND count(*)=count(e->>'commission')
                THEN sum((e->>'commission')::numeric) END INTO fee
        FROM jsonb_array_elements(evidence) e;
    SELECT * INTO pos FROM public.portfolio_positions WHERE ticker=a.ticker FOR UPDATE;
    IF a.action='BUY' AND q>0 THEN
        IF pos.ticker IS NOT NULL THEN RAISE EXCEPTION 'Purchase would merge another lot'; END IF;
        INSERT INTO public.portfolio_positions
            (ticker,shares,buy_price,buy_date,buy_reason,buy_source,entry_origin,management_policy,
             hwm_price,hwm_date,highest_unrealized_pct,closed_above_entry,scaled_out)
        VALUES (a.ticker,q,px,(p->>'first_fill')::timestamptz,'UI purchase '||a.request_id,'manual',
                'MANUAL',a.management_policy,px,last_fill::date,0,false,false);
        UPDATE public.portfolio_positions SET buy_commission=fee
            WHERE ticker=a.ticker;
    ELSIF a.action='SELL' AND q>0 AND a.plan->'position' IS NOT NULL
          AND a.plan->'position' <> 'null'::jsonb THEN
        IF pos.ticker IS NULL OR pos.shares<>(a.plan->>'initial_shares')::numeric
           OR pos.buy_date::timestamptz<>(a.plan->'position'->>'buy_date')::timestamptz
           OR pos.buy_price<>(a.plan->'position'->>'buy_price')::numeric THEN
            RAISE EXCEPTION 'Sale ledger changed; reconcile instead of overwriting';
        END IF;
        basis := pos.buy_price;
        remaining := pos.shares-q;
        IF remaining<0 THEN RAISE EXCEPTION 'Sale exceeds recorded inventory'; END IF;
        INSERT INTO public.trade_history
            (ticker,shares,buy_price,buy_date,buy_reason,sell_price,sell_date,sell_reason,
             profit_loss,percent_return,entry_origin,management_policy,exit_origin,manual_order_id,
             buy_commission,sell_commission)
        VALUES (a.ticker,q,basis,pos.buy_date,pos.buy_reason,px,last_fill,
                'Operator-confirmed manual sale; executions in manual_order_audit',
                round((px-basis)*q,2),round((px/basis-1)*100,2),
                a.entry_origin,a.management_policy,'MANUAL',a.request_id,
                CASE WHEN pos.buy_commission IS NULL THEN NULL ELSE pos.buy_commission*q/pos.shares END,
                fee);
        IF remaining=0 THEN
            DELETE FROM public.portfolio_positions WHERE ticker=a.ticker;
        ELSE
            -- IDs exclude only this trim, not another fill at the same timestamp.
            -- Preserve any earlier automated scale-out's legacy time boundary.
            UPDATE public.portfolio_positions SET shares=remaining,
                manual_sell_exec_ids=manual_sell_exec_ids || ARRAY(
                    SELECT e->>'exec_id' FROM jsonb_array_elements(evidence) e),
                buy_commission=CASE WHEN buy_commission IS NULL THEN NULL
                    ELSE buy_commission*remaining/(remaining+q) END
                WHERE ticker=a.ticker;
        END IF;
    END IF;
    -- External holdings with unknown acquisition history are retained in this
    -- audit, NOT fabricated as a dated trade with an invented realized return.
    UPDATE public.manual_order_audit SET state=p->>'state',filled=q,average_price=px,
        commission=fee,executions=evidence,
        applied=true,completed_at=now() WHERE request_id=a.request_id;
    RETURN true;
END $$;
REVOKE ALL ON FUNCTION public.apply_manual_order(JSONB) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.apply_manual_order(JSONB) TO service_role;

-- Commission callbacks can arrive after terminal booking. Resolve by execution
-- ID, never by a ticker-wide time window that could mix different round trips.
CREATE OR REPLACE FUNCTION public.sync_manual_commission(p_exec_id TEXT, p_commission NUMERIC)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path=public AS $$
DECLARE a public.manual_order_audit%ROWTYPE; total NUMERIC; changed integer := 0;
BEGIN
    IF p_exec_id IS NULL OR p_commission IS NULL OR p_commission<0 THEN RETURN 0; END IF;
    FOR a IN SELECT * FROM public.manual_order_audit
             WHERE applied AND executions @> jsonb_build_array(jsonb_build_object('exec_id',p_exec_id))
             FOR UPDATE LOOP
        UPDATE public.manual_order_audit SET executions=(
            SELECT jsonb_agg(CASE WHEN e->>'exec_id'=p_exec_id
                THEN e || jsonb_build_object('commission',p_commission) ELSE e END)
            FROM jsonb_array_elements(a.executions) e)
            WHERE request_id=a.request_id RETURNING executions INTO a.executions;
        SELECT CASE WHEN count(*)=count(e->>'commission')
                    THEN sum((e->>'commission')::numeric) END INTO total
            FROM jsonb_array_elements(a.executions) e;
        IF total IS NOT NULL THEN
            UPDATE public.manual_order_audit SET commission=total WHERE request_id=a.request_id;
            IF a.action='SELL' THEN
                UPDATE public.trade_history SET sell_commission=total WHERE manual_order_id=a.request_id;
            ELSIF a.filled>0 THEN
                UPDATE public.portfolio_positions SET buy_commission=total*shares/a.filled
                    WHERE ticker=a.ticker AND buy_reason='UI purchase '||a.request_id;
                UPDATE public.trade_history SET buy_commission=total*shares/a.filled
                    WHERE ticker=a.ticker AND buy_reason='UI purchase '||a.request_id;
            END IF;
        END IF;
        changed := changed+1;
    END LOOP;
    RETURN changed;
END $$;
REVOKE ALL ON FUNCTION public.sync_manual_commission(TEXT,NUMERIC) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.sync_manual_commission(TEXT,NUMERIC) TO service_role;
COMMIT;

SELECT CASE WHEN (SELECT version FROM public.manual_order_schema WHERE id=1)=2
    AND to_regclass('public.manual_order_audit') IS NOT NULL
    AND to_regprocedure('public.apply_manual_order(jsonb)') IS NOT NULL
    AND to_regprocedure('public.sync_manual_commission(text,numeric)') IS NOT NULL
    THEN 'OK: manual trading protocol 2 and transactional accounting'
    ELSE 'FAIL: manual trading migration incomplete' END AS verification;
SELECT CASE WHEN EXISTS (SELECT 1 FROM information_schema.columns
    WHERE table_schema='public' AND table_name='manual_position_ownership' AND column_name='management_policy')
    AND (SELECT relrowsecurity FROM pg_class WHERE oid='public.manual_order_audit'::regclass)
    THEN 'OK: fixed policy and private audit' ELSE 'FAIL: policy/audit schema' END AS verification;
SELECT CASE WHEN EXISTS (SELECT 1 FROM information_schema.columns
    WHERE table_schema='public' AND table_name='portfolio_positions' AND column_name='manual_sell_exec_ids')
    AND EXISTS (SELECT 1 FROM information_schema.columns
    WHERE table_schema='public' AND table_name='ibkr_fills' AND column_name='order_ref')
    THEN 'OK: exact manual execution accounting' ELSE 'FAIL: execution identity columns' END AS verification;
