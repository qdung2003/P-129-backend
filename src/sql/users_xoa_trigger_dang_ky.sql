-- Xoa trigger sentineliot_register_login_name (AFTER INSERT tren auth.users) va ham cung ten, con lai tu
-- supabase/migrations/003_username_login.sql. Ham ghi vao bang public.sentineliot_login_names, bang nay
-- da khong con: tao tai khoan Auth co metadata sentineliot_username se loi. Frontend da tat dang ky.
-- Chi can cho DB tao tu ban cu (truoc 2026-12-09); users.sql hien tai khong tao trigger nay.
-- Hoan tac duoc: dinh nghia cu nam trong git (commit 14c9a70, supabase/migrations/003_username_login.sql).
-- Da chay tren Supabase ngay 2026-12-09. Chay lai van dung (DROP ... IF EXISTS).


BEGIN;

DROP TRIGGER IF EXISTS sentineliot_register_login_name ON auth.users;

DROP FUNCTION IF EXISTS public.sentineliot_register_login_name();

COMMIT;
