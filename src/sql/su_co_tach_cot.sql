-- Tach 3 truong cua luong duyet khoi phan_tich ra cot rieng cua su_co (DB tao truoc 2026-12-10;
-- su_co.sql hien tai da co cac cot nay):
--   phien_ban     <- phan_tich.phien_ban           khoa phien ban khi cap nhat / duyet
--   muc_do        <- phan_tich.hitl.muc_do         cao | khan_cap
--   han_duyet_luc <- phan_tich.hitl.han_duyet_luc  so sanh thoi gian that khi quet qua han
--
-- Chay 2 buoc, deu chay lai duoc:
--   BUOC 1, TRUOC khi deploy backend moi: them cot va chep gia tri tu jsonb. Giu nguyen jsonb nen
--           backend cu van chay (no khong biet cac cot moi).
--   BUOC 2, SAU khi backend moi da chay: chep lai tu jsonb cho dong con khoa cu (dong backend cu ghi
--           trong luc chuyen giao) roi xoa khoa khoi jsonb. Backend moi khong ghi cac khoa nay vao jsonb.
-- Dong da tach (khong con khoa trong jsonb) khong bi dong toi.


-- ===== BUOC 1 =====
BEGIN;

ALTER TABLE public.su_co
    ADD COLUMN IF NOT EXISTS phien_ban     integer NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS muc_do        text CHECK (muc_do IN ('cao', 'khan_cap')),
    ADD COLUMN IF NOT EXISTS han_duyet_luc timestamptz;

UPDATE public.su_co SET
    phien_ban = CASE WHEN phan_tich ? 'phien_ban'
                     THEN (phan_tich->>'phien_ban')::int ELSE phien_ban END,
    muc_do = CASE WHEN phan_tich->'hitl' ? 'muc_do'
                  THEN phan_tich->'hitl'->>'muc_do' ELSE muc_do END,
    han_duyet_luc = CASE WHEN phan_tich->'hitl' ? 'han_duyet_luc'
                         THEN (phan_tich->'hitl'->>'han_duyet_luc')::timestamptz ELSE han_duyet_luc END
WHERE phan_tich ? 'phien_ban' OR phan_tich->'hitl' ?| ARRAY['muc_do', 'han_duyet_luc'];

COMMIT;


-- ===== BUOC 2 =====
BEGIN;

UPDATE public.su_co SET
    phien_ban = CASE WHEN phan_tich ? 'phien_ban'
                     THEN (phan_tich->>'phien_ban')::int ELSE phien_ban END,
    muc_do = CASE WHEN phan_tich->'hitl' ? 'muc_do'
                  THEN phan_tich->'hitl'->>'muc_do' ELSE muc_do END,
    han_duyet_luc = CASE WHEN phan_tich->'hitl' ? 'han_duyet_luc'
                         THEN (phan_tich->'hitl'->>'han_duyet_luc')::timestamptz ELSE han_duyet_luc END,
    phan_tich = CASE WHEN jsonb_typeof(phan_tich->'hitl') = 'object'
                     THEN jsonb_set(phan_tich - 'phien_ban', '{hitl}',
                                    (phan_tich->'hitl') - 'muc_do' - 'han_duyet_luc')
                     ELSE phan_tich - 'phien_ban' END
WHERE phan_tich ? 'phien_ban' OR phan_tich->'hitl' ?| ARRAY['muc_do', 'han_duyet_luc'];

COMMIT;
