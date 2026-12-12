-- Tài khoản Postgres CHỈ-ĐỌC cho chatbot: chỉ có SELECT trên đúng 2 bảng cảm biến.
-- Chạy trong Supabase Dashboard -> SQL Editor (bằng tài khoản postgres). Chạy lại nhiều lần vẫn an toàn.
--
-- Vì sao cần: hai bảng đều bật RLS không policy (alter_table.sql). Tài khoản postgres / service_role
-- bỏ qua RLS và có toàn quyền; tài khoản này KHÔNG bỏ qua RLS nên cần policy SELECT riêng bên dưới.
-- Ngoài 2 bảng, tài khoản này không đọc được bảng nào (users, su_co, su_co_audit, incident_second, ...)
-- và không ghi được gì dù code có lỗi.
--
-- SAU KHI CHẠY: đặt mật khẩu (script cố ý không tạo mật khẩu, nên chưa ai đăng nhập được):
--     ALTER ROLE chatbot_ro WITH PASSWORD '<mật khẩu mạnh, tự sinh>';
-- rồi thêm vào backend/.env (và Environment trên Render):
--     CHATBOT_DB_USER=chatbot_ro            # qua Session pooler của Supabase: chatbot_ro.<mã-dự-án>,
--                                           # cùng dạng với DB_USER hiện có (vd postgres.<mã-dự-án>)
--     CHATBOT_DB_PASSWORD=<mật khẩu vừa đặt>

begin;

do $$
begin
    if not exists (select 1 from pg_roles where rolname = 'chatbot_ro') then
        create role chatbot_ro login nosuperuser nocreatedb nocreaterole nobypassrls noinherit connection limit 5;
    end if;
end
$$;

-- Mọi phiên của tài khoản này mặc định chỉ-đọc, có giới hạn thời gian.
alter role chatbot_ro set default_transaction_read_only = on;
alter role chatbot_ro set statement_timeout = '5s';
alter role chatbot_ro set idle_in_transaction_session_timeout = '10s';

-- Gỡ sạch quyền rồi cấp lại đúng cái cần.
revoke all on all tables    in schema public from chatbot_ro;
revoke all on all sequences in schema public from chatbot_ro;
revoke all on all functions in schema public from chatbot_ro;
grant usage on schema public to chatbot_ro;
grant select on public.sensor_data_second, public.sensor_data_minute to chatbot_ro;

-- RLS đang bật: không có policy thì tài khoản này đọc ra 0 dòng.
drop policy if exists chatbot_ro_select on public.sensor_data_second;
create policy chatbot_ro_select on public.sensor_data_second for select to chatbot_ro using (true);

drop policy if exists chatbot_ro_select on public.sensor_data_minute;
create policy chatbot_ro_select on public.sensor_data_minute for select to chatbot_ro using (true);

commit;

-- Kiểm tra (tuỳ chọn) - phải thấy đúng 2 dòng SELECT:
--   select table_name, privilege_type from information_schema.role_table_grants where grantee = 'chatbot_ro';
