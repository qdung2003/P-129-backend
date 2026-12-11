-- 3. Ham + job pg_cron. Chay sau alter_table.sql (ON CONFLICT cua ham gop phut can khoa chinh
--    pk_sensor_data_minute; ham su co can bang va khoa da tao).


-- ===== So do cam bien =====
-- Moi ngay luc 00:00 gio Viet Nam, theo NGAY TRON (gio Viet Nam). T = 00:00 hom nay:
-- 1. Hom qua [T - 1 ngay, T) khong co so do nao thi bo qua ca lan nay (khong them, khong xoa).
--    Truoc 08/12/2026 dieu kien la "phut 00:00 hom qua khong co so do": may demo khong chay luc nua
--    dem nen dem nao cung bo qua, sensor_data_second khong duoc xoa, sensor_data_minute khong duoc them.
-- 2. THEM vao sensor_data_minute: gop theo phut cua tung vi tri (apartment_id) moi so do co
--    created_at < T ma phut do chua co trong sensor_data_minute (ON CONFLICT theo khoa chinh):
--    moi cam bien: min, max, avg, std, samples = count(cot). Ham gop bo qua NULL (dau do hong),
--    nen dau do hong chi lam giam samples cua cam bien do; ca phut hong -> samples 0, con lai NULL;
--    1 mau -> std NULL;
--    created_at -> minute_created + date_created;
--    received_at muon nhat trong phut -> minute_received + date_received.
-- 3. XOA khoi sensor_data_second so do co created_at < T - 1 ngay: hom qua da them, con giu them 1 ngay.
-- Vi du bat dau ngay 15 luc 10:00: 00:00 ngay 16 them ngay 15 (tu 10:00), chua xoa gi; 00:00 ngay 17
-- them ngay 16 va xoa ngay 15; 00:00 ngay 18 them ngay 17 va xoa ngay 16; ...
-- Ngay 16 khong co so do (demo nghi): 00:00 ngay 17 bo qua; 00:00 ngay 18 them ngay 17, xoa ngay 15 va 16.
-- Ham cu nhan p_now TIMESTAMP: phai DROP, neu khong se co 2 ham cung ten va cron goi bi loi.
DROP FUNCTION IF EXISTS public.sensor_data_gop_phut(TIMESTAMP);

