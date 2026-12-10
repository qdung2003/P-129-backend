-- BANG CU: tu 2026-12-10 backend dung incident / audit (incident.sql); su_co / su_co_audit giu nguyen tren
-- Supabase, backend khong doc/ghi. File nay chi con de tham khao / dung lai DB cu.
--
-- Bang su co HITL (su_co) va audit (su_co_audit). Chay trong Supabase Dashboard -> SQL Editor.
-- Dung lai tu schema dang chay tren Supabase ngay 2026-12-09, thay cho supabase/migrations/001_su_co.sql
-- (da xoa o commit 039233d).
--
-- Backend ghi bang SUPABASE_SERVICE_ROLE_KEY (service role bo qua RLS). KHONG mo policy cho anon:
-- publishable key khong doc/ghi duoc hai bang nay.
--
-- Chay lai van an toan (IF NOT EXISTS) nhung KHONG sua bang da co. DB tao truoc 2026-12-09 thi chay
-- them su_co_audit_tu_dong_thuc_thi.sql de CHECK nhan 'tu_dong_thuc_thi'; DB tao truoc 2026-12-10 thi
-- chay su_co_rut_gon.sql de bo cot de_xuat, quyet_dinh, updated_at, va su_co_tach_cot.sql de tach
-- phien_ban, muc_do, han_duyet_luc khoi phan_tich.

begin;

-- Quyet dinh approve/reject suy ra tu trang_thai (da_duyet/tu_choi), khong luu cot rieng.
-- Lenh de xuat nam trong phan_tich.hanh_dong_de_xuat.
create table if not exists public.su_co (
    id bigint generated always as identity primary key,
    created_at timestamptz not null default now(),
    can_ho text not null,
    trang_thai text not null default 'cho_phe_duyet'
        check (trang_thai in ('cho_phe_duyet', 'da_duyet', 'tu_choi')),
    -- Moi mau: thoi_gian, 4 so do, 8 nhan T1/T2/T3; ma can ho chi o cot can_ho.
    bang_chung jsonb not null default '[]'::jsonb,
    -- Nhan dinh, tu van, lenh, cac moc cua luong duyet (hitl); 3 truong duoi day nam o cot rieng.
    phan_tich jsonb not null default '{}'::jsonb,
    -- Tang moi lan ghi phan_tich; cap nhat / duyet chi ghi khi phien_ban con bang gia tri da doc.
    phien_ban integer not null default 1,
    -- Muc bo phat hien xac dinh; khong doi vi BQL cham phan hoi (muc uu tien o phan_tich.hitl).
    muc_do text check (muc_do in ('cao', 'khan_cap')),
    -- Han BQL duyet; null = khong con han (da xu ly qua han).
    han_duyet_luc timestamptz,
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
    -- du_lieu chi ghi phan khong suy ra tu hanh_dong: tao_su_co = lenh tu chay (neu co), dong_y = lenh
    -- duyet va ket qua, tu_choi = ly do.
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


alter table public.su_co enable row level security;
alter table public.su_co_audit enable row level security;

comment on table public.su_co is
    'Sự cố HITL: bằng chứng cảm biến, quyết định duyệt và kết quả thực thi.';
comment on table public.su_co_audit is
    'Audit trail cho sự cố HITL; chỉ backend dùng service role được ghi.';

commit;
