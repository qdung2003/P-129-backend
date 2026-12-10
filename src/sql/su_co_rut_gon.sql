-- Rut gon su_co cho DB tao truoc 2026-12-10 (su_co.sql hien tai da khong co cac cot nay):
--   quyet_dinh  : trung trang_thai (approve = da_duyet, reject = tu_choi), backend suy ra khi doc.
--   de_xuat     : ban chep ten lenh tu phan_tich.hanh_dong_de_xuat, khong code nao doc.
--   updated_at  : khong code nao doc; bo ca trigger va ham cap nhat no.
-- CHAY SAU KHI backend moi da deploy: backend cu con ghi 3 cot nay, bo cot truoc thi Supabase tu choi
-- lenh tao / duyet su co. Chay lai van dung (IF EXISTS). Khong sua du lieu cu cua bang_chung va su_co_audit.

BEGIN;

DROP TRIGGER  IF EXISTS su_co_set_updated_at ON public.su_co;
DROP FUNCTION IF EXISTS public.set_su_co_updated_at();

ALTER TABLE public.su_co
    DROP COLUMN IF EXISTS quyet_dinh,
    DROP COLUMN IF EXISTS de_xuat,
    DROP COLUMN IF EXISTS updated_at;

COMMIT;
