-- 1. Tao bang. Thu tu chay: create_table -> alter_table -> function_cron. Chay mot lan tren DB trong (Supabase
--    Dashboard -> SQL Editor). File nay chi co cot, kieu, NOT NULL, DEFAULT; khoa chinh / khoa ngoai / CHECK /
--    index / RLS / quyen o alter_table.sql, ham va job pg_cron o function_cron.sql.


-- ===== So do cam bien =====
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


-- ===== Su co HITL =====
-- Backend ghi bang SUPABASE_SERVICE_ROLE_KEY (service role bo qua RLS). Chi ten COT la tieng Anh: gia tri
-- (cho_phe_duyet, dong_y...) van tieng Viet; API cua backend giu ten tieng Viet (incident_store._row_to_*). Thay cho
-- bang cu su_co / su_co_audit (cot tieng Viet), hai bang cu giu nguyen tren Supabase nhung backend khong doc/ghi nua.
-- Khong bang nao co cot jsonb hay mang (moi o mot gia tri). Bang con khong co dong = danh sach rong.
--
--   Bang              Dong                           Nguon trong code (khoa tieng Viet, src/services/incident_tables.py)
--   evidence          moi mau bang chung mot dong    bang_chung
--   analysis          moi su co mot dong             phan_tich, ke ca phan_tich.hitl va phan_tich.tu_van (tru cac
--                                                    danh sach ben duoi)
--   command           moi lenh de xuat mot dong      phan_tich.hanh_dong_de_xuat + phan_tich.ket_qua_hanh_dong
--   incident_type     moi loai su co mot dong        tu_van.loai_su_co (giu thu tu them vao)
--   guidance          moi cau huong dan mot dong     tu_van.huong_dan_cu_dan (kind resident) + tu_van.huong_dan_bo_sung
--                                                    (kind extra)
--   detection_reason  moi ma ly do mot dong          ly_do_phat_hien (ma noi bang "; "), tach cam bien / quy tac / muc
--   audit             moi lenh tu chay mot dong      phan_tich.hanh_dong_tu_dong (cac dong theo audit_id)

-- Quyet dinh approve/reject suy ra tu status (da_duyet/tu_choi), khong luu cot rieng. phan_tich.phien_ban,
-- hitl.muc_do, hitl.han_duyet_luc o cot version, severity, review_deadline. Cap nhat / duyet chi ghi khi version con
-- bang gia tri da doc. severity do bo phat hien xac dinh, khong doi vi BQL cham phan hoi (muc uu tien backend tinh khi
-- doc, khong luu).
CREATE TABLE incident (
    id               BIGINT      NOT NULL GENERATED ALWAYS AS IDENTITY,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()               ,
    apartment_id     TEXT        NOT NULL                             , -- '0' = hanh lang chung, '1'-'4' = can ho
    status           TEXT        NOT NULL DEFAULT 'cho_phe_duyet'     , -- cho_phe_duyet | da_duyet | tu_choi
    version          INTEGER     NOT NULL DEFAULT 1                   , -- tang moi lan ghi phan tich (khoa lac quan)
    severity         TEXT                                             , -- cao | khan_cap
    review_deadline  TIMESTAMPTZ                                      , -- han BQL duyet; NULL = khong con han
    decided_at       TIMESTAMPTZ                                      ,
    decided_by       TEXT                                             ,
    decision_reason  TEXT                                             ,
    execution_result TEXT                                             , -- da_thuc_thi | bo_qua
    execution_reason TEXT
);

-- Moi dong la MOT lenh tu chay o muc Khan cap; la noi DUY NHAT luu phan_tich.hanh_dong_tu_dong (backend doc cac dong
-- theo audit_id, src/services/incident_tables.py LENH_TU_DONG). Cac lenh cung mot lan chay co cung action / cause /
-- executed_at. tao_su_co: lenh tu chay luc mo su co; tu_dong_thuc_thi: lenh tu chay khi su co dang cho duoc nang muc /
-- them loai. Tao / duyet / tu choi KHONG ghi audit: da co trong incident (created_at; status, decided_at, decided_by).
-- Khong co cot nguoi lam (luon la he thong).
CREATE TABLE audit (
    audit_id    BIGINT      NOT NULL GENERATED ALWAYS AS IDENTITY,
    incident_id BIGINT      NOT NULL                             ,
    action      TEXT        NOT NULL                             , -- tao_su_co | tu_dong_thuc_thi
    cause       TEXT                                             , -- nang_muc | them_loai_su_co (tu_dong_thuc_thi)
    action_name TEXT        NOT NULL                             , -- ten_hanh_dong
    result      TEXT        NOT NULL                             , -- ket_qua: da_thuc_thi | bo_qua
    reason      TEXT                                             , -- ly_do
    executed_at TIMESTAMPTZ NOT NULL                               -- luc
);

-- Mau bang chung la BAN CHEP so do luc mo / gop su co, KHONG tham chieu sensor_data_second / incident_second: hai
-- bang do chi giu 1-2 ngay (function_cron.sql) va duoc ghi theo lo 20 phut, sau luc su co da mo.
-- <cam bien>_threshold / _speed: nhan 0-4 cua dung thoi diem (incident_second); NULL = cam bien loi hoac mau cu chua
-- co nhan.
CREATE TABLE evidence (
    incident_id     BIGINT           NOT NULL,
    position        INTEGER          NOT NULL,
    recorded_at     TIMESTAMPTZ      NOT NULL, -- thoi_gian
    temp_c          DOUBLE PRECISION         , -- nhiet_do; NULL = cam bien loi
    smoke_ppm       DOUBLE PRECISION         , -- khoi
    gas_lel         DOUBLE PRECISION         , -- gas
    water_cm        DOUBLE PRECISION         , -- nuoc
    temp_threshold  SMALLINT                 ,
    temp_speed      SMALLINT                 ,
    smoke_threshold SMALLINT                 ,
    smoke_speed     SMALLINT                 ,
    gas_threshold   SMALLINT                 ,
    gas_speed       SMALLINT                 ,
    water_threshold SMALLINT                 ,
    water_speed     SMALLINT
);

