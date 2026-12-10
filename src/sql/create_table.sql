-- 1. Tao bang. Thu tu chay: create_table -> alter_table -> function_cron

-- 1 dong = 1 ban tin cua 1 vi tri (du 4 cam bien). Dau do hong trong ban tin -> cot do NULL,
-- cac cot con lai van luu (src/services/mqtt_ingest.py, so_do_luu).
CREATE TABLE sensor_data_second (
    apartment_id SMALLINT    NOT NULL, -- 0 = lobby, 1-4 = apartment_id
    temp_c       REAL                , -- do C
    smoke_ppm    REAL                , -- ppm
    gas_lel      REAL                , -- % LEL
    water_cm     REAL                , -- cm
    created_at   TIMESTAMPTZ NOT NULL,
    received_at  TIMESTAMPTZ           -- Postgres dien now() luc nhan lo
);

-- 1 dong = 1 vi tri x 1 phut. Moi cam bien co samples rieng: dau do hong mot luc thi chi cam bien
-- do it mau hon, khong mat ca phut. <cot>_samples = 0 -> min/max/avg/std NULL; < 2 -> std NULL.
CREATE TABLE sensor_data_minute (
    apartment_id      SMALLINT NOT NULL, -- 0 = lobby, 1-4 = apartment_id
    temp_c_min        REAL             ,
    temp_c_max        REAL             ,
    temp_c_avg        REAL             ,
    temp_c_std        REAL             ,
    temp_c_samples    SMALLINT NOT NULL, -- so ban tin co temp_c trong phut
    smoke_ppm_min     REAL             ,
    smoke_ppm_max     REAL             ,
    smoke_ppm_avg     REAL             ,
    smoke_ppm_std     REAL             ,
    smoke_ppm_samples SMALLINT NOT NULL,
    gas_lel_min       REAL             ,
    gas_lel_max       REAL             ,
    gas_lel_avg       REAL             ,
    gas_lel_std       REAL             ,
    gas_lel_samples   SMALLINT NOT NULL,
    water_cm_min      REAL             ,
    water_cm_max      REAL             ,
    water_cm_avg      REAL             ,
    water_cm_std      REAL             ,
    water_cm_samples  SMALLINT NOT NULL,
    minute_created    SMALLINT NOT NULL, -- in day: 0 - 1439, gio Viet Nam (Asia/Ho_Chi_Minh)
    date_created      DATE     NOT NULL, -- gio Viet Nam (Asia/Ho_Chi_Minh)
    minute_received   SMALLINT         , -- in day: 0 - 1439, gio Viet Nam; tu received_at muon nhat trong phut
    date_received     DATE               -- gio Viet Nam; tu received_at muon nhat trong phut
);

-- 1 dong = 1 ban tin cua 1 vi tri 0-4, ke ca khi ca 8 nhan = 0 (src/agents/tools/mang_nhan.py).
-- Nhan 0-4: 0 = khong co su co, 1 = Thap, 2 = Trung binh, 3 = Cao, 4 = Khan cap; NULL = cam bien loi
-- (ban tin khong co so do cua cam bien do). <cam bien>_threshold = duong T1 + T3, <cam bien>_speed = T2 + T3.
CREATE TABLE incident_second (
    apartment_id    SMALLINT    NOT NULL           , -- 0 = lobby, 1-4 = apartment_id
    temp_threshold  SMALLINT                       ,
    temp_speed      SMALLINT                       ,
    smoke_threshold SMALLINT                       ,
    smoke_speed     SMALLINT                       ,
    gas_threshold   SMALLINT                       ,
    gas_speed       SMALLINT                       ,
    water_threshold SMALLINT                       ,
    water_speed     SMALLINT                       ,
    created_at      TIMESTAMPTZ NOT NULL           ,
    received_at     TIMESTAMPTZ                      -- Postgres dien now() luc nhan lo
);







-----------------

CREATE TABLE solved_incident (
    incident_id  BIGINT      PRIMARY KEY,
    action_taken TEXT                   ,
    solved_at    TIMESTAMPTZ     
);
