-- Bang ho so nguoi dung (users) cho dang nhap bang ten. Chay trong Supabase Dashboard -> SQL Editor.
-- Dung lai tu schema dang chay tren Supabase ngay 2026-12-09, thay cho supabase/migrations/
-- 002_users_auth_link.sql va 003_username_login.sql (da xoa o commit 039233d). Truoc day repo chua
-- tung co lenh tao bang users; 002 chi them cot auth_user_id.
--
-- Dang nhap (backend/src/api/auth.py): ten -> sentineliot_email_for_login_name (chi service role) ->
-- email -> Supabase Auth cap phien -> doc username/role/apartment theo auth_user_id. Quan tri vien gan
-- auth_user_id bang UUID trong Authentication -> Users; anon/authenticated khong them, sua duoc dong.
--
-- Khong co dang ky tu phuc vu (frontend da tat). Trigger sentineliot_register_login_name tren auth.users
-- va ham cung ten (tu 003, ghi vao bang sentineliot_login_names da khong con) da xoa ngay 2026-12-09;
-- DB tao truoc ngay do thi chay users_xoa_trigger_dang_ky.sql.
--
-- Bang KHONG luu mat khau: mat khau nam o Supabase Auth (auth.users, bcrypt). Cot password chu ro
-- cu da xoa ngay 2026-12-09; DB tao truoc ngay do thi chay users_xoa_cot_password.sql.
--
-- Chay lai van an toan (IF NOT EXISTS / OR REPLACE) nhung KHONG sua bang da co.

begin;

create table if not exists public.users (
    id integer generated always as identity primary key,
    username varchar(50) not null unique,
    -- admin: BQL, xem moi can ho; user: cu dan, chi xem can ho cua minh.
    role varchar(20) not null check (role in ('admin', 'user')),
    apartment text,
    auth_user_id uuid references auth.users(id) on delete set null,
    check ((role = 'admin' and apartment is null) or (role = 'user' and apartment is not null))
);

-- Moi tai khoan Auth lien ket toi da mot ho so.
create unique index if not exists users_auth_user_id_unique
    on public.users (auth_user_id) where auth_user_id is not null;

-- RLS bat, khong policy: chi backend dung service role doc/ghi duoc.
alter table public.users enable row level security;
revoke insert, update on table public.users from public, anon, authenticated;


-- Ten dang nhap -> email Auth. Khong phan biet hoa thuong; trung ten o nhieu tai khoan thi tra NULL.
create or replace function public.sentineliot_email_for_login_name(login_name text)
returns text
language sql
stable
security definer
set search_path = ''
as $$
    with identities as (
        select distinct u.auth_user_id
        from public.users as u
        where lower(btrim(u.username::text)) = lower(btrim(login_name))
          and btrim(login_name) <> ''
          and u.auth_user_id is not null
    ),
    matching_account as (
        select i.auth_user_id
        from identities as i
        where (select count(*) from identities) = 1
    )
    select a.email
    from matching_account as m
    join auth.users as a on a.id = m.auth_user_id;
$$;

revoke all on function public.sentineliot_email_for_login_name(text) from public, anon, authenticated;
grant execute on function public.sentineliot_email_for_login_name(text) to service_role;


-- Ho so cua chinh nguoi dang dang nhap. Hien backend/frontend khong goi ham nay.
create or replace function public.sentineliot_my_user_profile()
returns table (username text, role text, apartment text)
language sql
stable
security definer
set search_path = ''
as $$
    select u.username::text, u.role::text, u.apartment::text
    from public.users as u
    where u.auth_user_id = (select auth.uid());
$$;

revoke all on function public.sentineliot_my_user_profile() from public, anon;
grant execute on function public.sentineliot_my_user_profile() to authenticated, service_role;

notify pgrst, 'reload schema';

commit;
