-- Tach 4 cot danh sach cua analysis thanh 3 bang con, moi o mot gia tri (2026-12-11):
--   analysis.incident_types (text[])               -> incident_type: moi loai mot dong, giu thu tu
--   analysis.resident_guidance + extra_guidance    -> guidance: moi cau mot dong, cau cu dan (kind resident) truoc roi cau
--     (text[])                                        bo sung (kind extra); position danh so chung cho ca su co
--   analysis.detection_reason (ma noi bang ";")    -> detection_reason: moi ma mot dong, tach cam bien / quy tac / muc
-- Ma ly do: "<cot>_t1_<phan_loai>" (threshold), "<cot>_t2_<phan_loai>" (speed), "<cot>_giu_muc_mat_dau_do" (hold, muc
-- NULL). Hai bang tra cuu cam_bien / nhan ben duoi chep tu src/agents/tools/mang_nhan.py CAM_BIEN va
-- src/agents/tools/rule_threshold.py BANG_T1 / BANG_T2 (tests/test_services/test_sql_khop_code.py kiem tra khop).
-- Co ma khong tach duoc thi DUNG, khong doi gi (khong mat ma nao).
--
-- Thu tu:
--   1. Luc khong co su co moi (tat simulator): tu buoc 2 toi khi deploy xong, backend cu con gui 4 cot cu (ham ban moi
--      bo qua: danh sach cua su co mo / cap nhat trong luc do bi mat).
--   2. Chay lai incident_bang_con.sql: 3 bang moi, ham ban moi.
--   3. Chay file nay NGAY sau buoc 2. Ham chua phai ban moi thi dung, khong doi gi.
--   4. Deploy backend moi (push repo backend/).
--   5. Chay RIENG (mot cau, ngoai giao dich): VACUUM (FULL) public.analysis;
-- KHONG hoan tac duoc (sao luu truoc). Chay lai van dung (IF EXISTS; chi chep cho su co chua co dong o bang moi).

BEGIN;

DO $$
BEGIN
    IF to_regclass('public.incident_type') IS NULL OR to_regclass('public.guidance') IS NULL
       OR to_regclass('public.detection_reason') IS NULL THEN
        RAISE EXCEPTION 'Chua co bang incident_type / guidance / detection_reason: chay lai incident_bang_con.sql truoc';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_proc
               WHERE pronamespace = 'public'::regnamespace AND proname = 'incident_replace_children'
                 AND (prosrc ~ '\mr\.(incident_types|resident_guidance|extra_guidance|detection_reason)\M'
                      OR prosrc !~ '\mpublic\.detection_reason\M')) THEN
        RAISE EXCEPTION 'incident_replace_children chua phai ban moi: chay lai incident_bang_con.sql truoc';
    END IF;
END $$;

DO $$
DECLARE
    v_la text;
