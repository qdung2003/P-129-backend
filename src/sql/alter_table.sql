-- 2. Rang buoc. Chay sau create_table.sql


-- PK (vi tri, thoi diem): chong ghi trung khi backend gui lai lo (INSERT ... ON CONFLICT DO NOTHING),
-- cung la index doc so do moi nhat cua mot vi tri. Vi tri 0 (lobby) khong co trong bang apartment
-- nen dung CHECK thay cho FK.
ALTER TABLE    sensor_data_second
ADD CONSTRAINT pk_sensor_data_second
PRIMARY KEY    (apartment_id, created_at)                               ,
ADD CONSTRAINT ck_sensor_data_second_apartment_id
CHECK          (apartment_id BETWEEN 0 AND 4)                           ,
ADD CONSTRAINT ck_sensor_data_second_co_so_do
CHECK          (num_nonnulls(temp_c, smoke_ppm, gas_lel, water_cm) > 0) ;


ALTER TABLE    sensor_data_minute
ADD CONSTRAINT pk_sensor_data_minute
PRIMARY KEY    (apartment_id, date_created, minute_created)             ,
ADD CONSTRAINT ck_sensor_data_minute_apartment_id
CHECK          (apartment_id BETWEEN 0 AND 4)                           ,
ADD CONSTRAINT ck_sensor_data_minute_minute_created
CHECK          (minute_created BETWEEN 0 AND 1439)                      ,
ADD CONSTRAINT ck_sensor_data_minute_minute_received
CHECK          (minute_received BETWEEN 0 AND 1439)                     ,
ADD CONSTRAINT ck_sensor_data_minute_samples
CHECK          (temp_c_samples >= 0 AND smoke_ppm_samples >= 0
                AND gas_lel_samples >= 0 AND water_cm_samples >= 0
                AND temp_c_samples + smoke_ppm_samples
                    + gas_lel_samples + water_cm_samples > 0)          ;


-- incident_second: PK (vi tri, thoi diem) chong ghi trung khi backend gui lai lo (INSERT ... ON CONFLICT
-- DO NOTHING). Moi nhan 0-4 hoac NULL (cam bien loi; CHECK cho qua NULL); moi ban tin 1 dong, ke ca khi
-- ca 8 nhan = 0.
ALTER TABLE    incident_second
ADD CONSTRAINT pk_incident_second
PRIMARY KEY    (apartment_id, created_at)                                       ,
ADD CONSTRAINT ck_incident_second_apartment_id
CHECK          (apartment_id BETWEEN 0 AND 4)                                   ,
ADD CONSTRAINT ck_incident_second_nhan
CHECK          (temp_threshold  BETWEEN 0 AND 4 AND temp_speed  BETWEEN 0 AND 4
                AND smoke_threshold BETWEEN 0 AND 4 AND smoke_speed BETWEEN 0 AND 4
                AND gas_threshold   BETWEEN 0 AND 4 AND gas_speed   BETWEEN 0 AND 4
                AND water_threshold BETWEEN 0 AND 4 AND water_speed BETWEEN 0 AND 4) ;

-- Doi bang da tao truoc 10/12/2026 (chi luu ban tin co su co, nhan NOT NULL DEFAULT 0):
-- ALTER TABLE incident_second DROP CONSTRAINT ck_incident_second_co_su_co;
-- ALTER TABLE incident_second
--   ALTER COLUMN temp_threshold  DROP NOT NULL, ALTER COLUMN temp_threshold  DROP DEFAULT,
--   ALTER COLUMN temp_speed      DROP NOT NULL, ALTER COLUMN temp_speed      DROP DEFAULT,
--   ALTER COLUMN smoke_threshold DROP NOT NULL, ALTER COLUMN smoke_threshold DROP DEFAULT,
--   ALTER COLUMN smoke_speed     DROP NOT NULL, ALTER COLUMN smoke_speed     DROP DEFAULT,
--   ALTER COLUMN gas_threshold   DROP NOT NULL, ALTER COLUMN gas_threshold   DROP DEFAULT,
--   ALTER COLUMN gas_speed       DROP NOT NULL, ALTER COLUMN gas_speed       DROP DEFAULT,
--   ALTER COLUMN water_threshold DROP NOT NULL, ALTER COLUMN water_threshold DROP DEFAULT,
--   ALTER COLUMN water_speed     DROP NOT NULL, ALTER COLUMN water_speed     DROP DEFAULT;



-- Bang tao bang SQL tren Supabase mac dinh KHONG bat RLS, ma anon/authenticated duoc cap quyen
-- tren schema public -> ai co anon key cung doc/ghi/xoa duoc qua REST. Bat RLS, khong tao policy:
-- chan anon/authenticated. Backend (ket noi DB_*, chu bang) va pg_cron (postgres) bo qua RLS.
ALTER TABLE sensor_data_second ENABLE ROW LEVEL SECURITY;
ALTER TABLE sensor_data_minute ENABLE ROW LEVEL SECURITY;
ALTER TABLE incident_second    ENABLE ROW LEVEL SECURITY;



----------------------