-- Cot NULL = khong co khoa do trong phan_tich. so_mau, gioi_han, hitl.muc_uu_tien, hitl.qua_han_duyet khong luu:
-- backend tinh khi doc (so mau evidence; cau co dinh khi co bang chung; khan_cap khi severity khan_cap hoac co
-- escalated_at; review_deadline NULL). Khong co cot cho tu_van.muc_do (= incident.severity), 3 danh sach lenh
-- (command, audit), danh sach cua tu_van va ly do phat hien (incident_type, guidance, detection_reason).
CREATE TABLE analysis (
    incident_id    BIGINT      NOT NULL,
    source         TEXT                , -- nguon: local | llm | local_du_phong
    summary        TEXT                , -- nhan_dinh
    base_summary   TEXT                , -- nhan_dinh_co_ban: ban local, chi luu khi source = llm
    anomaly        TEXT                , -- do_la: cau do la so voi chinh vi tri, chi BQL thay
    wait_seconds   INTEGER             , -- hitl.thoi_gian_cho_giay
    escalated_at   TIMESTAMPTZ         , -- hitl.leo_thang_luc
    manager_notice TEXT                , -- hitl.thong_bao_bql
    advice_source  TEXT                , -- tu_van.nguon: template | llm
    explanation    TEXT                  -- tu_van.giai_thich (cho BQL)
);

-- Moi lenh de xuat mot dong theo thu tu (position); ket qua duyet cua lenh o cung dong (incident_advice.ket_qua_duyet
-- tao mot ket qua cho moi ten de xuat; ket qua khong khop lenh de xuat nao thanh dong cuoi, reason NULL).
-- da_mo_phong chi co o su co cu (truoc khi lenh theo action_policy).
CREATE TABLE command (
    incident_id   BIGINT      NOT NULL,
    position      INTEGER     NOT NULL,
    action_name   TEXT        NOT NULL, -- ten_hanh_dong
    reason        TEXT                , -- ly_do (ly do de xuat)
    result        TEXT                , -- ket_qua: da_thuc_thi | bo_qua | da_mo_phong; NULL = chua duyet
    result_reason TEXT                , -- ly do cua ket qua
    executed_at   TIMESTAMPTZ           -- luc
);

-- tu_van.loai_su_co: moi loai mot dong theo thu tu them vao (incident_advice.them_loai_su_co them loai moi vao cuoi).
CREATE TABLE incident_type (
    incident_id BIGINT  NOT NULL,
    position    INTEGER NOT NULL,
    type        TEXT    NOT NULL  -- loai su co: fire | gas | flood
);

-- tu_van.huong_dan_cu_dan + tu_van.huong_dan_bo_sung: moi cau mot dong, cau cu dan truoc roi cau bo sung (position
-- danh so chung cho ca su co); kind cho biet cau thuoc danh sach nao.
CREATE TABLE guidance (
    incident_id BIGINT  NOT NULL,
    position    INTEGER NOT NULL,
    kind        TEXT    NOT NULL, -- resident: cu dan; extra: bo sung (LLM)
    content     TEXT    NOT NULL  -- cau huong dan
);

-- ly_do_phat_hien: moi ma ly do mot dong theo thu tu. Ma "<cot>_t1_<phan_loai>" = rule threshold, "<cot>_t2_<phan_loai>"
-- = speed (level = muc cua dong co phan_loai do trong BANG_T1 / BANG_T2 cua src/agents/tools/rule_threshold.py),
-- "<cot>_giu_muc_mat_dau_do" = hold (giu muc khi mat dau do, level NULL). Backend dung lai ma khi doc
-- (incident_tables.doc_ly_do); ma khong tach duoc thi khong luu.
CREATE TABLE detection_reason (
    incident_id BIGINT   NOT NULL,
    position    INTEGER  NOT NULL,
    sensor      TEXT     NOT NULL, -- temp | smoke | gas | water
    rule        TEXT     NOT NULL, -- threshold | speed | hold
    level       SMALLINT           -- muc 1-4 cua quy tac; NULL o hold
);


-- ===== Nguoi dung =====
-- Ho so nguoi dung cho dang nhap bang ten (backend/src/api/auth.py): ten -> sentineliot_email_for_login_name (chi
-- service role, function_cron.sql) -> email -> Supabase Auth cap phien -> doc username / role / apartment theo
-- auth_user_id. Quan tri vien gan auth_user_id bang UUID trong Authentication -> Users. Bang KHONG luu mat khau: mat
-- khau nam o Supabase Auth (auth.users, bcrypt). Khong co dang ky tu phuc vu (frontend da tat).
CREATE TABLE users (
    id           INTEGER     NOT NULL GENERATED ALWAYS AS IDENTITY,
    username     VARCHAR(50) NOT NULL                             ,
    role         VARCHAR(20) NOT NULL                             , -- admin: BQL; user: cu dan
    apartment    TEXT                                             , -- NULL o admin, bat buoc o user
    auth_user_id UUID                                               -- tai khoan Supabase Auth (auth.users.id)
);
