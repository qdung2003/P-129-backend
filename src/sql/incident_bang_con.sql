-- 6 bang con cua incident: evidence, analysis, command, incident_type, guidance, detection_reason. Lenh tu chay la cot
-- cua audit (incident.sql). Khong bang nao co cot jsonb hay mang (moi o mot gia tri). Chay trong Supabase Dashboard ->
-- SQL Editor, SAU incident.sql.
--
--   Bang       Dong                                   Nguon trong code (khoa tieng Viet, src/services/incident_tables.py)
--   evidence   moi mau bang chung mot dong            bang_chung
--   analysis   moi su co mot dong                     phan_tich, ke ca phan_tich.hitl va phan_tich.tu_van (tru cac
--                                                     danh sach ben duoi)
--   command    moi lenh de xuat mot dong              phan_tich.hanh_dong_de_xuat + phan_tich.ket_qua_hanh_dong (ket qua
--                                                     duyet cua lenh o cung dong; result NULL = chua duyet)
--   incident_type  moi loai su co mot dong            tu_van.loai_su_co (giu thu tu them vao)
--   guidance   moi cau huong dan mot dong             tu_van.huong_dan_cu_dan (kind resident) + tu_van.huong_dan_bo_sung
--                                                     (kind extra)
--   detection_reason  moi ma ly do mot dong           ly_do_phat_hien (ma noi bang "; "), tach cam bien / quy tac / muc
--   audit      moi lenh tu chay mot dong              phan_tich.hanh_dong_tu_dong (cac dong theo audit_id)
--
-- phan_tich.phien_ban, hitl.muc_do, hitl.han_duyet_luc o cot version, severity, review_deadline cua incident.
-- Khong co dong = danh sach rong. Moi khoa ngoai xoa theo (on delete cascade).
--
-- Mau bang chung la BAN CHEP so do luc mo / gop su co, KHONG tham chieu sensor_data_second / incident_second:
-- hai bang do chi giu 1-2 ngay (function_cron.sql) va duoc ghi theo lo 20 phut, sau luc su co da mo.
--
-- Ghi incident + bang con + dong audit cua lenh tu chay trong MOT giao dich qua cac ham incident_create /
-- incident_update_pending (tao, cap nhat su co dang cho, quyet dinh cua BQL; PostgREST /rpc). Chi service role goi
-- duoc cac ham; RLS bat, khong policy cho anon, anon / authenticated khong co quyen tren bang. DB tao truoc
-- 2026-12-11 con cot jsonb danh sach lenh: chay incident_tach_lenh.sql NGAY sau file nay (ham ban moi ghi cot cua
-- file do). DB con 4 cot danh sach cua analysis (incident_types, resident_guidance, extra_guidance,
-- detection_reason): chay incident_tach_danh_sach.sql NGAY sau file nay.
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

-- Cot NULL = khong co khoa do trong phan_tich. so_mau, gioi_han, hitl.muc_uu_tien, hitl.qua_han_duyet khong luu:
-- backend tinh khi doc (so mau evidence; cau co dinh khi co bang chung; khan_cap khi severity khan_cap hoac co
-- escalated_at; review_deadline NULL). hitl.han_duyet_truoc / hitl.nang_muc_phat_hien_luc da bo (khong ai doc).
-- DB tao truoc 2026-12-11 con cot cua cac khoa nay: incident_xoa_cot_suy_ra.sql. Khong co cot cho tu_van.muc_do
-- (= incident.severity: incident_bo_cot_trung.sql), 3 danh sach lenh (command, audit: incident_tach_lenh.sql), danh
-- sach cua tu_van va ly do phat hien (incident_type, guidance, detection_reason: incident_tach_danh_sach.sql).
create table if not exists public.analysis (
    incident_id         bigint primary key references public.incident(id) on delete cascade,
    source              text,         -- nguon: local | llm | local_du_phong
    summary             text,         -- nhan_dinh
    base_summary        text,         -- nhan_dinh_co_ban: ban local, chi luu khi source = llm (khac thi = summary)
    anomaly             text,         -- do_la: cau do la so voi chinh vi tri, chi BQL thay
    wait_seconds        integer check (wait_seconds > 0),                      -- hitl.thoi_gian_cho_giay
    escalated_at        timestamptz,  -- hitl.leo_thang_luc
    manager_notice      text,         -- hitl.thong_bao_bql
    advice_source       text,         -- tu_van.nguon: template | llm
    explanation         text          -- tu_van.giai_thich (cho BQL)
);

-- Moi lenh de xuat mot dong theo thu tu (position); ket qua duyet cua lenh o cung dong (incident_advice.ket_qua_duyet
-- tao mot ket qua cho moi ten de xuat; ket qua khong khop lenh de xuat nao thanh dong cuoi, reason NULL).
-- result: da_mo_phong chi co o su co cu (truoc khi lenh theo action_policy).
create table if not exists public.command (
    incident_id     bigint      not null references public.incident(id) on delete cascade,
    position        integer     not null check (position >= 0),
    action_name     text        not null,  -- ten_hanh_dong
    reason          text,                  -- ly_do (ly do de xuat)
    result          text check (result in ('da_thuc_thi', 'bo_qua', 'da_mo_phong')),  -- ket_qua; NULL = chua duyet
    result_reason   text,                  -- ly_do cua ket qua
    executed_at     timestamptz,           -- luc
    primary key (incident_id, position)
);

