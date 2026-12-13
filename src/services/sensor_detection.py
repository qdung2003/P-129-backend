"""Bộ phát hiện của luồng sự cố (incident_pipeline): đọc mức từ 10 mảng nhãn, không tính lại T1/T2/T3.

Mỗi bản tin qua kiem_tra_rule trước khi vào luồng sự cố (mqtt_service.xu_ly_dong_cam_bien_realtime, kể cả
route /telemetry/mqtt), nên 10 mảng nhãn (agents/tools/mang_nhan.py) có phần tử cho (vị trí, thời điểm)
của bản tin:
- T1/T2 từng cảm biến từ nhãn; s = T1 + T2/2; mức cảm biến = map(s);
- nhãn null (cảm biến lỗi): dùng nhãn khác null gần nhất của cảm biến đó trong
  noi_tiep_dot_canh_bao_toi_da_giay trước đó (giữ mức khi mất đầu dò, như rule_threshold); quá thời gian
  đó là không rõ, không góp vào mức;
- rò nước / rò gas / cháy (√ nhiệt×khói; thiếu một đầu: s còn lại + 2); mức vị trí = max 3 loại;
- du_dau_do: phần tử không có nhãn null. Chỉ số đo đủ đầu dò mới tính vào chuỗi bình thường kết thúc đợt.
Không có phần tử (bản tin chưa qua rule) → trạng thái "chua_co_nhan": luồng sự cố không đổi đợt.

Số đo thật lấy từ 6 mảng (services/sensor_data_second.py), chỉ khi mức từ Thấp trở lên: số đo mới nhất
của cảm biến (lời giải thích), độ dốc 60 giây (gửi AI tư vấn) và, ở mức Cao trở lên, bằng chứng =
SO_MAU_BANG_CHUNG số đo gần nhất kèm nhãn của từng số đo (null = cảm biến lỗi hoặc số đo không có nhãn).
Kết quả dựng lại đúng dạng KetQuaBuoc3 cũ nên tư vấn, lệnh và AI (incident_advice, llm_advisor) không đổi.
"""

from datetime import datetime, timedelta
from typing import Any

from src.agents.nodes.detect_anomaly import hop_nhat_buoc2, tinh_do_la
from src.agents.tools.isolation_forest import mo_ta_do_la
from src.agents.tools.mang_nhan import CAM_BIEN, Nhan, lay_bo_dem_nhan
from src.agents.tools.rule_threshold import (
    BANG_T1,
    BANG_T2,
    CAC_COT,
    COT_KHOI,
    COT_NHIET,
    gop_su_co,
    toc_do_tang,
)
from src.config import get_settings
from src.models.schemas import DuLieuCamBien, KetQuaBuoc3, KetQuaRule, KetQuaTuongQuan, MucNguyHiem
from src.services.sensor_data_second import VI_TRI_HOP_LE, lay_bo_dem

# Đủ T3 + 4 số đo của dòng Cao và Khẩn cấp dài nhất trong BANG_T1/BANG_T2 (nước Cao: 60 + 4), tức mọi số
# đo rule đã xét khi mở hoặc nâng mức sự cố ở nhịp 1 số đo/giây.
SO_MAU_BANG_CHUNG = 64

# Khóa của mẫu bằng chứng → (cột DuLieuCamBien, tên cảm biến trong 10 mảng nhãn). Mỗi cảm biến có thêm 2
# nhãn 0-4: <khóa>_threshold (T1 + T3) và <khóa>_speed (T2 + T3); None = cảm biến lỗi / không có nhãn.
_COT_BANG_CHUNG = {
    "nhiet_do": ("nhiet_do_C", "temp"),
    "khoi": ("khoi_ppm", "smoke"),
    "gas": ("gas_pct_lel", "gas"),
    "nuoc": ("muc_nuoc_cm", "water"),
}
_TEN_TRONG_MANG_NHAN = {cot: ten for ten, cot in CAM_BIEN.items()}  # cột DuLieuCamBien → temp / smoke / ...
_TEN_MUC = {
    MucNguyHiem.AN_TOAN: "an_toan",
    MucNguyHiem.THAP: "thap",
    MucNguyHiem.TRUNG_BINH: "trung_binh",
    MucNguyHiem.CAO: "cao",
    MucNguyHiem.KHAN_CAP: "khan_cap",
}


