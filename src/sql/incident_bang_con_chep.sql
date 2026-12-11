-- Chep du lieu cu (cot jsonb incident.evidence, incident.analysis, audit.details) sang 3 bang con cung ten.
-- Chay SAU incident_bang_con.sql. Khong sua / xoa cot jsonb cu (xoa o incident_xoa_cot_jsonb_cu.sql; sau buoc
-- do file nay khong chay duoc nua).
--
-- Chay lai van an toan, chi chep phan chua chep:
--   - evidence: su co chua co dong evidence;
--   - analysis: su co chua co dong analysis (backend moi luon ghi dong nay khi tao su co);
--   - detail: audit chua co dong detail.
-- Chay mot lan truoc khi deploy backend moi, va mot lan sau khi deploy de lay su co backend cu tao trong luc
-- cho. Su co da chep ma backend cu con sua (truoc khi deploy xong) thi ban sua do KHONG duoc chep lai.
--
-- Khoa -> cot: cung bang voi src/services/incident_tables.py (xem incident_bang_con.sql). Khoa khong co cot
-- (vd f3, loai_su_co o cap ngoai cua backend khac) khong chep. Danh sach lenh chep nguyen; khong phai mang thi
-- NULL (code doc NULL nhu khong co khoa).

begin;

insert into public.evidence
       (incident_id, position, recorded_at, temp_c, smoke_ppm, gas_lel, water_cm,
        temp_threshold, temp_speed, smoke_threshold, smoke_speed,
        gas_threshold, gas_speed, water_threshold, water_speed)
select i.id,
       (m.n - 1)::integer,
       (m.mau ->> 'thoi_gian')::timestamptz,
       (m.mau ->> 'nhiet_do')::double precision,
       (m.mau ->> 'khoi')::double precision,
       (m.mau ->> 'gas')::double precision,
       (m.mau ->> 'nuoc')::double precision,
       (m.mau ->> 'nhiet_do_threshold')::numeric::smallint,
       (m.mau ->> 'nhiet_do_speed')::numeric::smallint,
       (m.mau ->> 'khoi_threshold')::numeric::smallint,
       (m.mau ->> 'khoi_speed')::numeric::smallint,
       (m.mau ->> 'gas_threshold')::numeric::smallint,
       (m.mau ->> 'gas_speed')::numeric::smallint,
       (m.mau ->> 'nuoc_threshold')::numeric::smallint,
       (m.mau ->> 'nuoc_speed')::numeric::smallint
from public.incident as i
cross join lateral jsonb_array_elements(
    case when jsonb_typeof(i.evidence) = 'array' then i.evidence else '[]'::jsonb end
) with ordinality as m(mau, n)
where not exists (select 1 from public.evidence as e where e.incident_id = i.id);

-- analysis khong phai object -> {} (moi cot NULL).
insert into public.analysis
       (incident_id, source, summary, base_summary, limitation, sample_count, detection_reason, anomaly,
        priority, wait_seconds, overdue, previous_deadline, escalated_at, detection_raised_at,
        manager_notice, advice_source, advice_severity, incident_types, explanation, resident_guidance,
        extra_guidance, suggested_actions, auto_actions, execution_actions)
select i.id,
       x.a ->> 'nguon',
       x.a ->> 'nhan_dinh',
       x.a ->> 'nhan_dinh_co_ban',
       x.a ->> 'gioi_han',
       (x.a ->> 'so_mau')::numeric::integer,
       x.a ->> 'ly_do_phat_hien',
       x.a ->> 'do_la',
       x.a -> 'hitl' ->> 'muc_uu_tien',
       (x.a -> 'hitl' ->> 'thoi_gian_cho_giay')::numeric::integer,
       (x.a -> 'hitl' ->> 'qua_han_duyet')::boolean,
       (x.a -> 'hitl' ->> 'han_duyet_truoc')::timestamptz,
       (x.a -> 'hitl' ->> 'leo_thang_luc')::timestamptz,
       (x.a -> 'hitl' ->> 'nang_muc_phat_hien_luc')::timestamptz,
       x.a -> 'hitl' ->> 'thong_bao_bql',
       x.a -> 'tu_van' ->> 'nguon',
       x.a -> 'tu_van' ->> 'muc_do',
       case when jsonb_typeof(x.a -> 'tu_van' -> 'loai_su_co') = 'array'
            then array(select jsonb_array_elements_text(x.a -> 'tu_van' -> 'loai_su_co')) end,
       x.a -> 'tu_van' ->> 'giai_thich',
       case when jsonb_typeof(x.a -> 'tu_van' -> 'huong_dan_cu_dan') = 'array'
            then array(select jsonb_array_elements_text(x.a -> 'tu_van' -> 'huong_dan_cu_dan')) end,
       case when jsonb_typeof(x.a -> 'tu_van' -> 'huong_dan_bo_sung') = 'array'
            then array(select jsonb_array_elements_text(x.a -> 'tu_van' -> 'huong_dan_bo_sung')) end,
       case when jsonb_typeof(x.a -> 'hanh_dong_de_xuat') = 'array' then x.a -> 'hanh_dong_de_xuat' end,
       case when jsonb_typeof(x.a -> 'hanh_dong_tu_dong') = 'array' then x.a -> 'hanh_dong_tu_dong' end,
       case when jsonb_typeof(x.a -> 'ket_qua_hanh_dong') = 'array' then x.a -> 'ket_qua_hanh_dong' end
from public.incident as i
cross join lateral (
    select case when jsonb_typeof(i.analysis) = 'object' then i.analysis else '{}'::jsonb end
) as x(a)
where not exists (select 1 from public.analysis as t where t.incident_id = i.id);

insert into public.detail (audit_id, cause, auto_actions)
select a.audit_id,
       a.details ->> 'nguyen_nhan',
       case when jsonb_typeof(a.details -> 'hanh_dong_tu_dong') = 'array' then a.details -> 'hanh_dong_tu_dong' end
from public.audit as a
where (a.details ->> 'nguyen_nhan' is not null or jsonb_typeof(a.details -> 'hanh_dong_tu_dong') = 'array')
  and not exists (select 1 from public.detail as t where t.audit_id = a.audit_id);

commit;