-- tu_van.loai_su_co: moi loai mot dong theo thu tu them vao (incident_advice.them_loai_su_co them loai moi vao cuoi).
create table if not exists public.incident_type (
    incident_id     bigint      not null references public.incident(id) on delete cascade,
    position        integer     not null check (position >= 0),
    type            text        not null check (type in ('fire', 'gas', 'flood')),  -- loai su co
    primary key (incident_id, position)
);

-- tu_van.huong_dan_cu_dan + tu_van.huong_dan_bo_sung: moi cau mot dong, cau cu dan truoc roi cau bo sung (position
-- danh so chung cho ca su co); kind cho biet cau thuoc danh sach nao.
create table if not exists public.guidance (
    incident_id     bigint      not null references public.incident(id) on delete cascade,
    position        integer     not null check (position >= 0),
    kind            text        not null check (kind in ('resident', 'extra')),  -- resident: cu dan; extra: bo sung (LLM)
    content         text        not null,  -- cau huong dan
    primary key (incident_id, position)
);

-- ly_do_phat_hien: moi ma ly do mot dong theo thu tu. Ma "<cot>_t1_<phan_loai>" = rule threshold, "<cot>_t2_<phan_loai>"
-- = speed (level = muc cua dong co phan_loai do trong BANG_T1 / BANG_T2 cua src/agents/tools/rule_threshold.py),
-- "<cot>_giu_muc_mat_dau_do" = hold (giu muc khi mat dau do, level NULL). Backend dung lai ma khi doc
-- (incident_tables.doc_ly_do); ma khong tach duoc thi khong luu.
create table if not exists public.detection_reason (
    incident_id     bigint      not null references public.incident(id) on delete cascade,
    position        integer     not null check (position >= 0),
    sensor          text        not null check (sensor in ('temp', 'smoke', 'gas', 'water')),
    rule            text        not null check (rule in ('threshold', 'speed', 'hold')),
    level           smallint    check (level between 1 and 4),  -- muc 1-4 cua quy tac; NULL o hold
    check ((rule = 'hold') = (level is null)),
    primary key (incident_id, position)
);

alter table public.evidence enable row level security;
alter table public.analysis enable row level security;
alter table public.command enable row level security;
alter table public.incident_type enable row level security;
alter table public.guidance enable row level security;
alter table public.detection_reason enable row level security;
-- Nhu incident.sql: thu moi quyen mac dinh cua anon / authenticated, chi service role dung cac bang nay.
revoke all on table public.evidence, public.analysis, public.command, public.incident_type, public.guidance,
                    public.detection_reason from anon, authenticated;

comment on table public.evidence is 'Sự cố HITL: bằng chứng, mỗi mẫu số đo một dòng (bản chép lúc mở / gộp sự cố).';
comment on table public.analysis is
    'Sự cố HITL: phân tích, chờ duyệt (hitl) và tư vấn; mỗi sự cố một dòng.';
comment on table public.command is
    'Sự cố HITL: lệnh đề xuất chờ BQL duyệt và kết quả duyệt của từng lệnh; mỗi lệnh một dòng.';
comment on table public.incident_type is 'Sự cố HITL: loại sự cố (cháy, gas, ngập nước); mỗi loại một dòng.';
comment on table public.guidance is
    'Sự cố HITL: câu hướng dẫn cư dân (resident) và hướng dẫn bổ sung của LLM (extra); mỗi câu một dòng.';
comment on table public.detection_reason is
    'Sự cố HITL: lý do phát hiện, mỗi mã một dòng (cảm biến, quy tắc threshold / speed / hold, mức).';


-- ============================================================
-- Ham ghi / doc (PostgREST /rpc)
-- ============================================================

