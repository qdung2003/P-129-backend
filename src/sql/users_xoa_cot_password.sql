-- Xoa cot password chu ro khoi public.users. Dang nhap khong dung cot nay: mat khau nam o Supabase Auth
-- (auth.users.encrypted_password, bcrypt). Cot chi duoc ghi boi scripts/set_user_password.py --sync-column
-- (da bo), va ghi mat khau dang ro.
-- Chi can cho DB tao tu ban cu (truoc 2026-12-09); users.sql hien tai khong con cot nay.
-- KHONG hoan tac duoc: gia tri trong cot mat han (mat khau dang nhap o Auth khong doi).
-- Da chay tren Supabase ngay 2026-12-09. Chay lai van dung (DROP ... IF EXISTS).


BEGIN;

ALTER TABLE     public.users
DROP COLUMN IF EXISTS password;

COMMIT;
