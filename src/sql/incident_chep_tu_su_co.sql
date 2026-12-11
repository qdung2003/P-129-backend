-- Chep du lieu bang cu su_co / su_co_audit sang incident / audit (tao bang: incident.sql). Giu nguyen id
-- de link /su_co/{id} van dung (su_co.id -> incident.id, su_co_audit.id / su_co_id -> audit.audit_id /
-- incident_id); hai bang cu khong bi sua.
-- Chep vao cot jsonb evidence / analysis / details: chi chay duoc truoc incident_xoa_cot_jsonb_cu.sql.
--
-- Cot cu (tieng Viet) -> cot moi (tieng Anh):
--   incident: can_ho -> apartment_id, trang_thai -> status, bang_chung -> evidence, phan_tich -> analysis,
--             phien_ban -> version, muc_do -> severity, han_duyet_luc -> review_deadline,
--             quyet_dinh_luc -> decided_at, quyet_dinh_boi -> decided_by, ly_do_quyet_dinh -> decision_reason,
--             ket_qua_thuc_thi -> execution_result, ly_do_thuc_thi -> execution_reason
--   audit:    hanh_dong -> action, nguoi_thuc_hien -> actor, du_lieu -> details
-- Khoa trong jsonb va gia tri (cho_phe_duyet, dong_y...) chep nguyen.
--
-- Chay TRUOC khi deploy backend doc incident / audit. Chay lai van an toan: dong da co (cung id) bo qua,
-- nen lan chay sau deploy chi them su co ma backend cu vua tao trong luc deploy (id chua co) cung audit
-- cua chung. Khong chep lai thay doi cua dong da chep (vd backend cu duyet su co trong luc deploy), va
-- bo qua dong cu trung id voi dong backend moi da tao: kiem tra so dong truoc / sau.
-- Sau moi lan chep, dat lai bo dem id de dong moi tiep sau id lon nhat.

begin;

insert into public.incident (
    id, created_at, apartment_id, status, evidence, analysis, version, severity, review_deadline,
    decided_at, decided_by, decision_reason, execution_result, execution_reason
)
overriding system value
select
    id, created_at, can_ho, trang_thai, bang_chung, phan_tich, phien_ban, muc_do, han_duyet_luc,
    quyet_dinh_luc, quyet_dinh_boi, ly_do_quyet_dinh, ket_qua_thuc_thi, ly_do_thuc_thi
from public.su_co
on conflict (id) do nothing;

-- Chi chep audit cua su co da chep tu su_co (cung id, cung luc tao, cung vi tri): dong incident trung id
-- nhung do backend moi tao la su co khac. audit khong co cot thoi gian (incident.sql): bo
-- su_co_audit.created_at; gio tao / quyet dinh lay lai tu incident.created_at / decided_at (lech
-- duoi vai giay), gio goc van con o su_co_audit.
-- details bo cac khoa chep lai du lieu da co trong incident (cot, analysis, ten hanh dong); da doi chieu
-- 63 dong ngay 2026-12-10: gia tri cac khoa nay trung incident. Cung danh sach voi
-- KHOA_AUDIT_CU_TRUNG (local_incidents.py).
insert into public.audit (audit_id, incident_id, action, actor, details)
overriding system value
select a.id, a.su_co_id, a.hanh_dong, a.nguoi_thuc_hien,
       a.du_lieu - array[
           'trang_thai', 'quyet_dinh', 'hanh_dong', 'ket_qua_hanh_dong', 'ket_qua_thuc_thi',
           'ly_do_thuc_thi', 'ly_do_quyet_dinh', 'can_ho_phat_sinh', 'hanh_dong_de_xuat',
           'phien_ban_da_duyet', 'mo_phong'
       ]
from public.su_co_audit a
join public.su_co s on s.id = a.su_co_id
join public.incident i on i.id = s.id and i.created_at = s.created_at and i.apartment_id = s.can_ho
on conflict (audit_id) do nothing;

select setval(pg_get_serial_sequence('public.incident', 'id'),
              (select coalesce(max(id), 0) + 1 from public.incident), false);
select setval(pg_get_serial_sequence('public.audit', 'audit_id'),
              (select coalesce(max(audit_id), 0) + 1 from public.audit), false);

commit;
