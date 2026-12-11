-- 3 bang con thay 3 cot jsonb cung ten: evidence (incident.evidence), analysis (incident.analysis), detail
-- (audit.details). Chay trong Supabase Dashboard -> SQL Editor, SAU incident.sql. Chep du lieu cu sang:
-- incident_bang_con_chep.sql.
--
--   Bang       Dong                                   Nguon trong code (khoa tieng Viet, src/services/incident_tables.py)
--   evidence   moi mau bang chung mot dong            bang_chung
--   analysis   moi su co mot dong                     phan_tich, ke ca phan_tich.hitl va phan_tich.tu_van
--   detail     moi audit toi da mot dong              details cua audit (nguyen_nhan, hanh_dong_tu_dong)
--
-- phan_tich.phien_ban, hitl.muc_do, hitl.han_duyet_luc o cot version, severity, review_deadline cua incident.
-- 3 danh sach lenh cua phan_tich va details.hanh_dong_tu_dong la cot jsonb luu nguyen danh sach; NULL = khong
-- co khoa (su co cu, code suy ra de xuat / ket qua). Moi khoa ngoai xoa theo (on delete cascade).
--
-- Mau bang chung la BAN CHEP so do luc mo / gop su co, KHONG tham chieu sensor_data_second / incident_second:
-- hai bang do chi giu 1-2 ngay (function_cron.sql) va duoc ghi theo lo 20 phut, sau luc su co da mo.
--
-- Ghi incident + bang con trong MOT giao dich qua cac ham incident_create / incident_update_pending (tao, cap
-- nhat su co dang cho, quyet dinh cua BQL) va audit_create (PostgREST /rpc). Chi service role goi duoc cac ham;
-- RLS bat, khong policy cho anon. Cot jsonb cu da xoa ngay 2026-12-11 (incident_xoa_cot_jsonb_cu.sql).
--
-- Chay lai van an toan: bang IF NOT EXISTS (KHONG sua bang da co), ham CREATE OR REPLACE.

begin;

create table if not exists public.evidence (
    incident_id     bigint           not null references public.incident(id) on delete cascade,
    position        integer          not null check (position >= 0),
    recorded_at     timestamptz      not null,  -- thoi_gian
    temp_c          double precision          , -- nhiet_do; NULL = cam bien loi
    smoke_ppm       double precision          , -- khoi
    gas_lel         double precision          , -- gas
    water_cm        double precision          , -- nuoc
    -- Nhan 0-4 cua dung thoi diem (incident_second); NULL = cam bien loi hoac mau cu chua co nhan.
    temp_threshold  smallint check (temp_threshold  between 0 and 4),
    temp_speed      smallint check (temp_speed      between 0 and 4),
    smoke_threshold smallint check (smoke_threshold between 0 and 4),
    smoke_speed     smallint check (smoke_speed     between 0 and 4),
    gas_threshold   smallint check (gas_threshold   between 0 and 4),
    gas_speed       smallint check (gas_speed       between 0 and 4),
    water_threshold smallint check (water_threshold between 0 and 4),
    water_speed     smallint check (water_speed     between 0 and 4),
    primary key (incident_id, position)
);

-- Cot NULL = khong co khoa do trong phan_tich.
create table if not exists public.analysis (
    incident_id         bigint primary key references public.incident(id) on delete cascade,
    source              text,         -- nguon: local | llm | local_du_phong
    summary             text,         -- nhan_dinh
    base_summary        text,         -- nhan_dinh_co_ban: ban local, cu dan chi xem ban nay
    limitation          text,         -- gioi_han
    sample_count        integer check (sample_count >= 0),                     -- so_mau
    detection_reason    text,         -- ly_do_phat_hien
    anomaly             text,         -- do_la: cau do la so voi chinh vi tri, chi BQL thay
    priority            text check (priority in ('cao', 'khan_cap')),          -- hitl.muc_uu_tien
    wait_seconds        integer check (wait_seconds > 0),                      -- hitl.thoi_gian_cho_giay
    overdue             boolean,      -- hitl.qua_han_duyet
    previous_deadline   timestamptz,  -- hitl.han_duyet_truoc
    escalated_at        timestamptz,  -- hitl.leo_thang_luc
    detection_raised_at timestamptz,  -- hitl.nang_muc_phat_hien_luc
    manager_notice      text,         -- hitl.thong_bao_bql
    advice_source       text,         -- tu_van.nguon: template | llm
    advice_severity     text check (advice_severity in ('cao', 'khan_cap')),  -- tu_van.muc_do
    incident_types      text[],       -- tu_van.loai_su_co: fire | gas | flood
    explanation         text,         -- tu_van.giai_thich (cho BQL)
    resident_guidance   text[],       -- tu_van.huong_dan_cu_dan
    extra_guidance      text[],       -- tu_van.huong_dan_bo_sung (LLM)
    suggested_actions   jsonb check (jsonb_typeof(suggested_actions) = 'array'),  -- hanh_dong_de_xuat
    auto_actions        jsonb check (jsonb_typeof(auto_actions) = 'array'),       -- hanh_dong_tu_dong
    execution_actions   jsonb check (jsonb_typeof(execution_actions) = 'array')   -- ket_qua_hanh_dong
);

