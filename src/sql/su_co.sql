-- Bang su co HITL (su_co) va audit (su_co_audit). Chay trong Supabase Dashboard -> SQL Editor.
-- Dung lai tu schema dang chay tren Supabase ngay 2026-12-09, thay cho supabase/migrations/001_su_co.sql
-- (da xoa o commit 039233d).
--
-- Backend ghi bang SUPABASE_SERVICE_ROLE_KEY (service role bo qua RLS). KHONG mo policy cho anon:
-- publishable key khong doc/ghi duoc hai bang nay.
--
-- Chay lai van an toan (IF NOT EXISTS / OR REPLACE) nhung KHONG sua bang da co. DB tao truoc
-- 2026-12-09 thi chay them su_co_audit_tu_dong_thuc_thi.sql de CHECK nhan 'tu_dong_thuc_thi'.

begin;

create table if not exists public.su_co (
    id bigint generated always as identity primary key,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    can_ho text not null,
    trang_thai text not null default 'cho_phe_duyet'
        check (trang_thai in ('cho_phe_duyet', 'da_duyet', 'tu_choi')),
    bang_chung jsonb not null default '[]'::jsonb,
    phan_tich jsonb not null default '{}'::jsonb,
    -- Ten cac lenh de xuat, cach nhau dau phay (chi de doc bang SQL); su co cu: 'kich_chuong_mo_phong'.
    de_xuat text not null default 'kich_chuong_mo_phong',
    quyet_dinh text check (quyet_dinh in ('approve', 'reject')),
    quyet_dinh_luc timestamptz,
    quyet_dinh_boi text,
    ly_do_quyet_dinh text,
    ket_qua_thuc_thi text check (ket_qua_thuc_thi in ('da_thuc_thi', 'bo_qua')),
    ly_do_thuc_thi text
);

create table if not exists public.su_co_audit (
    id bigint generated always as identity primary key,
    su_co_id bigint not null references public.su_co(id) on delete cascade,
    -- tu_dong_thuc_thi: lenh tu chay o muc Khan cap khi su co dang cho duoc nang muc / them loai.
    hanh_dong text not null
        check (hanh_dong in ('tao_su_co', 'dong_y', 'tu_choi', 'tu_dong_thuc_thi')),
    nguoi_thuc_hien text,
    du_lieu jsonb not null default '{}'::jsonb,
    created_at timestamptz not null default now()
);


create index if not exists su_co_trang_thai_id_idx
    on public.su_co (trang_thai, id desc);

create index if not exists su_co_can_ho_id_idx
    on public.su_co (can_ho, id desc);

create index if not exists su_co_quyet_dinh_luc_idx
    on public.su_co (quyet_dinh_luc desc);

create index if not exists su_co_audit_su_co_id_idx
    on public.su_co_audit (su_co_id, id desc);


create or replace function public.set_su_co_updated_at()
returns trigger
language plpgsql
as $$
begin
    new.updated_at = now();
    return new;
end;
$$;

drop trigger if exists su_co_set_updated_at on public.su_co;
create trigger su_co_set_updated_at
    before update on public.su_co
    for each row
    execute function public.set_su_co_updated_at();


alter table public.su_co enable row level security;
alter table public.su_co_audit enable row level security;

comment on table public.su_co is
    'Sự cố HITL: bằng chứng cảm biến, quyết định duyệt và kết quả thực thi.';
comment on table public.su_co_audit is
    'Audit trail cho sự cố HITL; chỉ backend dùng service role được ghi.';

commit;
