-- Gop bang detail (details cua audit, quan he 1 - 0..1, khoa chinh = audit_id) vao 2 cot cause, auto_actions cua
-- audit, roi xoa bang detail. Khong them jsonb moi: auto_actions von la jsonb.
-- Chi can cho DB tao tu ban cu (truoc 2026-12-11); incident.sql / incident_bang_con.sql hien tai khong con bang detail.
--
-- Thu tu:
--   1. Chay lai incident.sql (them 2 cot cho audit) roi incident_bang_con.sql (audit_create ghi thang vao audit).
--   2. Chay file nay: chep dong con lai cua detail sang audit (dong ham cu ghi truoc buoc 1) va xoa bang.
-- Dung, khong doi gi, neu audit chua co 2 cot hoac audit_create con ghi vao detail.
-- Loi goi audit_create(p_audit, p_detail) khong doi nen backend cu / moi deu ghi duoc audit trong luc chuyen.
-- KHONG hoan tac duoc (du lieu da nam o audit). Chay lai van dung (IF EXISTS).

BEGIN;

DO $$
BEGIN
    IF (SELECT count(*) FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'audit' AND column_name IN ('cause', 'auto_actions')) < 2 THEN
        RAISE EXCEPTION 'audit chua co cot cause / auto_actions: chay lai incident.sql truoc';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_proc
               WHERE pronamespace = 'public'::regnamespace AND proname = 'audit_create'
                 AND prosrc ~ '\mpublic\.detail\M') THEN
        RAISE EXCEPTION 'audit_create con ghi vao bang detail: chay lai incident_bang_con.sql truoc';
    END IF;
    IF to_regclass('public.detail') IS NOT NULL THEN
        EXECUTE 'UPDATE public.audit AS a
                 SET cause = d.cause, auto_actions = d.auto_actions
                 FROM public.detail AS d
                 WHERE d.audit_id = a.audit_id';
    END IF;
END $$;

DROP TABLE IF EXISTS public.detail;

COMMIT;

NOTIFY pgrst, 'reload schema';
