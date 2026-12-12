-- 2. Rang buoc, index, RLS, quyen tren bang, mo ta bang. Chay sau create_table.sql, truoc function_cron.sql
--    (ON CONFLICT cua ham gop phut can khoa chinh pk_sensor_data_minute).


-- ===== So do cam bien =====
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


-- ===== Su co HITL =====
-- Khoa ngoai cua bang con va audit xoa theo su co (ON DELETE CASCADE). Bang con nhieu dong: khoa chinh
-- (incident_id, position), position danh so tu 0 theo thu tu.
ALTER TABLE    incident
ADD CONSTRAINT pk_incident
PRIMARY KEY    (id)                                                 ,
ADD CONSTRAINT ck_incident_status
CHECK          (status IN ('cho_phe_duyet', 'da_duyet', 'tu_choi')) ,
ADD CONSTRAINT ck_incident_severity
CHECK          (severity IN ('cao', 'khan_cap'))                    ,
ADD CONSTRAINT ck_incident_execution_result
CHECK          (execution_result IN ('da_thuc_thi', 'bo_qua'))      ;

ALTER TABLE    audit
ADD CONSTRAINT pk_audit
PRIMARY KEY    (audit_id)                                               ,
ADD CONSTRAINT fk_audit_incident
FOREIGN KEY    (incident_id) REFERENCES incident (id) ON DELETE CASCADE ,
ADD CONSTRAINT ck_audit_action
CHECK          (action IN ('tao_su_co', 'tu_dong_thuc_thi'))            ,
ADD CONSTRAINT ck_audit_cause
CHECK          (cause IN ('nang_muc', 'them_loai_su_co'))               ,
ADD CONSTRAINT ck_audit_result
CHECK          (result IN ('da_thuc_thi', 'bo_qua'))                    ;

ALTER TABLE    evidence
ADD CONSTRAINT pk_evidence
PRIMARY KEY    (incident_id, position)                                               ,
ADD CONSTRAINT fk_evidence_incident
FOREIGN KEY    (incident_id) REFERENCES incident (id) ON DELETE CASCADE              ,
ADD CONSTRAINT ck_evidence_position
CHECK          (position >= 0)                                                       ,
ADD CONSTRAINT ck_evidence_nhan
CHECK          (temp_threshold  BETWEEN 0 AND 4 AND temp_speed  BETWEEN 0 AND 4
                AND smoke_threshold BETWEEN 0 AND 4 AND smoke_speed BETWEEN 0 AND 4
                AND gas_threshold   BETWEEN 0 AND 4 AND gas_speed   BETWEEN 0 AND 4
                AND water_threshold BETWEEN 0 AND 4 AND water_speed BETWEEN 0 AND 4) ;

ALTER TABLE    analysis
ADD CONSTRAINT pk_analysis
PRIMARY KEY    (incident_id)                                            ,
ADD CONSTRAINT fk_analysis_incident
FOREIGN KEY    (incident_id) REFERENCES incident (id) ON DELETE CASCADE ,
ADD CONSTRAINT ck_analysis_wait_seconds
CHECK          (wait_seconds > 0)                                       ;

-- Cau local khong luu; nhan_dinh_co_ban dung lai tu evidence luc doc.
ALTER TABLE analysis DROP COLUMN IF EXISTS base_summary;

ALTER TABLE    command
ADD CONSTRAINT pk_command
PRIMARY KEY    (incident_id, position)                                  ,
ADD CONSTRAINT fk_command_incident
FOREIGN KEY    (incident_id) REFERENCES incident (id) ON DELETE CASCADE ,
ADD CONSTRAINT ck_command_position
CHECK          (position >= 0)                                          ,
ADD CONSTRAINT ck_command_result
CHECK          (result IN ('da_thuc_thi', 'bo_qua', 'da_mo_phong'))     ;

ALTER TABLE    incident_type
ADD CONSTRAINT pk_incident_type
PRIMARY KEY    (incident_id, position)                                  ,
ADD CONSTRAINT fk_incident_type_incident
FOREIGN KEY    (incident_id) REFERENCES incident (id) ON DELETE CASCADE ,
ADD CONSTRAINT ck_incident_type_position
CHECK          (position >= 0)                                          ,
ADD CONSTRAINT ck_incident_type_type
CHECK          (type IN ('fire', 'gas', 'flood'))                       ;

ALTER TABLE    guidance
ADD CONSTRAINT pk_guidance
PRIMARY KEY    (incident_id, position)                                  ,
ADD CONSTRAINT fk_guidance_incident
FOREIGN KEY    (incident_id) REFERENCES incident (id) ON DELETE CASCADE ,
ADD CONSTRAINT ck_guidance_position
CHECK          (position >= 0)                                          ,
ADD CONSTRAINT ck_guidance_kind
CHECK          (kind IN ('resident', 'extra'))                          ;

