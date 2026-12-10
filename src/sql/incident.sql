-- Bang su co HITL (incident) va audit (audit) ma backend dung tu 2026-12-10. Chay trong Supabase
-- Dashboard -> SQL Editor. Cung noi dung voi bang cu su_co / su_co_audit (su_co.sql, sau khi rut gon va
-- tach cot) nhung ten cot tieng Anh; hai bang cu giu nguyen tren Supabase nhung backend khong doc/ghi nua.
-- Chep du lieu cu sang: incident_chep_tu_su_co.sql.
--
-- Chi ten COT la tieng Anh: khoa trong jsonb (evidence, analysis, details) va gia tri (cho_phe_duyet,
-- dong_y...) van tieng Viet; API cua backend giu ten tieng Viet (incident_store._row_to_*).
--
-- Backend ghi bang SUPABASE_SERVICE_ROLE_KEY (service role bo qua RLS). KHONG mo policy cho anon:
-- publishable key khong doc/ghi duoc hai bang nay.
--
-- Chay lai van an toan (IF NOT EXISTS) nhung KHONG sua bang da co.

begin;

-- Quyet dinh approve/reject suy ra tu status (da_duyet/tu_choi), khong luu cot rieng.
-- Lenh de xuat nam trong analysis.hanh_dong_de_xuat.
create table if not exists public.incident (
    id bigint generated always as identity primary key,
    created_at timestamptz not null default now(),
    -- Vi tri phat sinh: '0' = hanh lang chung, '1'-'4' = can ho (cung ma voi sensor_data_second).
    apartment_id text not null,
    status text not null default 'cho_phe_duyet'
        check (status in ('cho_phe_duyet', 'da_duyet', 'tu_choi')),
    -- Moi mau: thoi_gian, 4 so do, 8 nhan T1/T2/T3; ma vi tri chi o cot apartment_id.
    evidence jsonb not null default '[]'::jsonb,
    -- Nhan dinh, tu van, lenh, cac moc cua luong duyet (hitl); 3 truong duoi day nam o cot rieng.
    analysis jsonb not null default '{}'::jsonb,
    -- Tang moi lan ghi analysis; cap nhat / duyet chi ghi khi version con bang gia tri da doc.
    version integer not null default 1,
    -- Muc bo phat hien xac dinh; khong doi vi BQL cham phan hoi (muc uu tien o analysis.hitl).
    severity text check (severity in ('cao', 'khan_cap')),
    -- Han BQL duyet; null = khong con han (da xu ly qua han).
    review_deadline timestamptz,
    decided_at timestamptz,
    decided_by text,
    decision_reason text,
    execution_result text check (execution_result in ('da_thuc_thi', 'bo_qua')),
    execution_reason text
);

-- Khong co cot thoi gian: gio cua moi dong lay bang join theo incident_id:
--   tao_su_co         -> incident.created_at
--   dong_y / tu_choi  -> incident.decided_at (moi su co chi duoc quyet dinh mot lan)
--   tu_dong_thuc_thi  -> luc cua tung lenh trong details.hanh_dong_tu_dong
-- Thu tu cac dong cua mot su co: theo audit_id.
create table if not exists public.audit (
    audit_id bigint generated always as identity primary key,
    incident_id bigint not null references public.incident(id) on delete cascade,
    -- tu_dong_thuc_thi: lenh tu chay o muc Khan cap khi su co dang cho duoc nang muc / them loai.
    action text not null
        check (action in ('tao_su_co', 'dong_y', 'tu_choi', 'tu_dong_thuc_thi')),
    actor text,
    -- Khong chep lai du lieu da co trong incident: dong_y / tu_choi = {} (nguoi, luc, ly do, ket qua
    -- tung lenh doc tu incident); tao_su_co = lenh tu chay (neu co); tu_dong_thuc_thi = nguyen_nhan
    -- + lenh tu chay.
    details jsonb not null default '{}'::jsonb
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

comment on table public.incident is
    'Sự cố HITL: bằng chứng cảm biến, quyết định duyệt và kết quả thực thi.';
comment on table public.audit is
    'Audit trail cho sự cố HITL (incident); chỉ backend dùng service role được ghi.';

commit;