-- Ban ghi incident kem bang con, cung dang GET select=<cot>,evidence(*),analysis(*),command(*),incident_type(*),
-- guidance(*),detection_reason(*),audit(*) cua PostgREST: analysis la object hoac null, audit la mang theo audit_id,
-- cac bang con khac la mang theo position.
create or replace function public.incident_full(p_id bigint)
returns jsonb
language sql
stable
set search_path = ''
as $$
    select to_jsonb(i) || jsonb_build_object(
        'evidence', coalesce(
            (select jsonb_agg(to_jsonb(t) order by t.position)
             from public.evidence as t where t.incident_id = i.id), '[]'::jsonb),
        'analysis',
            (select to_jsonb(t) from public.analysis as t where t.incident_id = i.id),
        'command', coalesce(
            (select jsonb_agg(to_jsonb(t) order by t.position)
             from public.command as t where t.incident_id = i.id), '[]'::jsonb),
        'incident_type', coalesce(
            (select jsonb_agg(to_jsonb(t) order by t.position)
             from public.incident_type as t where t.incident_id = i.id), '[]'::jsonb),
        'guidance', coalesce(
            (select jsonb_agg(to_jsonb(t) order by t.position)
             from public.guidance as t where t.incident_id = i.id), '[]'::jsonb),
        'detection_reason', coalesce(
            (select jsonb_agg(to_jsonb(t) order by t.position)
             from public.detection_reason as t where t.incident_id = i.id), '[]'::jsonb),
        'audit', coalesce(
            (select jsonb_agg(to_jsonb(t) order by t.audit_id)
             from public.audit as t where t.incident_id = i.id), '[]'::jsonb))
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
               (incident_id, source, summary, base_summary, anomaly, wait_seconds, escalated_at,
                manager_notice, advice_source, explanation)
        select p_id, r.source, r.summary, r.base_summary, r.anomaly, r.wait_seconds, r.escalated_at,
               r.manager_notice, r.advice_source, r.explanation
        from jsonb_populate_recordset(null::public.analysis, p_children -> 'analysis') as r;
    end if;

    if p_children ? 'command' then
        delete from public.command where incident_id = p_id;
        insert into public.command
               (incident_id, position, action_name, reason, result, result_reason, executed_at)
        select p_id, r.position, r.action_name, r.reason, r.result, r.result_reason, r.executed_at
        from jsonb_populate_recordset(null::public.command, p_children -> 'command') as r;
    end if;

    if p_children ? 'incident_type' then
        delete from public.incident_type where incident_id = p_id;
        insert into public.incident_type (incident_id, position, type)
        select p_id, r.position, r.type
        from jsonb_populate_recordset(null::public.incident_type, p_children -> 'incident_type') as r;
    end if;

    if p_children ? 'guidance' then
        delete from public.guidance where incident_id = p_id;
        insert into public.guidance (incident_id, position, kind, content)
        select p_id, r.position, r.kind, r.content
        from jsonb_populate_recordset(null::public.guidance, p_children -> 'guidance') as r;
    end if;

    if p_children ? 'detection_reason' then
        delete from public.detection_reason where incident_id = p_id;
        insert into public.detection_reason (incident_id, position, sensor, rule, level)
        select p_id, r.position, r.sensor, r.rule, r.level
        from jsonb_populate_recordset(null::public.detection_reason, p_children -> 'detection_reason') as r;
    end if;
end;
$$;

-- Them dong audit cho lenh tu chay (khong thay dong cu), moi lenh mot dong, giu thu tu: p_rows la mang dong, khoa =
-- ten cot (action, cause, action_name, result, reason, executed_at), khong can incident_id. Goi trong cung giao dich
-- voi incident_create / incident_update_pending.
create or replace function public.audit_append(p_id bigint, p_rows jsonb)
returns void
language plpgsql
set search_path = ''
as $$
begin
    insert into public.audit (incident_id, action, cause, action_name, result, reason, executed_at)
    select p_id, r.action, r.cause, r.action_name, r.result, r.reason, r.executed_at
    from jsonb_populate_recordset(null::public.audit, p_rows) with ordinality as r
    order by r.ordinality;
end;
$$;

-- Tao su co cho duyet kem bang con va dong audit tao_su_co (p_children ? 'audit', moi lenh tu chay luc mo mot dong).
-- p_incident: cot apartment_id, status, version, severity, review_deadline (thieu cot thi lay mac dinh / NULL).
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
    if p_children ? 'audit' then
        perform public.audit_append(v_id, p_children -> 'audit');
    end if;
    return public.incident_full(v_id);
end;
$$;

-- Cap nhat su co con cho duyet (luong su co, hoac quyet dinh cua BQL) neu version van bang p_version
-- (optimistic lock; NULL = khong kiem tra, vd tu choi). p_patch: cot nao co khoa thi ghi; p_children: nhu
-- incident_replace_children (NULL = giu moi bang con), khoa 'audit' = dong audit tu_dong_thuc_thi them vao
-- (audit_append). Tra NULL khi su co khong con cho duyet hoac da bi noi khac sua truoc.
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
        if p_children ? 'audit' then
            perform public.audit_append(p_id, p_children -> 'audit');
        end if;
    end if;
    return public.incident_full(p_id);
end;
$$;

revoke execute on function public.incident_full(bigint),
                           public.incident_replace_children(bigint, jsonb),
                           public.audit_append(bigint, jsonb),
                           public.incident_create(jsonb, jsonb),
                           public.incident_update_pending(bigint, integer, jsonb, jsonb)
    from public, anon, authenticated;
grant execute on function public.incident_full(bigint),
                          public.incident_replace_children(bigint, jsonb),
                          public.audit_append(bigint, jsonb),
                          public.incident_create(jsonb, jsonb),
                          public.incident_update_pending(bigint, integer, jsonb, jsonb)
    to service_role;

commit;

-- PostgREST nap lai danh sach bang / ham de /rpc va select nhung bang con thay ngay.
notify pgrst, 'reload schema';
