-- Tach 3 cot jsonb danh sach lenh thanh cot thuong (2026-12-11):
--   analysis.suggested_actions + analysis.execution_actions -> bang con command (incident_bang_con.sql): moi lenh de
--     xuat mot dong; ket qua duyet cua lenh la cot result / result_reason / executed_at cua chinh dong do (ket qua
--     thu k cua mot ten gan vao lenh de xuat thu k cung ten; ket qua khong khop thanh dong cuoi, reason NULL).
--   audit.auto_actions -> 4 cot action_name, result, reason, executed_at cua audit: moi lenh tu chay mot dong, giu
--     action / cause cua dong cu, giu thu tu (dong moi them sau, theo audit_id cu roi thu tu lenh).
-- Su co cu khong co danh sach (cot NULL, code tung suy ra khi doc): ghi san gia tri code suy ra, tu nay khong co
-- dong command = danh sach rong:
--   de xuat NULL -> mot lenh kich_chuong_khu (src/services/local_incidents.py HANH_DONG_SU_CO_CU);
--   ket qua NULL -> mot ket qua kich_chuong_khu = execution_result / execution_reason / decided_at khi da co ket qua.
-- Ket qua kieu cu ghi gio o khoa thoi_gian thay vi luc.
--
-- Thu tu:
--   1. Luc khong co su co moi (tat simulator): tu buoc 2 toi khi deploy xong, backend cu con ghi dang cu (lenh tu
--      chay bi tu choi vi NOT NULL, danh sach lenh cua su co mo trong luc do bi mat).
--   2. Chay lai incident_bang_con.sql: bang command, ham ban moi.
--   3. Chay file nay NGAY sau buoc 2. Ham chua phai ban moi thi dung, khong doi gi.
--   4. Deploy backend moi (push repo backend/).
--   5. Chay RIENG (mot cau, ngoai giao dich): VACUUM (FULL) public.analysis, public.audit;
-- KHONG hoan tac duoc (sao luu truoc). Chay lai van dung (IF EXISTS; command chi chep cho su co chua co dong).

BEGIN;

DO $$
BEGIN
    IF to_regclass('public.command') IS NULL THEN
        RAISE EXCEPTION 'Chua co bang command: chay lai incident_bang_con.sql truoc';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_proc
                   WHERE pronamespace = 'public'::regnamespace AND proname = 'audit_append'
                     AND prosrc ~ '\maction_name\M') THEN
        RAISE EXCEPTION 'audit_append chua phai ban moi: chay lai incident_bang_con.sql truoc';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_proc
               WHERE pronamespace = 'public'::regnamespace AND proname = 'incident_replace_children'
                 AND prosrc ~ '\m(suggested_actions|execution_actions)\M') THEN
        RAISE EXCEPTION 'incident_replace_children con ghi cot sap xoa: chay lai incident_bang_con.sql truoc';
    END IF;
END $$;

ALTER TABLE public.audit
    ADD COLUMN IF NOT EXISTS action_name text,
    ADD COLUMN IF NOT EXISTS result      text CHECK (result IN ('da_thuc_thi', 'bo_qua')),
    ADD COLUMN IF NOT EXISTS reason      text,
    ADD COLUMN IF NOT EXISTS executed_at timestamptz;

-- audit: moi lenh trong auto_actions thanh mot dong moi, roi xoa dong cu (dong cu khong co action_name).
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema = 'public' AND table_name = 'audit' AND column_name = 'auto_actions') THEN
        ALTER TABLE public.audit ALTER COLUMN auto_actions DROP NOT NULL;
        INSERT INTO public.audit (incident_id, action, cause, action_name, result, reason, executed_at)
        SELECT a.incident_id, a.action, a.cause, l.v ->> 'ten_hanh_dong', l.v ->> 'ket_qua', l.v ->> 'ly_do',
               (l.v ->> 'luc')::timestamptz
        FROM public.audit AS a
        CROSS JOIN LATERAL jsonb_array_elements(a.auto_actions) WITH ORDINALITY AS l(v, thu_tu)
        WHERE a.action_name IS NULL AND jsonb_typeof(a.auto_actions) = 'array'
        ORDER BY a.audit_id, l.thu_tu;
        DELETE FROM public.audit WHERE action_name IS NULL;
    END IF;