CREATE OR REPLACE FUNCTION public.sensor_data_gop_phut(p_now TIMESTAMPTZ DEFAULT NULL)
RETURNS TEXT
LANGUAGE plpgsql
SET search_path = ''
AS $$
DECLARE
    -- 00:00 hom nay theo gio Viet Nam
    v_t       CONSTANT TIMESTAMPTZ := date_trunc('day', coalesce(p_now, now()) AT TIME ZONE 'Asia/Ho_Chi_Minh')
                                      AT TIME ZONE 'Asia/Ho_Chi_Minh';
    v_hom_qua CONSTANT TIMESTAMPTZ := v_t - INTERVAL '1 day';
    v_them             BIGINT;
    v_xoa              BIGINT;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM public.sensor_data_second
                   WHERE  created_at >= v_hom_qua
                     AND  created_at <  v_t) THEN
        RETURN 'hom qua khong co so do, bo qua lan nay';
    END IF;

    WITH so_do AS (
        SELECT apartment_id, temp_c, smoke_ppm, gas_lel, water_cm, received_at,
               date_trunc('minute', created_at AT TIME ZONE 'Asia/Ho_Chi_Minh') AS phut_tao
        FROM   public.sensor_data_second
        WHERE  created_at < v_t
    ),
    gop AS (
        SELECT apartment_id,
               min(temp_c)                                      AS temp_c_min,
               max(temp_c)                                      AS temp_c_max,
               avg(temp_c)::REAL                                AS temp_c_avg,
               stddev_samp(temp_c)::REAL                        AS temp_c_std,
               count(temp_c)::SMALLINT                          AS temp_c_samples,
               min(smoke_ppm)                                   AS smoke_ppm_min,
               max(smoke_ppm)                                   AS smoke_ppm_max,
               avg(smoke_ppm)::REAL                             AS smoke_ppm_avg,
               stddev_samp(smoke_ppm)::REAL                     AS smoke_ppm_std,
               count(smoke_ppm)::SMALLINT                       AS smoke_ppm_samples,
               min(gas_lel)                                     AS gas_lel_min,
               max(gas_lel)                                     AS gas_lel_max,
               avg(gas_lel)::REAL                               AS gas_lel_avg,
               stddev_samp(gas_lel)::REAL                       AS gas_lel_std,
               count(gas_lel)::SMALLINT                         AS gas_lel_samples,
               min(water_cm)                                    AS water_cm_min,
               max(water_cm)                                    AS water_cm_max,
               avg(water_cm)::REAL                              AS water_cm_avg,
               stddev_samp(water_cm)::REAL                      AS water_cm_std,
               count(water_cm)::SMALLINT                        AS water_cm_samples,
               (EXTRACT(HOUR FROM phut_tao) * 60 + EXTRACT(MINUTE FROM phut_tao))::SMALLINT AS minute_created,
               phut_tao::DATE                                   AS date_created,
               max(received_at) AT TIME ZONE 'Asia/Ho_Chi_Minh' AS luc_nhan
        FROM   so_do
        GROUP  BY apartment_id, phut_tao
    )
    INSERT INTO public.sensor_data_minute
           (apartment_id,
            temp_c_min,    temp_c_max,    temp_c_avg,    temp_c_std,    temp_c_samples,
            smoke_ppm_min, smoke_ppm_max, smoke_ppm_avg, smoke_ppm_std, smoke_ppm_samples,
            gas_lel_min,   gas_lel_max,   gas_lel_avg,   gas_lel_std,   gas_lel_samples,
            water_cm_min,  water_cm_max,  water_cm_avg,  water_cm_std,  water_cm_samples,
            minute_created, date_created, minute_received, date_received)
    SELECT g.apartment_id,
           g.temp_c_min,    g.temp_c_max,    g.temp_c_avg,    g.temp_c_std,    g.temp_c_samples,
           g.smoke_ppm_min, g.smoke_ppm_max, g.smoke_ppm_avg, g.smoke_ppm_std, g.smoke_ppm_samples,
           g.gas_lel_min,   g.gas_lel_max,   g.gas_lel_avg,   g.gas_lel_std,   g.gas_lel_samples,
           g.water_cm_min,  g.water_cm_max,  g.water_cm_avg,  g.water_cm_std,  g.water_cm_samples,
           g.minute_created, g.date_created,
           (EXTRACT(HOUR FROM g.luc_nhan) * 60 + EXTRACT(MINUTE FROM g.luc_nhan))::SMALLINT,
           g.luc_nhan::DATE
    FROM   gop AS g
    ON CONFLICT (apartment_id, date_created, minute_created) DO NOTHING;
    GET DIAGNOSTICS v_them = ROW_COUNT;

    DELETE FROM public.sensor_data_second AS s
    WHERE  s.created_at < v_hom_qua;
    GET DIAGNOSTICS v_xoa = ROW_COUNT;

    RETURN format('them %s dong theo phut (vi tri x phut), xoa %s ban tin theo giay', v_them, v_xoa);
END;
$$;

-- pg_cron chay theo gio UTC. Trung ten job thi cron.schedule thay job cu.
-- Moi ngay 17:00 UTC = 00:00 gio Viet Nam.
SELECT cron.schedule('sensor_data_gop_phut_giu_1_ngay', '0 17 * * *',
                     'SELECT public.sensor_data_gop_phut()');

-- THANG TRON: 17:00 UTC ngay cuoi thang ($) = 00:00 gio Viet Nam ngay 1. Xoa cac dong co
-- date_created truoc ngay 1 cua thang truoc: thang truoc con giu them 1 thang.
-- Vi du bat dau le thang 3: 1/4 khong xoa gi, 1/5 xoa thang 3, 1/6 xoa thang 4; ...
SELECT cron.schedule('sensor_data_minute_giu_30_ngay', '0 17 $ * *',
                     $$DELETE FROM public.sensor_data_minute
                       WHERE date_created < (date_trunc('month', now() AT TIME ZONE 'Asia/Ho_Chi_Minh')
                                             - INTERVAL '1 month')::DATE$$);


-- ===== Su co =====
-- incident_second: moi ngay 00:00 gio Viet Nam xoa cac dong co created_at truoc hom qua (T - 1 ngay), con
-- giu them 1 ngay, giong sensor_data_second (giu 1-2 ngay). Khong co bang theo phut cho su co.
CREATE OR REPLACE FUNCTION public.incident_second_xoa(p_now TIMESTAMPTZ DEFAULT NULL)
RETURNS TEXT
LANGUAGE plpgsql
SET search_path = ''
AS $$
DECLARE
    v_t       CONSTANT TIMESTAMPTZ := date_trunc('day', coalesce(p_now, now()) AT TIME ZONE 'Asia/Ho_Chi_Minh')
                                      AT TIME ZONE 'Asia/Ho_Chi_Minh';
    v_hom_qua CONSTANT TIMESTAMPTZ := v_t - INTERVAL '1 day';
    v_xoa              BIGINT;
