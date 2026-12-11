-- Bang su co HITL (incident) va audit (audit) ma backend dung tu 2026-12-10. Chay trong Supabase
-- Dashboard -> SQL Editor. Cung noi dung voi bang cu su_co / su_co_audit (su_co.sql, sau khi rut gon va
-- tach cot) nhung ten cot tieng Anh; hai bang cu giu nguyen tren Supabase nhung backend khong doc/ghi nua.
-- Chep du lieu cu sang: incident_chep_tu_su_co.sql.
--
-- 3 bang con evidence, analysis, command (cua incident): incident_bang_con.sql, chay sau file nay. Khong bang nao co
-- cot jsonb: danh sach lenh tu chay la cac cot cua audit (moi lenh mot dong), de xuat / ket qua duyet o command.
-- DB tao truoc 2026-12-11 con cot jsonb danh sach lenh (audit.auto_actions, analysis.suggested_actions /
-- execution_actions): incident_tach_lenh.sql.
--
-- Chi ten COT la tieng Anh: gia tri (cho_phe_duyet, dong_y...) van tieng Viet; API cua backend giu ten tieng Viet (incident_store._row_to_*).
--
-- Backend ghi bang SUPABASE_SERVICE_ROLE_KEY (service role bo qua RLS). KHONG mo policy cho anon va thu moi quyen
-- cua anon / authenticated: publishable key khong doc/ghi duoc hai bang nay.
--
-- Chay lai van an toan (IF NOT EXISTS, revoke); KHONG sua bang da co (DB cu: incident_tach_lenh.sql).

begin;

-- Quyet dinh approve/reject suy ra tu status (da_duyet/tu_choi), khong luu cot rieng.
-- Lenh de xuat va ket qua duyet o bang con command.
create table if not exists public.incident (
    id bigint generated always as identity primary key,
    created_at timestamptz not null default now(),
    -- Vi tri phat sinh: '0' = hanh lang chung, '1'-'4' = can ho (cung ma voi sensor_data_second).
    apartment_id text not null,
    status text not null default 'cho_phe_duyet'
        check (status in ('cho_phe_duyet', 'da_duyet', 'tu_choi')),
    -- Tang moi lan ghi phan tich (bang con); cap nhat / duyet chi ghi khi version con bang gia tri da doc.
    version integer not null default 1,
    -- Muc bo phat hien xac dinh; khong doi vi BQL cham phan hoi (muc uu tien backend tinh khi doc, khong luu).
    severity text check (severity in ('cao', 'khan_cap')),
    -- Han BQL duyet; null = khong con han (da xu ly qua han).
    review_deadline timestamptz,
    decided_at timestamptz,
    decided_by text,
    decision_reason text,
    execution_result text check (execution_result in ('da_thuc_thi', 'bo_qua')),
    execution_reason text
);

-- Moi dong la MOT lenh tu chay o muc Khan cap; la noi DUY NHAT luu phan_tich.hanh_dong_tu_dong (backend doc cac dong
-- theo audit_id, src/services/incident_tables.py LENH_TU_DONG). Cac lenh cung mot lan chay co cung action / cause /
-- executed_at. Tao / duyet / tu choi KHONG ghi audit: da co trong incident (created_at; status, decided_at,
-- decided_by). Ghi cung giao dich voi incident (ham incident_create / incident_update_pending, incident_bang_con.sql).
-- Khong co cot nguoi lam (luon la he thong; DB cu con cot actor: incident_xoa_cot_suy_ra.sql).
create table if not exists public.audit (
    audit_id bigint generated always as identity primary key,
    incident_id bigint not null references public.incident(id) on delete cascade,
    -- tao_su_co: lenh tu chay luc mo su co; tu_dong_thuc_thi: lenh tu chay khi su co dang cho duoc nang muc / them loai.
    action text not null check (action in ('tao_su_co', 'tu_dong_thuc_thi')),
    cause text check (cause in ('nang_muc', 'them_loai_su_co')),  -- nguyen_nhan, chi co o tu_dong_thuc_thi
    action_name text not null,  -- ten_hanh_dong
    result text not null check (result in ('da_thuc_thi', 'bo_qua')),  -- ket_qua
    reason text,  -- ly_do
    executed_at timestamptz not null  -- luc
);

create index if not exists incident_status_id_idx
    on public.incident (status, id desc);

create index if not exists incident_apartment_id_id_idx
    on public.incident (apartment_id, id desc);

create index if not exists incident_decided_at_idx
    on public.incident (decided_at desc);

create index if not exists audit_incident_id_idx
    on public.audit (incident_id, audit_id desc);


alter table public.incident enable row level security;
alter table public.audit enable row level security;
-- Supabase mac dinh cap moi quyen (ca TRUNCATE, khong qua RLS) cho anon / authenticated tren bang moi o public;
-- chi service role dung hai bang nay nen thu lai, de RLS lo tat cung khong mo bang. Chay lai van an toan.
revoke all on table public.incident, public.audit from anon, authenticated;

comment on table public.incident is
    'Sự cố HITL: bằng chứng cảm biến, quyết định duyệt và kết quả thực thi.';
comment on table public.audit is
    'Lệnh tự chạy của sự cố HITL (incident), mỗi lệnh một dòng kèm nguyên nhân; chỉ backend dùng service role được ghi.';

commit;