def _muc_tu_nhan(nhan_theo_luc: dict[datetime, Nhan], t: datetime) -> tuple[dict[str, int], dict[str, int], list[str]]:
    """(mức threshold, mức speed, cảm biến đang giữ mức) theo cột DuLieuCamBien, từ phần tử lúc t.

    Nhãn null → phần tử gần nhất trước t có nhãn khác null của cảm biến đó; nhan_theo_luc chỉ chứa phần
    tử trong thời gian giữ mức nên không tìm thấy là không rõ (mức 0, không giữ mức)."""
    hien_tai = nhan_theo_luc[t]
    truoc = sorted((luc for luc in nhan_theo_luc if luc < t), reverse=True)
    threshold: dict[str, int] = {}
    speed: dict[str, int] = {}
    giu_muc: list[str] = []
    for cot in CAC_COT:
        ten = _TEN_TRONG_MANG_NHAN[cot]
        nhan: Nhan | None = hien_tai
        if hien_tai[f"{ten}_threshold"] is None:
            nhan = next((nhan_theo_luc[luc] for luc in truoc if nhan_theo_luc[luc][f"{ten}_threshold"] is not None), None)
            if nhan is not None:
                giu_muc.append(cot)
        threshold[cot] = int((nhan or {}).get(f"{ten}_threshold") or 0)
        speed[cot] = int((nhan or {}).get(f"{ten}_speed") or 0)
    return threshold, speed, giu_muc


def _ly_do(
    threshold: dict[str, int],
    speed: dict[str, int],
    giu_muc: list[str],
    muc_cam_bien: dict[str, int],
    ly_do_loai: tuple[str, ...] = (),
) -> list[str]:
    """Mã lý do cùng dạng KetQuaRule.ly_do_rule của rule_threshold, vd "khoi_ppm_t1_canh_bao_uu_tien"."""
    ly_do: list[str] = []
    for cot in CAC_COT:
        if threshold[cot]:
            ly_do.append(f"{cot}_t1_{BANG_T1[cot][threshold[cot] - 1].phan_loai}")
        if speed[cot]:
            ly_do.append(f"{cot}_t2_{BANG_T2[cot][speed[cot] - 1].phan_loai}")
    ly_do.extend(ly_do_loai)
    for cot in CAC_COT:
        if cot in giu_muc and muc_cam_bien[cot] >= MucNguyHiem.THAP:
            ly_do.append(f"{cot}_giu_muc_mat_dau_do")
    return ly_do


def _bang_chung(
    so_do: list[tuple[datetime, dict[str, float | None]]], nhan_theo_luc: dict[datetime, Nhan]
) -> list[dict[str, Any]]:
    """Mẫu bằng chứng: số đo từ 6 mảng kèm 8 nhãn của đúng thời điểm đó trong 10 mảng.
    Không kèm mã căn hộ: bằng chứng chỉ thuộc một căn, đã có ở cột apartment_id của sự cố."""
    ket_qua = []
    for luc, gia_tri in so_do:
        nhan = nhan_theo_luc.get(luc) or {}
        mau: dict[str, Any] = {"thoi_gian": luc.isoformat()}
        for khoa, (cot, _) in _COT_BANG_CHUNG.items():
            mau[khoa] = gia_tri[cot]
        for khoa, (_, ten) in _COT_BANG_CHUNG.items():
            mau[f"{khoa}_threshold"] = nhan.get(f"{ten}_threshold")
            mau[f"{khoa}_speed"] = nhan.get(f"{ten}_speed")
        ket_qua.append(mau)
    return ket_qua