BEGIN
    DELETE FROM public.incident_second AS i
    WHERE  i.created_at < v_hom_qua;
    GET DIAGNOSTICS v_xoa = ROW_COUNT;
    RETURN format('xoa %s dong su co theo giay', v_xoa);
END;
$$;

SELECT cron.schedule('incident_second_giu_1_ngay', '0 17 * * *',
                     'SELECT public.incident_second_xoa()');


-- ===== Su co HITL: ham ghi / doc (PostgREST /rpc) =====
-- Ghi incident + bang con + dong audit cua lenh tu chay trong MOT giao dich qua incident_create /
-- incident_update_pending (tao, cap nhat su co dang cho, quyet dinh cua BQL). Chi service role goi duoc cac ham.

-- Ban ghi incident kem bang con, cung dang GET select=<cot>,evidence(*),analysis(*),command(*),incident_type(*),
-- guidance(*),detection_reason(*),audit(*) cua PostgREST: analysis la object hoac NULL, audit la mang theo audit_id,
-- cac bang con khac la mang theo position.
CREATE OR REPLACE FUNCTION public.incident_full(p_id BIGINT)
RETURNS JSONB
LANGUAGE sql
STABLE
SET search_path = ''
AS $$
    SELECT to_jsonb(i) || jsonb_build_object(
        'evidence', coalesce(
            (SELECT jsonb_agg(to_jsonb(t) ORDER BY t.position)
             FROM   public.evidence AS t WHERE t.incident_id = i.id), '[]'::JSONB),
        'analysis',
            (SELECT to_jsonb(t) FROM public.analysis AS t WHERE t.incident_id = i.id),
        'command', coalesce(
            (SELECT jsonb_agg(to_jsonb(t) ORDER BY t.position)
             FROM   public.command AS t WHERE t.incident_id = i.id), '[]'::JSONB),
        'incident_type', coalesce(
            (SELECT jsonb_agg(to_jsonb(t) ORDER BY t.position)
             FROM   public.incident_type AS t WHERE t.incident_id = i.id), '[]'::JSONB),
        'guidance', coalesce(
            (SELECT jsonb_agg(to_jsonb(t) ORDER BY t.position)
             FROM   public.guidance AS t WHERE t.incident_id = i.id), '[]'::JSONB),
        'detection_reason', coalesce(
            (SELECT jsonb_agg(to_jsonb(t) ORDER BY t.position)
             FROM   public.detection_reason AS t WHERE t.incident_id = i.id), '[]'::JSONB),
        'audit', coalesce(
            (SELECT jsonb_agg(to_jsonb(t) ORDER BY t.audit_id)
             FROM   public.audit AS t WHERE t.incident_id = i.id), '[]'::JSONB))
    FROM   public.incident AS i
    WHERE  i.id = p_id;
$$;