BEGIN
    -- incident_type: moi loai mot dong theo thu tu trong mang.
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema = 'public' AND table_name = 'analysis' AND column_name = 'incident_types') THEN
        INSERT INTO public.incident_type (incident_id, position, type)
        SELECT a.incident_id, (t.thu_tu - 1)::integer, t.loai
        FROM public.analysis AS a
        CROSS JOIN LATERAL unnest(a.incident_types) WITH ORDINALITY AS t(loai, thu_tu)
        WHERE NOT EXISTS (SELECT 1 FROM public.incident_type AS c WHERE c.incident_id = a.incident_id);
    END IF;

    -- guidance: cau cu dan truoc roi cau bo sung, moi danh sach giu thu tu.
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema = 'public' AND table_name = 'analysis' AND column_name = 'resident_guidance') THEN
        INSERT INTO public.guidance (incident_id, position, kind, content)
        SELECT g.incident_id,
               (row_number() OVER (PARTITION BY g.incident_id ORDER BY g.nhom, g.thu_tu) - 1)::integer,
               g.kind, g.cau
        FROM (
            SELECT a.incident_id, 0 AS nhom, 'resident' AS kind, c.cau, c.thu_tu
            FROM public.analysis AS a
            CROSS JOIN LATERAL unnest(a.resident_guidance) WITH ORDINALITY AS c(cau, thu_tu)
            UNION ALL
            SELECT a.incident_id, 1, 'extra', c.cau, c.thu_tu
            FROM public.analysis AS a
            CROSS JOIN LATERAL unnest(a.extra_guidance) WITH ORDINALITY AS c(cau, thu_tu)
        ) AS g
        WHERE NOT EXISTS (SELECT 1 FROM public.guidance AS d WHERE d.incident_id = g.incident_id);
    END IF;

    -- detection_reason: cat chuoi theo ";", tach moi ma bang 2 bang tra cuu.
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema = 'public' AND table_name = 'analysis' AND column_name = 'detection_reason') THEN
        CREATE TEMP TABLE tach_ly_do ON COMMIT DROP AS
        WITH cam_bien (sensor, cot) AS (
            VALUES
            ('temp', 'nhiet_do_C'),
            ('smoke', 'khoi_ppm'),
            ('gas', 'gas_pct_lel'),
            ('water', 'muc_nuoc_cm')
        ),
        nhan (cot, rule, phan_loai, level) AS (
            VALUES
            ('gas_pct_lel', 'threshold', 'theo_doi', 1),
            ('gas_pct_lel', 'threshold', 'canh_bao_bql_kiem_tra', 2),
            ('gas_pct_lel', 'threshold', 'canh_bao_uu_tien', 3),
            ('gas_pct_lel', 'threshold', 'nguy_hiem_bao_dong', 4),
            ('khoi_ppm', 'threshold', 'theo_doi', 1),
            ('khoi_ppm', 'threshold', 'bat_thuong', 2),
            ('khoi_ppm', 'threshold', 'canh_bao_uu_tien', 3),
            ('khoi_ppm', 'threshold', 'canh_bao_khan_cap', 4),
            ('muc_nuoc_cm', 'threshold', 'theo_doi', 1),
            ('muc_nuoc_cm', 'threshold', 'thong_bao_bql', 2),
            ('muc_nuoc_cm', 'threshold', 'uu_tien_kiem_tra', 3),
            ('muc_nuoc_cm', 'threshold', 'canh_bao_khan', 4),
            ('nhiet_do_C', 'threshold', 'theo_doi', 1),
            ('nhiet_do_C', 'threshold', 'thong_bao_bql', 2),
            ('nhiet_do_C', 'threshold', 'uu_tien_kiem_tra', 3),
            ('nhiet_do_C', 'threshold', 'canh_bao_khan', 4),
            ('gas_pct_lel', 'speed', 'tang_nhe', 1),
            ('gas_pct_lel', 'speed', 'tang_dang_chu_y', 2),
            ('gas_pct_lel', 'speed', 'tang_nhanh', 3),
            ('gas_pct_lel', 'speed', 'tang_rat_nhanh', 4),
            ('khoi_ppm', 'speed', 'tang_nhe', 1),
            ('khoi_ppm', 'speed', 'tang_dang_chu_y', 2),
            ('khoi_ppm', 'speed', 'tang_nhanh', 3),
            ('khoi_ppm', 'speed', 'tang_rat_nhanh', 4),
            ('muc_nuoc_cm', 'speed', 'theo_doi', 1),
            ('muc_nuoc_cm', 'speed', 'thong_bao_bql', 2),
            ('muc_nuoc_cm', 'speed', 'uu_tien_kiem_tra', 3),
            ('muc_nuoc_cm', 'speed', 'canh_bao_khan', 4),
            ('nhiet_do_C', 'speed', 'theo_doi', 1),
            ('nhiet_do_C', 'speed', 'thong_bao_bql', 2),
            ('nhiet_do_C', 'speed', 'uu_tien_kiem_tra', 3),
            ('nhiet_do_C', 'speed', 'canh_bao_khan', 4)
        ),
        ma AS (
            SELECT a.incident_id, m.thu_tu, btrim(m.ma) AS ma
            FROM public.analysis AS a
            CROSS JOIN LATERAL unnest(string_to_array(a.detection_reason, ';')) WITH ORDINALITY AS m(ma, thu_tu)
            WHERE btrim(m.ma) <> ''
        )
        SELECT ma.incident_id, ma.thu_tu, ma.ma, c.sensor,
               CASE WHEN ma.ma = c.cot || '_giu_muc_mat_dau_do' THEN 'hold' ELSE n.rule END AS rule,
               n.level::smallint AS level
        FROM ma
        LEFT JOIN cam_bien AS c ON starts_with(ma.ma, c.cot || '_')
        LEFT JOIN nhan AS n
               ON n.cot = c.cot
              AND ma.ma = c.cot || CASE n.rule WHEN 'threshold' THEN '_t1_' ELSE '_t2_' END || n.phan_loai;

        SELECT string_agg(DISTINCT ma, ', ') INTO v_la FROM tach_ly_do WHERE sensor IS NULL OR rule IS NULL;
        IF v_la IS NOT NULL THEN
            RAISE EXCEPTION 'Ma ly do khong tach duoc, khong doi gi: %', v_la;
        END IF;

        INSERT INTO public.detection_reason (incident_id, position, sensor, rule, level)
        SELECT t.incident_id, (row_number() OVER (PARTITION BY t.incident_id ORDER BY t.thu_tu) - 1)::integer,
               t.sensor, t.rule, t.level
        FROM tach_ly_do AS t
        WHERE NOT EXISTS (SELECT 1 FROM public.detection_reason AS d WHERE d.incident_id = t.incident_id);
    END IF;
END $$;

ALTER TABLE public.analysis
    DROP COLUMN IF EXISTS detection_reason,
    DROP COLUMN IF EXISTS incident_types,
    DROP COLUMN IF EXISTS resident_guidance,
    DROP COLUMN IF EXISTS extra_guidance;

COMMIT;

NOTIFY pgrst, 'reload schema';