-- Chi co dong khi audit co nguyen nhan / lenh tu chay (tao_su_co neu co lenh, tu_dong_thuc_thi). luc cua tung
-- lenh = gio cua dong tu_dong_thuc_thi (audit khong co cot thoi gian).
create table if not exists public.detail (
    audit_id     bigint primary key references public.audit(audit_id) on delete cascade,
    cause        text check (cause in ('nang_muc', 'them_loai_su_co')),  -- nguyen_nhan
    auto_actions jsonb check (jsonb_typeof(auto_actions) = 'array')      -- hanh_dong_tu_dong
);

alter table public.evidence enable row level security;
alter table public.analysis enable row level security;
alter table public.detail   enable row level security;

comment on table public.evidence is 'Sự cố HITL: bằng chứng, mỗi mẫu số đo một dòng (bản chép lúc mở / gộp sự cố).';
comment on table public.analysis is
    'Sự cố HITL: phân tích, chờ duyệt (hitl), tư vấn và các danh sách lệnh; mỗi sự cố một dòng.';
comment on table public.detail is 'Audit: nguyên nhân và lệnh tự chạy ghi kèm một dòng audit.';


-- ============================================================
-- Ham ghi / doc (PostgREST /rpc)
-- ============================================================

-- Ban ghi incident kem bang con, cung dang GET select=<cot>,evidence(*),analysis(*) cua PostgREST: evidence la
-- mang theo position, analysis la object hoac null (bo cot jsonb cu).
create or replace function public.incident_full(p_id bigint)
returns jsonb
language sql
stable
set search_path = ''
as $$
    select (to_jsonb(i) - 'evidence' - 'analysis') || jsonb_build_object(
        'evidence', coalesce(
            (select jsonb_agg(to_jsonb(t) order by t.position)
             from public.evidence as t where t.incident_id = i.id), '[]'::jsonb),
        'analysis',
            (select to_jsonb(t) from public.analysis as t where t.incident_id = i.id))
    from public.incident as i
    where i.id = p_id;
$$;

-- Thay toan bo dong cua bang con co khoa trong p_children (khoa = ten bang, gia tri = mang dong, khoa = ten cot,
-- khong can incident_id; analysis la mang 1 dong). Bang khong co khoa thi giu nguyen.
create or replace function public.incident_replace_children(p_id bigint, p_children jsonb)
returns void
language plpgsql
set search_path = ''
as $$
begin
    if p_children ? 'evidence' then
        delete from public.evidence where incident_id = p_id;
        insert into public.evidence
               (incident_id, position, recorded_at, temp_c, smoke_ppm, gas_lel, water_cm,
                temp_threshold, temp_speed, smoke_threshold, smoke_speed,
                gas_threshold, gas_speed, water_threshold, water_speed)
        select p_id, r.position, r.recorded_at, r.temp_c, r.smoke_ppm, r.gas_lel, r.water_cm,
               r.temp_threshold, r.temp_speed, r.smoke_threshold, r.smoke_speed,
               r.gas_threshold, r.gas_speed, r.water_threshold, r.water_speed
        from jsonb_populate_recordset(null::public.evidence, p_children -> 'evidence') as r;
    end if;

    if p_children ? 'analysis' then
        delete from public.analysis where incident_id = p_id;
        insert into public.analysis
               (incident_id, source, summary, base_summary, limitation, sample_count, detection_reason, anomaly,
                priority, wait_seconds, overdue, previous_deadline, escalated_at, detection_raised_at,
                manager_notice, advice_source, advice_severity, incident_types, explanation, resident_guidance,
                extra_guidance, suggested_actions, auto_actions, execution_actions)
        select p_id, r.source, r.summary, r.base_summary, r.limitation, r.sample_count, r.detection_reason,
               r.anomaly, r.priority, r.wait_seconds, r.overdue, r.previous_deadline, r.escalated_at,
               r.detection_raised_at, r.manager_notice, r.advice_source, r.advice_severity, r.incident_types,
               r.explanation, r.resident_guidance, r.extra_guidance, r.suggested_actions, r.auto_actions,
               r.execution_actions
        from jsonb_populate_recordset(null::public.analysis, p_children -> 'analysis') as r;
    end if;