-- Thay toan bo dong cua bang con co khoa trong p_children (khoa = ten bang, gia tri = mang dong, khoa = ten cot,
-- khong can incident_id; analysis la mang 1 dong). Bang khong co khoa thi giu nguyen.
CREATE OR REPLACE FUNCTION public.incident_replace_children(p_id BIGINT, p_children JSONB)
RETURNS VOID
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    IF p_children ? 'evidence' THEN
        DELETE FROM public.evidence WHERE incident_id = p_id;
        INSERT INTO public.evidence
               (incident_id, position, recorded_at, temp_c, smoke_ppm, gas_lel, water_cm,
                temp_threshold, temp_speed, smoke_threshold, smoke_speed,
                gas_threshold, gas_speed, water_threshold, water_speed)
        SELECT p_id, r.position, r.recorded_at, r.temp_c, r.smoke_ppm, r.gas_lel, r.water_cm,
               r.temp_threshold, r.temp_speed, r.smoke_threshold, r.smoke_speed,
               r.gas_threshold, r.gas_speed, r.water_threshold, r.water_speed
        FROM   jsonb_populate_recordset(NULL::public.evidence, p_children -> 'evidence') AS r;
    END IF;

    IF p_children ? 'analysis' THEN
        DELETE FROM public.analysis WHERE incident_id = p_id;
        INSERT INTO public.analysis
               (incident_id, source, summary, base_summary, anomaly, wait_seconds, escalated_at,
                manager_notice, advice_source, explanation)
        SELECT p_id, r.source, r.summary, r.base_summary, r.anomaly, r.wait_seconds, r.escalated_at,
               r.manager_notice, r.advice_source, r.explanation
        FROM   jsonb_populate_recordset(NULL::public.analysis, p_children -> 'analysis') AS r;
    END IF;

    IF p_children ? 'command' THEN
        DELETE FROM public.command WHERE incident_id = p_id;
        INSERT INTO public.command
               (incident_id, position, action_name, reason, result, result_reason, executed_at)
        SELECT p_id, r.position, r.action_name, r.reason, r.result, r.result_reason, r.executed_at
        FROM   jsonb_populate_recordset(NULL::public.command, p_children -> 'command') AS r;
    END IF;

    IF p_children ? 'incident_type' THEN
        DELETE FROM public.incident_type WHERE incident_id = p_id;
        INSERT INTO public.incident_type (incident_id, position, type)
        SELECT p_id, r.position, r.type
        FROM   jsonb_populate_recordset(NULL::public.incident_type, p_children -> 'incident_type') AS r;
    END IF;

    IF p_children ? 'guidance' THEN
        DELETE FROM public.guidance WHERE incident_id = p_id;
        INSERT INTO public.guidance (incident_id, position, kind, content)
        SELECT p_id, r.position, r.kind, r.content
        FROM   jsonb_populate_recordset(NULL::public.guidance, p_children -> 'guidance') AS r;
    END IF;

    IF p_children ? 'detection_reason' THEN
        DELETE FROM public.detection_reason WHERE incident_id = p_id;
        INSERT INTO public.detection_reason (incident_id, position, sensor, rule, level)
        SELECT p_id, r.position, r.sensor, r.rule, r.level
        FROM   jsonb_populate_recordset(NULL::public.detection_reason, p_children -> 'detection_reason') AS r;
    END IF;
END;
$$;

-- Them dong audit cho lenh tu chay (khong thay dong cu), moi lenh mot dong, giu thu tu: p_rows la mang dong, khoa =
-- ten cot (action, cause, action_name, result, reason, executed_at), khong can incident_id. Goi trong cung giao dich
-- voi incident_create / incident_update_pending.
CREATE OR REPLACE FUNCTION public.audit_append(p_id BIGINT, p_rows JSONB)
RETURNS VOID
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    INSERT INTO public.audit (incident_id, action, cause, action_name, result, reason, executed_at)
    SELECT p_id, r.action, r.cause, r.action_name, r.result, r.reason, r.executed_at
    FROM   jsonb_populate_recordset(NULL::public.audit, p_rows) WITH ORDINALITY AS r
    ORDER  BY r.ordinality;
END;
$$;

-- Tao su co cho duyet kem bang con va dong audit tao_su_co (p_children ? 'audit', moi lenh tu chay luc mo mot dong).
-- p_incident: cot apartment_id, status, version, severity, review_deadline (thieu cot thi lay mac dinh / NULL).
CREATE OR REPLACE FUNCTION public.incident_create(p_incident JSONB, p_children JSONB)
RETURNS JSONB
LANGUAGE plpgsql
SET search_path = ''
AS $$
DECLARE
    v_id BIGINT;
BEGIN
    INSERT INTO public.incident (apartment_id, status, version, severity, review_deadline)
    VALUES (p_incident ->> 'apartment_id',
            coalesce(p_incident ->> 'status', 'cho_phe_duyet'),
            coalesce((p_incident ->> 'version')::INTEGER, 1),
            p_incident ->> 'severity',
            (p_incident ->> 'review_deadline')::TIMESTAMPTZ)
    RETURNING id INTO v_id;
    PERFORM public.incident_replace_children(v_id, coalesce(p_children, '{}'::JSONB));
    IF p_children ? 'audit' THEN
        PERFORM public.audit_append(v_id, p_children -> 'audit');
    END IF;
    RETURN public.incident_full(v_id);
END;
$$;