END $$;

-- command: moi su co chua co dong (ke ca su co khong co dong analysis) ghep 2 danh sach (danh sach thieu ghi san).
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema = 'public' AND table_name = 'analysis' AND column_name = 'suggested_actions') THEN
        INSERT INTO public.command (incident_id, position, action_name, reason, result, result_reason, executed_at)
        WITH nguon AS (
            SELECT i.id,
                   CASE WHEN jsonb_typeof(a.suggested_actions) = 'array' THEN a.suggested_actions
                        ELSE '[{"ten_hanh_dong": "kich_chuong_khu", "ly_do": null}]'::jsonb END AS de_xuat,
                   CASE WHEN jsonb_typeof(a.execution_actions) = 'array' THEN a.execution_actions
                        WHEN i.execution_result IS NOT NULL THEN jsonb_build_array(jsonb_build_object(
                            'ten_hanh_dong', 'kich_chuong_khu', 'ket_qua', i.execution_result,
                            'ly_do', i.execution_reason, 'luc', i.decided_at))
                        ELSE '[]'::jsonb END AS ket_qua
            FROM public.incident AS i
            LEFT JOIN public.analysis AS a ON a.incident_id = i.id
            WHERE NOT EXISTS (SELECT 1 FROM public.command AS c WHERE c.incident_id = i.id)
        ),
        de_xuat AS (
            SELECT n.id, d.thu_tu, d.v ->> 'ten_hanh_dong' AS ten, d.v ->> 'ly_do' AS ly_do,
                   row_number() OVER (PARTITION BY n.id, d.v ->> 'ten_hanh_dong' ORDER BY d.thu_tu) AS lan
            FROM nguon AS n
            CROSS JOIN LATERAL jsonb_array_elements(n.de_xuat) WITH ORDINALITY AS d(v, thu_tu)
        ),
        ket_qua AS (
            SELECT n.id, k.thu_tu, k.v ->> 'ten_hanh_dong' AS ten, k.v,
                   row_number() OVER (PARTITION BY n.id, k.v ->> 'ten_hanh_dong' ORDER BY k.thu_tu) AS lan
            FROM nguon AS n
            CROSS JOIN LATERAL jsonb_array_elements(n.ket_qua) WITH ORDINALITY AS k(v, thu_tu)
        ),
        gop AS (
            SELECT d.id, 0 AS nhom, d.thu_tu, d.ten, d.ly_do, k.v
            FROM de_xuat AS d
            LEFT JOIN ket_qua AS k ON k.id = d.id AND k.ten = d.ten AND k.lan = d.lan
            UNION ALL
            SELECT k.id, 1, k.thu_tu, k.ten, NULL, k.v
            FROM ket_qua AS k
            WHERE NOT EXISTS (SELECT 1 FROM de_xuat AS d WHERE d.id = k.id AND d.ten = k.ten AND d.lan = k.lan)
        )
        SELECT g.id,
               (row_number() OVER (PARTITION BY g.id ORDER BY g.nhom, g.thu_tu) - 1)::integer,
               g.ten, g.ly_do, g.v ->> 'ket_qua', g.v ->> 'ly_do',
               coalesce(g.v ->> 'luc', g.v ->> 'thoi_gian')::timestamptz
        FROM gop AS g;
    END IF;
END $$;

ALTER TABLE public.audit
    ALTER COLUMN action_name SET NOT NULL,
    ALTER COLUMN result SET NOT NULL,
    ALTER COLUMN executed_at SET NOT NULL;

ALTER TABLE public.audit DROP COLUMN IF EXISTS auto_actions;

ALTER TABLE public.analysis
    DROP COLUMN IF EXISTS suggested_actions,
    DROP COLUMN IF EXISTS execution_actions;

COMMENT ON TABLE public.audit IS
    'Lệnh tự chạy của sự cố HITL (incident), mỗi lệnh một dòng kèm nguyên nhân; chỉ backend dùng service role được ghi.';

COMMIT;

NOTIFY pgrst, 'reload schema';
