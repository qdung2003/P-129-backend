-- Xoa 3 cot jsonb cu incident.evidence, incident.analysis, audit.details (du lieu da o 2 bang con evidence,
-- analysis va 2 cot cause / auto_actions cua audit: incident.sql, incident_bang_con.sql + incident_bang_con_chep.sql)
-- va ham su_co_ghi_quyet_dinh (chi ghi vao bang cu su_co / su_co_audit, khong code nao goi).
-- Chi can cho DB tao tu ban cu (truoc 2026-12-11); incident.sql hien tai khong con 3 cot nay.
-- CHAY SAU KHI backend doc/ghi bang con da deploy: backend cu ghi thang 3 cot nay, xoa truoc thi Supabase
-- tu choi lenh tao / duyet su co va ghi audit.
-- Truoc khi xoa, kiem tra da chep du (moi su co co dong analysis, so dong evidence = so mau trong cot cu,
-- audit co details khac '{}' thi co cause hoac auto_actions); thieu thi dung, khong xoa gi: chay lai
-- incident_bang_con_chep.sql roi chay file nay.
-- KHONG hoan tac duoc. Da chay tren Supabase ngay 2026-12-11. Chay lai van dung (IF EXISTS).

BEGIN;

DO $$
DECLARE
    v_thieu bigint;
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema = 'public' AND table_name = 'incident' AND column_name = 'analysis') THEN
        EXECUTE 'SELECT count(*) FROM public.incident AS i
                 WHERE NOT EXISTS (SELECT 1 FROM public.analysis AS a WHERE a.incident_id = i.id)'
            INTO v_thieu;
        IF v_thieu > 0 THEN
            RAISE EXCEPTION '% su co chua co dong analysis: chay incident_bang_con_chep.sql truoc', v_thieu;
        END IF;
    END IF;

    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema = 'public' AND table_name = 'incident' AND column_name = 'evidence') THEN
        EXECUTE 'SELECT count(*) FROM public.incident AS i
                 WHERE jsonb_array_length(i.evidence)
                       <> (SELECT count(*) FROM public.evidence AS e WHERE e.incident_id = i.id)'
            INTO v_thieu;
        IF v_thieu > 0 THEN
            RAISE EXCEPTION '% su co lech so mau evidence: chay incident_bang_con_chep.sql truoc', v_thieu;
        END IF;
    END IF;

    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema = 'public' AND table_name = 'audit' AND column_name = 'details') THEN
        EXECUTE 'SELECT count(*) FROM public.audit AS a
                 WHERE a.details <> ''{}''::jsonb
                   AND a.cause IS NULL AND a.auto_actions IS NULL'
            INTO v_thieu;
        IF v_thieu > 0 THEN
            RAISE EXCEPTION '% audit co details nhung chua co cause / auto_actions: chay incident_bang_con_chep.sql truoc', v_thieu;
        END IF;
    END IF;
END $$;

ALTER TABLE public.incident
    DROP COLUMN IF EXISTS evidence,
    DROP COLUMN IF EXISTS analysis;

ALTER TABLE public.audit
    DROP COLUMN IF EXISTS details;

DROP FUNCTION IF EXISTS public.su_co_ghi_quyet_dinh(bigint, text, text, jsonb, jsonb);

COMMIT;