ALTER TABLE    detection_reason
ADD CONSTRAINT pk_detection_reason
PRIMARY KEY    (incident_id, position)                                  ,
ADD CONSTRAINT fk_detection_reason_incident
FOREIGN KEY    (incident_id) REFERENCES incident (id) ON DELETE CASCADE ,
ADD CONSTRAINT ck_detection_reason_position
CHECK          (position >= 0)                                          ,
ADD CONSTRAINT ck_detection_reason_sensor
CHECK          (sensor IN ('temp', 'smoke', 'gas', 'water'))            ,
ADD CONSTRAINT ck_detection_reason_rule
CHECK          (rule IN ('threshold', 'speed', 'hold'))                 ,
ADD CONSTRAINT ck_detection_reason_level
CHECK          (level BETWEEN 1 AND 4)                                  ,
ADD CONSTRAINT ck_detection_reason_hold
CHECK          ((rule = 'hold') = (level IS NULL))                      ;


-- ===== Nguoi dung =====
-- Moi tai khoan Auth lien ket toi da mot ho so (users_auth_user_id_unique o phan Index).
ALTER TABLE    users
ADD CONSTRAINT pk_users
PRIMARY KEY    (id)                                                         ,
ADD CONSTRAINT uq_users_username
UNIQUE         (username)                                                   ,
ADD CONSTRAINT ck_users_role
CHECK          (role IN ('admin', 'user'))                                  ,
ADD CONSTRAINT ck_users_apartment
CHECK          ((role = 'admin' AND apartment IS NULL)
                OR (role = 'user' AND apartment IS NOT NULL))               ,
ADD CONSTRAINT fk_users_auth_user
FOREIGN KEY    (auth_user_id) REFERENCES auth.users (id) ON DELETE SET NULL ;


-- ===== Index =====
-- Danh sach su co theo trang thai / theo vi tri / theo luc duyet, audit theo su co. Bang con da co khoa chinh
-- (incident_id, position).
CREATE INDEX        incident_status_id_idx       ON incident (status, id DESC);
CREATE INDEX        incident_apartment_id_id_idx ON incident (apartment_id, id DESC);
CREATE INDEX        incident_decided_at_idx      ON incident (decided_at DESC);
CREATE INDEX        audit_incident_id_idx        ON audit    (incident_id, audit_id DESC);
CREATE UNIQUE INDEX users_auth_user_id_unique    ON users    (auth_user_id) WHERE auth_user_id IS NOT NULL;


-- ===== RLS va quyen =====
-- Bang tao bang SQL tren Supabase mac dinh KHONG bat RLS, ma anon/authenticated duoc cap quyen
-- tren schema public -> ai co anon key cung doc/ghi/xoa duoc qua REST. Bat RLS, khong tao policy:
-- chan anon/authenticated. Backend (ket noi DB_* / service role) va pg_cron (postgres) bo qua RLS.
ALTER TABLE sensor_data_second ENABLE ROW LEVEL SECURITY;
ALTER TABLE sensor_data_minute ENABLE ROW LEVEL SECURITY;
ALTER TABLE incident_second    ENABLE ROW LEVEL SECURITY;
ALTER TABLE incident           ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit              ENABLE ROW LEVEL SECURITY;
ALTER TABLE evidence           ENABLE ROW LEVEL SECURITY;
ALTER TABLE analysis           ENABLE ROW LEVEL SECURITY;
ALTER TABLE command            ENABLE ROW LEVEL SECURITY;
ALTER TABLE incident_type      ENABLE ROW LEVEL SECURITY;
ALTER TABLE guidance           ENABLE ROW LEVEL SECURITY;
ALTER TABLE detection_reason   ENABLE ROW LEVEL SECURITY;
ALTER TABLE users              ENABLE ROW LEVEL SECURITY;

-- Supabase mac dinh cap moi quyen (ca TRUNCATE, khong qua RLS) cho anon / authenticated tren bang moi o public.
-- Bang su co chi service role dung nen thu het, de RLS lo tat cung khong mo bang; users thu quyen them / sua.
REVOKE ALL            ON TABLE incident, audit, evidence, analysis, command, incident_type, guidance, detection_reason
FROM   anon, authenticated;
REVOKE INSERT, UPDATE ON TABLE users
FROM   PUBLIC, anon, authenticated;


-- ===== Mo ta bang =====
COMMENT ON TABLE incident         IS 'Sự cố HITL: bằng chứng cảm biến, quyết định duyệt và kết quả thực thi.';
COMMENT ON TABLE audit            IS 'Lệnh tự chạy của sự cố HITL (incident), mỗi lệnh một dòng kèm nguyên nhân; chỉ backend dùng service role được ghi.';
COMMENT ON TABLE evidence         IS 'Sự cố HITL: bằng chứng, mỗi mẫu số đo một dòng (bản chép lúc mở / gộp sự cố).';
COMMENT ON TABLE analysis         IS 'Sự cố HITL: phân tích, chờ duyệt (hitl) và tư vấn; mỗi sự cố một dòng.';
COMMENT ON TABLE command          IS 'Sự cố HITL: lệnh đề xuất chờ BQL duyệt và kết quả duyệt của từng lệnh; mỗi lệnh một dòng.';
COMMENT ON TABLE incident_type    IS 'Sự cố HITL: loại sự cố (cháy, gas, ngập nước); mỗi loại một dòng.';
COMMENT ON TABLE guidance         IS 'Sự cố HITL: câu hướng dẫn cư dân (resident) và hướng dẫn bổ sung của LLM (extra); mỗi câu một dòng.';
COMMENT ON TABLE detection_reason IS 'Sự cố HITL: lý do phát hiện, mỗi mã một dòng (cảm biến, quy tắc threshold / speed / hold, mức).';
