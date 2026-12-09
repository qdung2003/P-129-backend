-- 4. Ham gop theo phut + job pg_cron. Chay sau alter_table.sql (ON CONFLICT can khoa chinh
--    pk_sensor_data_minute).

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