end;
$$;

-- Tao su co cho duyet kem bang con. p_incident: cot apartment_id, status, version, severity, review_deadline
-- (thieu cot thi lay mac dinh / NULL).
create or replace function public.incident_create(p_incident jsonb, p_children jsonb)
returns jsonb
language plpgsql
set search_path = ''
as $$
declare
    v_id bigint;
begin
    insert into public.incident (apartment_id, status, version, severity, review_deadline)
    values (p_incident ->> 'apartment_id',
            coalesce(p_incident ->> 'status', 'cho_phe_duyet'),
            coalesce((p_incident ->> 'version')::integer, 1),
            p_incident ->> 'severity',
            (p_incident ->> 'review_deadline')::timestamptz)
    returning id into v_id;
    perform public.incident_replace_children(v_id, coalesce(p_children, '{}'::jsonb));
    return public.incident_full(v_id);
end;
$$;

-- Cap nhat su co con cho duyet (luong su co, hoac quyet dinh cua BQL) neu version van bang p_version
-- (optimistic lock; NULL = khong kiem tra, vd tu choi). p_patch: cot nao co khoa thi ghi; p_children: nhu
-- incident_replace_children (NULL = giu moi bang con). Tra NULL khi su co khong con cho duyet hoac da bi noi
-- khac sua truoc.
create or replace function public.incident_update_pending(
    p_id bigint, p_version integer, p_patch jsonb, p_children jsonb default null
)
returns jsonb
language plpgsql
set search_path = ''
as $$
begin
    update public.incident as i
    set status           = case when p_patch ? 'status' then p_patch ->> 'status' else i.status end,
        version          = case when p_patch ? 'version' then (p_patch ->> 'version')::integer else i.version end,
        severity         = case when p_patch ? 'severity' then p_patch ->> 'severity' else i.severity end,
        review_deadline  = case when p_patch ? 'review_deadline'
                                then (p_patch ->> 'review_deadline')::timestamptz else i.review_deadline end,
        decided_at       = case when p_patch ? 'decided_at'
                                then (p_patch ->> 'decided_at')::timestamptz else i.decided_at end,
        decided_by       = case when p_patch ? 'decided_by' then p_patch ->> 'decided_by' else i.decided_by end,
        decision_reason  = case when p_patch ? 'decision_reason'
                                then p_patch ->> 'decision_reason' else i.decision_reason end,
        execution_result = case when p_patch ? 'execution_result'
                                then p_patch ->> 'execution_result' else i.execution_result end,
        execution_reason = case when p_patch ? 'execution_reason'
                                then p_patch ->> 'execution_reason' else i.execution_reason end
    where i.id = p_id
      and i.status = 'cho_phe_duyet'
      and (p_version is null or i.version = p_version);
    if not found then
        return null;
    end if;
    if p_children is not null then
        perform public.incident_replace_children(p_id, p_children);
    end if;
    return public.incident_full(p_id);
end;
$$;

-- Mot dong audit kem dong detail. p_audit: incident_id, action, actor; p_detail: cot cause, auto_actions (khong
-- can audit_id; NULL = khong co dong detail). Tra audit_id.
create or replace function public.audit_create(p_audit jsonb, p_detail jsonb default null)
returns bigint
language plpgsql
set search_path = ''
as $$
declare
    v_id bigint;
begin
    insert into public.audit (incident_id, action, actor)
    values ((p_audit ->> 'incident_id')::bigint, p_audit ->> 'action', p_audit ->> 'actor')
    returning audit_id into v_id;
    if jsonb_typeof(p_detail) = 'object' then
        insert into public.detail (audit_id, cause, auto_actions)
        select v_id, r.cause, r.auto_actions
        from jsonb_populate_record(null::public.detail, p_detail) as r;
    end if;
    return v_id;
end;
$$;

revoke execute on function public.incident_full(bigint),
                           public.incident_replace_children(bigint, jsonb),
                           public.incident_create(jsonb, jsonb),
                           public.incident_update_pending(bigint, integer, jsonb, jsonb),
                           public.audit_create(jsonb, jsonb)
    from public, anon, authenticated;
grant execute on function public.incident_full(bigint),
                          public.incident_replace_children(bigint, jsonb),
                          public.incident_create(jsonb, jsonb),
                          public.incident_update_pending(bigint, integer, jsonb, jsonb),
                          public.audit_create(jsonb, jsonb)
    to service_role;

commit;

-- PostgREST nap lai danh sach bang / ham de /rpc va select nhung bang con thay ngay.
notify pgrst, 'reload schema';
