-- Xoa 7 cot tinh lai duoc tu cot khac (backend tinh khi doc) hoac khong ai doc:
--   analysis.sample_count        : so_mau = so dong evidence cua su co.
--   analysis.limitation          : gioi_han = cau co dinh evidence_analysis.GIOI_HAN khi su co co bang chung.
--   analysis.priority            : hitl.muc_uu_tien = khan_cap khi incident.severity = khan_cap hoac co escalated_at,
--                                  con lai = severity.
--   analysis.overdue             : hitl.qua_han_duyet = incident.review_deadline IS NULL.
--   analysis.previous_deadline   : hitl.han_duyet_truoc, khong ai doc (= escalated_at + wait_seconds o muc Cao,
--                                  created_at + wait_seconds o muc Khan cap).
--   analysis.detection_raised_at : hitl.nang_muc_phat_hien_luc, khong ai doc (manager_notice van ghi viec nang muc).
--   audit.actor                  : tao_su_co / tu_dong_thuc_thi = he_thong, dong_y / tu_choi = incident.decided_by.
-- Chi can cho DB tao tu ban cu (truoc 2026-12-11); incident.sql / incident_bang_con.sql hien tai khong con 7 cot nay.
--
-- Thu tu:
--   1. Deploy backend khong doc/ghi 7 cot nay (backend cu doc priority / overdue de tinh han duyet, doc limitation
--      de hien khung Gioi han).
--   2. Chay lai incident.sql roi incident_bang_con.sql: ham incident_replace_children / audit_create ban moi khong
--      ghi 7 cot nay (va thu quyen anon / authenticated, them 2 cot cause / auto_actions cho audit).
--   3. Chay incident_gop_detail_vao_audit.sql (gop bang detail vao audit), roi file nay. Ham con ghi cot nao trong
--      7 cot thi dung, khong xoa gi.
--   4. Chay RIENG (mot cau, ngoai giao dich; VACUUM khong chay trong script nhieu cau):
--        VACUUM (FULL) public.incident, public.audit, public.analysis;
--      DROP COLUMN khong tra cho tren dia: du lieu cot da xoa (ca 3 cot jsonb cu) con o bang / TOAST den khi ghi
--      lai bang. Khoa bang vai mili giay voi vai chuc dong.
-- KHONG hoan tac duoc: previous_deadline tinh lai duoc nhu tren, detection_raised_at mat (sao luu truoc neu can).
-- Chay lai van dung (IF EXISTS).

BEGIN;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_proc
               WHERE pronamespace = 'public'::regnamespace AND proname = 'incident_replace_children'
                 AND prosrc ~ '\m(sample_count|limitation|priority|overdue|previous_deadline|detection_raised_at)\M') THEN
        RAISE EXCEPTION 'incident_replace_children con ghi cot sap xoa cua analysis: chay lai incident_bang_con.sql truoc';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_proc
               WHERE pronamespace = 'public'::regnamespace AND proname = 'audit_create'
                 AND prosrc ~ '\mactor\M') THEN
        RAISE EXCEPTION 'audit_create con ghi actor: chay lai incident_bang_con.sql truoc';
    END IF;
END $$;

ALTER TABLE public.analysis
    DROP COLUMN IF EXISTS sample_count,
    DROP COLUMN IF EXISTS limitation,
    DROP COLUMN IF EXISTS priority,
    DROP COLUMN IF EXISTS overdue,
    DROP COLUMN IF EXISTS previous_deadline,
    DROP COLUMN IF EXISTS detection_raised_at;

ALTER TABLE public.audit
    DROP COLUMN IF EXISTS actor;

COMMIT;

NOTIFY pgrst, 'reload schema';
