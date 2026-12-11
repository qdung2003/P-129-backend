-- Bo cot trung du lieu va dong audit khong mang thong tin (2026-12-11):
--   analysis.advice_severity : tu_van.muc_do, luon bang incident.severity; backend bo khoa nay.
--   analysis.auto_actions    : hanh_dong_tu_dong = ghep audit.auto_actions theo audit_id (backend doc tu audit).
--   analysis.base_summary    : giu cot, chi luu khi source = llm; dong nguon khac dang trung summary -> NULL.
--   audit                    : chi giu dong co lenh tu chay (auto_actions NOT NULL); xoa dong dong_y / tu_choi /
--                              tao_su_co khong lenh (da co trong incident: created_at, status, decided_at,
--                              decided_by); CHECK action chi con tao_su_co / tu_dong_thuc_thi.
--   ham audit_create         : backend ghi audit trong incident_create / incident_update_pending (audit_append).
-- Chi can cho DB tao tu ban cu (truoc 2026-12-11). Da chay tren Supabase ngay 2026-12-11; sau
-- incident_tach_lenh.sql (audit khong con cot auto_actions) file nay khong chay lai duoc nua.
--
-- Thu tu:
--   1. Chay lai incident_bang_con.sql: ham ban moi (audit_append; incident_full tra them audit; khong ghi 2 cot
--      sap xoa). Backend cu van chay duoc (audit_create con).
--   2. Deploy backend moi NGAY sau buoc 1: backend moi ghi dong audit qua khoa 'audit' cua p_children, ham cu bo
--      qua khoa nay (mat lenh tu chay neu deploy truoc buoc 1).
--   3. Chay file nay. Ham chua phai ban moi thi dung, khong xoa gi. Su co co lenh trong analysis.auto_actions ma
--      audit chua co dong lenh nao (vd backend cu tao trong luc cho) duoc bu mot dong tao_su_co truoc khi xoa cot.
--   4. Chay RIENG (mot cau, ngoai giao dich; VACUUM khong chay trong script nhieu cau):
--        VACUUM (FULL) public.analysis, public.audit;
-- KHONG hoan tac duoc: advice_severity (luon bang severity) va dong audit bi xoa mat (sao luu truoc neu can).
-- Chay lai van dung (IF EXISTS).

BEGIN;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_proc
                   WHERE pronamespace = 'public'::regnamespace AND proname = 'audit_append') THEN
        RAISE EXCEPTION 'Chua co ham audit_append: chay lai incident_bang_con.sql truoc';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_proc
               WHERE pronamespace = 'public'::regnamespace AND proname = 'incident_replace_children'
                 AND prosrc ~ '\m(advice_severity|auto_actions)\M') THEN
        RAISE EXCEPTION 'incident_replace_children con ghi cot sap xoa: chay lai incident_bang_con.sql truoc';
    END IF;
END $$;

-- Bu dong audit cho lenh chi co o analysis (lenh cua cau INSERT chi duoc phan tich khi cot con).
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema = 'public' AND table_name = 'analysis' AND column_name = 'auto_actions') THEN
        INSERT INTO public.audit (incident_id, action, auto_actions)
        SELECT a.incident_id, 'tao_su_co', a.auto_actions
        FROM public.analysis AS a
        WHERE jsonb_typeof(a.auto_actions) = 'array' AND jsonb_array_length(a.auto_actions) > 0
          AND NOT EXISTS (SELECT 1 FROM public.audit AS u
                          WHERE u.incident_id = a.incident_id
                            AND u.auto_actions IS NOT NULL AND u.auto_actions <> '[]'::jsonb);
    END IF;
END $$;

DELETE FROM public.audit WHERE auto_actions IS NULL OR auto_actions = '[]'::jsonb;

ALTER TABLE public.audit DROP CONSTRAINT IF EXISTS audit_action_check;
ALTER TABLE public.audit
    ADD CONSTRAINT audit_action_check CHECK (action IN ('tao_su_co', 'tu_dong_thuc_thi')),
    ALTER COLUMN auto_actions SET NOT NULL;

UPDATE public.analysis
SET base_summary = NULL
WHERE coalesce(source, 'local') <> 'llm' AND base_summary = summary;

ALTER TABLE public.analysis
    DROP COLUMN IF EXISTS advice_severity,
    DROP COLUMN IF EXISTS auto_actions;

DROP FUNCTION IF EXISTS public.audit_create(jsonb, jsonb);

COMMIT;

NOTIFY pgrst, 'reload schema';