class BoPhatHienCamBien:
    def __init__(self):
        self._moc_cuoi: dict[str, datetime] = {}

    def danh_gia(self, row: dict) -> dict:
        # Hàm này được gọi trong thread, dưới khóa phát hiện của incident_pipeline.
        timestamp = datetime.fromisoformat(row["thoi_gian"].replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            raise ValueError("Số đo phải có múi giờ.")

        can_ho = row["can_ho"]
        moc_cuoi = self._moc_cuoi.get(can_ho)
        if moc_cuoi is not None and timestamp <= moc_cuoi:
            return {"trang_thai": ("bo_qua_cung_thoi_diem" if timestamp == moc_cuoi else "bo_qua_mau_cu")}

        vi_tri = VI_TRI_HOP_LE.get(str(can_ho))
        if vi_tri is None:
            # Vị trí ngoài 0-4 không có trong 6 mảng / 10 mảng nên T1/T2/T3 không xét được: An toàn như rule.
            self._moc_cuoi[can_ho] = timestamp
            du_dau_do = all(row[khoa] is not None for khoa in _COT_BANG_CHUNG)
            return {"trang_thai": "binh_thuong", "muc_do": "an_toan", "du_dau_do": du_dau_do}

        giu = get_settings().noi_tiep_dot_canh_bao_toi_da_giay
        bo_dem_nhan = lay_bo_dem_nhan()
        nhan_theo_luc = bo_dem_nhan.nhan_vi_tri(vi_tri, timestamp - timedelta(seconds=giu), timestamp)
        if timestamp not in nhan_theo_luc:
            return {"trang_thai": "chua_co_nhan"}
        self._moc_cuoi[can_ho] = timestamp

        threshold, speed, giu_muc = _muc_tu_nhan(nhan_theo_luc, timestamp)
        hien_tai = nhan_theo_luc[timestamp]
        thieu_nhiet = hien_tai["temp_threshold"] is None and COT_NHIET not in giu_muc
        thieu_khoi = hien_tai["smoke_threshold"] is None and COT_KHOI not in giu_muc
        gop = gop_su_co(threshold, speed, thieu_nhiet=thieu_nhiet, thieu_khoi=thieu_khoi)
        muc_cam_bien = gop.muc_tung_cam_bien
        muc = MucNguyHiem(gop.muc_rule)
        ket_qua: dict[str, Any] = {
            "trang_thai": (
                "binh_thuong" if muc == MucNguyHiem.AN_TOAN else "canh_bao" if muc >= MucNguyHiem.CAO else "theo_doi"
            ),
            "muc_do": _TEN_MUC[muc],
            "du_dau_do": all(v is not None for v in nhan_theo_luc[timestamp].values()),
        }
        if muc < MucNguyHiem.THAP:
            return ket_qua

        # Số đo thật của vị trí trong 6 mảng (cũ trước mới sau, tới đúng thời điểm của bản tin).
        so_do = lay_bo_dem().so_do_vi_tri(vi_tri, timestamp)
        chi_tiet: dict[str, float] = {}
        for cot, muc_cot in muc_cam_bien.items():
            if muc_cot >= MucNguyHiem.THAP:
                gia_tri = next((g[cot] for _, g in reversed(so_do) if g[cot] is not None), None)
                if gia_tri is not None:
                    chi_tiet[cot] = gia_tri
        toc_do: dict[str, float] = {}
        for cot in CAC_COT:
            if nhan_theo_luc[timestamp][f"{_TEN_TRONG_MANG_NHAN[cot]}_threshold"] is not None:
                gia_tri = toc_do_tang(so_do, cot)
                if gia_tri is not None:
                    toc_do[cot] = gia_tri

        ket_qua_rule = KetQuaRule(
            muc_rule=muc,
            ly_do_rule=_ly_do(threshold, speed, giu_muc, muc_cam_bien, gop.ly_do_loai),
            chi_tiet_vuot_nguong=chi_tiet,
            muc_tung_cam_bien=muc_cam_bien,
            t2_tung_cam_bien=toc_do,
            muc_threshold_tung_cam_bien=threshold,
            muc_speed_tung_cam_bien=speed,
            cam_bien_giu_muc=giu_muc,
        )
        sensor = DuLieuCamBien(
            timestamp=row["thoi_gian"],
            can_ho=can_ho,
            nhiet_do_C=row["nhiet_do"],
            khoi_ppm=row["khoi"],
            gas_pct_lel=row["gas"],
            muc_nuoc_cm=row["nuoc"],
        )
        ket_qua_buoc2 = hop_nhat_buoc2(sensor, ket_qua_rule, tinh_do_la(sensor))
        ket_qua_buoc3 = KetQuaBuoc3(
            can_ho=can_ho,
            thoi_gian=sensor.timestamp,
            muc_cuoi=ket_qua_buoc2.muc_cuoi,
            nguon_quyet_dinh=ket_qua_buoc2.nguon_quyet_dinh,
            ket_qua_buoc2=ket_qua_buoc2,
            ket_qua_tuong_quan=KetQuaTuongQuan(du_du_lieu_de_phan_tich=True),
        )

        bang_chung: list[dict[str, Any]] = []
        if muc >= MucNguyHiem.CAO:
            mau = so_do[-SO_MAU_BANG_CHUNG:]
            nhan_bang_chung = nhan_theo_luc
            if mau and mau[0][0] < timestamp - timedelta(seconds=giu):
                nhan_bang_chung = bo_dem_nhan.nhan_vi_tri(vi_tri, mau[0][0], timestamp)
            bang_chung = _bang_chung(mau, nhan_bang_chung)

        return {
            **ket_qua,
            "ly_do": "; ".join(ket_qua_rule.ly_do_rule) or ket_qua_buoc3.nguon_quyet_dinh,
            # Độ lạ so với chính vị trí: bằng chứng cho BQL, không ảnh hưởng mức (mục 4.4). Học máy mặc định tắt.
            "do_la": mo_ta_do_la(ket_qua_buoc2.ket_qua_isolation_forest),
            "bang_chung": bang_chung,
            "ket_qua_agent": ket_qua_buoc3.model_dump(mode="json"),
        }