-- Cap nhat su co con cho duyet (luong su co, hoac quyet dinh cua BQL) neu version van bang p_version
-- (optimistic lock; NULL = khong kiem tra, vd tu choi). p_patch: cot nao co khoa thi ghi; p_children: nhu
-- incident_replace_children (NULL = giu moi bang con), khoa 'audit' = dong audit tu_dong_thuc_thi them vao
-- (audit_append). Tra NULL khi su co khong con cho duyet hoac da bi noi khac sua truoc.
CREATE OR REPLACE FUNCTION public.incident_update_pending(
    p_id BIGINT, p_version INTEGER, p_patch JSONB, p_children JSONB DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    UPDATE public.incident AS i
    SET    status           = CASE WHEN p_patch ? 'status' THEN p_patch ->> 'status' ELSE i.status END,
           version          = CASE WHEN p_patch ? 'version' THEN (p_patch ->> 'version')::INTEGER ELSE i.version END,
           severity         = CASE WHEN p_patch ? 'severity' THEN p_patch ->> 'severity' ELSE i.severity END,
           review_deadline  = CASE WHEN p_patch ? 'review_deadline'
                                   THEN (p_patch ->> 'review_deadline')::TIMESTAMPTZ ELSE i.review_deadline END,
           decided_at       = CASE WHEN p_patch ? 'decided_at'
                                   THEN (p_patch ->> 'decided_at')::TIMESTAMPTZ ELSE i.decided_at END,
           decided_by       = CASE WHEN p_patch ? 'decided_by' THEN p_patch ->> 'decided_by' ELSE i.decided_by END,
           decision_reason  = CASE WHEN p_patch ? 'decision_reason'
                                   THEN p_patch ->> 'decision_reason' ELSE i.decision_reason END,
           execution_result = CASE WHEN p_patch ? 'execution_result'
                                   THEN p_patch ->> 'execution_result' ELSE i.execution_result END,
           execution_reason = CASE WHEN p_patch ? 'execution_reason'
                                   THEN p_patch ->> 'execution_reason' ELSE i.execution_reason END
    WHERE  i.id = p_id
      AND  i.status = 'cho_phe_duyet'
      AND  (p_version IS NULL OR i.version = p_version);
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    IF p_children IS NOT NULL THEN
        PERFORM public.incident_replace_children(p_id, p_children);
        IF p_children ? 'audit' THEN
            PERFORM public.audit_append(p_id, p_children -> 'audit');
        END IF;
    END IF;
    RETURN public.incident_full(p_id);
END;
$$;

REVOKE EXECUTE ON FUNCTION public.incident_full(BIGINT),
                           public.incident_replace_children(BIGINT, JSONB),
                           public.audit_append(BIGINT, JSONB),
                           public.incident_create(JSONB, JSONB),
                           public.incident_update_pending(BIGINT, INTEGER, JSONB, JSONB)
FROM   PUBLIC, anon, authenticated;
GRANT  EXECUTE ON FUNCTION public.incident_full(BIGINT),
                           public.incident_replace_children(BIGINT, JSONB),
                           public.audit_append(BIGINT, JSONB),
                           public.incident_create(JSONB, JSONB),
                           public.incident_update_pending(BIGINT, INTEGER, JSONB, JSONB)
TO     service_role;


-- ===== Nguoi dung =====
-- Ten dang nhap -> email Auth. Khong phan biet hoa thuong; trung ten o nhieu tai khoan thi tra NULL.
CREATE OR REPLACE FUNCTION public.sentineliot_email_for_login_name(login_name TEXT)
RETURNS TEXT
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    WITH identities AS (
        SELECT DISTINCT u.auth_user_id
        FROM   public.users AS u
        WHERE  lower(btrim(u.username::TEXT)) = lower(btrim(login_name))
          AND  btrim(login_name) <> ''
          AND  u.auth_user_id IS NOT NULL
    ),
    matching_account AS (
        SELECT i.auth_user_id
        FROM   identities AS i
        WHERE  (SELECT count(*) FROM identities) = 1
    )
    SELECT a.email
    FROM   matching_account AS m
    JOIN   auth.users AS a ON a.id = m.auth_user_id;
$$;

REVOKE ALL     ON FUNCTION public.sentineliot_email_for_login_name(TEXT) FROM PUBLIC, anon, authenticated;
GRANT  EXECUTE ON FUNCTION public.sentineliot_email_for_login_name(TEXT) TO   service_role;

-- Ho so cua chinh nguoi dang dang nhap. Hien backend/frontend khong goi ham nay.
CREATE OR REPLACE FUNCTION public.sentineliot_my_user_profile()
RETURNS TABLE (username TEXT, role TEXT, apartment TEXT)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT u.username::TEXT, u.role::TEXT, u.apartment::TEXT
    FROM   public.users AS u
    WHERE  u.auth_user_id = (SELECT auth.uid());
$$;

REVOKE ALL     ON FUNCTION public.sentineliot_my_user_profile() FROM PUBLIC, anon;
GRANT  EXECUTE ON FUNCTION public.sentineliot_my_user_profile() TO   authenticated, service_role;


-- PostgREST nap lai danh sach bang / ham de /rpc va select bang con thay ngay.
NOTIFY pgrst, 'reload schema';
