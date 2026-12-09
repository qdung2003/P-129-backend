-- Cho su_co_audit nhan hanh_dong 'tu_dong_thuc_thi': lenh tu chay o muc Khan cap khi su co dang cho
-- duyet duoc nang muc (Cao -> Khan cap) hoac them loai su co (incident_store.ghi_lenh_tu_dong).
-- Luc mo su co, lenh tu chay van nam trong audit 'tao_su_co' nhu cu.
-- Chi can cho DB tao tu ban cu (truoc 2026-12-09); su_co.sql hien tai da co gia tri nay.
-- Da chay tren Supabase ngay 2026-12-09. Chay lai van dung (DROP ... IF EXISTS).


BEGIN;

ALTER TABLE     public.su_co_audit
DROP CONSTRAINT IF EXISTS su_co_audit_hanh_dong_check;

ALTER TABLE     public.su_co_audit
ADD CONSTRAINT  su_co_audit_hanh_dong_check
CHECK           (hanh_dong IN ('tao_su_co', 'dong_y', 'tu_choi', 'tu_dong_thuc_thi'));

COMMIT;
