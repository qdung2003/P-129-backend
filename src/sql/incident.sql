-- Bang su co HITL (incident) va audit (audit) ma backend dung tu 2026-12-10. Chay trong Supabase
-- Dashboard -> SQL Editor. Cung noi dung voi bang cu su_co / su_co_audit (su_co.sql, sau khi rut gon va
-- tach cot) nhung ten cot tieng Anh; hai bang cu giu nguyen tren Supabase nhung backend khong doc/ghi nua.
-- Chep du lieu cu sang: incident_chep_tu_su_co.sql.
--
-- 2 bang con evidence, analysis (cua incident): incident_bang_con.sql, chay sau file nay. details cua audit la 2 cot
-- cause, auto_actions cua audit (them ben duoi; bang detail cu gop vao: incident_gop_detail_vao_audit.sql).
-- DB tao truoc 2026-12-11 con 3 cot jsonb cu cung ten evidence / analysis / details: incident_xoa_cot_jsonb_cu.sql;
-- con dong audit khong co lenh va CHECK action cu: incident_bo_cot_trung.sql.
--
-- Chi ten COT la tieng Anh: gia tri (cho_phe_duyet, dong_y...) van tieng Viet; API cua backend giu ten tieng Viet (incident_store._row_to_*).
--
-- Backend ghi bang SUPABASE_SERVICE_ROLE_KEY (service role bo qua RLS). KHONG mo policy cho anon va thu moi quyen
-- cua anon / authenticated: publishable key khong doc/ghi duoc hai bang nay.
--
-- Chay lai van an toan (IF NOT EXISTS, revoke); voi bang da co chi them 2 cot details cua audit neu thieu.

begin;

-- Quyet dinh approve/reject suy ra tu status (da_duyet/tu_choi), khong luu cot rieng.
-- Lenh de xuat o bang con analysis (cot suggested_actions).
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

-- Moi dong la mot lan lenh tu chay o muc Khan cap; la noi DUY NHAT luu phan_tich.hanh_dong_tu_dong (backend ghep
-- auto_actions cua cac dong theo audit_id). Tao / duyet / tu choi KHONG ghi audit: da co trong incident (created_at;
-- status, decided_at, decided_by). Ghi cung giao dich voi incident (ham incident_create / incident_update_pending,
-- incident_bang_con.sql). DB tao truoc 2026-12-11 con dong dong_y / tu_choi / tao_su_co khong lenh:
-- incident_bo_cot_trung.sql.
-- Khong co cot nguoi lam (luon la he thong; DB cu con cot actor: incident_xoa_cot_suy_ra.sql) va cot thoi gian
-- (gio = luc cua tung lenh trong auto_actions).
create table if not exists public.audit (
    audit_id bigint generated always as identity primary key,
    incident_id bigint not null references public.incident(id) on delete cascade,
    -- tao_su_co: lenh tu chay luc mo su co; tu_dong_thuc_thi: lenh tu chay khi su co dang cho duoc nang muc / them loai.
    action text not null
        check (action in ('tao_su_co', 'tu_dong_thuc_thi'))
);

-- details cua audit (src/services/incident_tables.py CHI_TIET): cause chi co o tu_dong_thuc_thi. Mot cho dinh nghia
-- cho ca DB moi va DB cu (truoc day la bang detail).
alter table public.audit
    add column if not exists cause        text check (cause in ('nang_muc', 'them_loai_su_co')),  -- nguyen_nhan
    add column if not exists auto_actions jsonb not null check (jsonb_typeof(auto_actions) = 'array');  -- hanh_dong_tu_dong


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
    'Lệnh tự chạy của sự cố HITL (incident), mỗi lần chạy một dòng kèm nguyên nhân; chỉ backend dùng service role được ghi.';

commit;
