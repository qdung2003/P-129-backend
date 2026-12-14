"""
src/agents/tools/isolation_forest.py
========================================
Độ lạ của số đo so với chính vị trí đó (docs/detection_architecture.md mục 4.4).
Học máy KHÔNG quyết định mức cảnh báo: kết quả ở đây chỉ là bằng chứng cho BQL
(lời giải thích sự cố) và hồ sơ cho kiểm tra sức khỏe cảm biến.

Mỗi vị trí có 1 gói model (src/ml/train_isolation_forest.py tạo, lưu ở
models/isolation_forest/<vị trí>.joblib), học trên số đo gộp theo phút:
- Isolation Forest trên 4 cảm biến + giờ trong ngày -> "tổ hợp lạ hơn X% các phút đã học";
- hồ sơ theo giờ (trung bình, độ lệch từng phút của mỗi cảm biến) -> "nhiệt độ cao hơn Y%
  số đo lúc 15 giờ".

HẠN CHẾ ĐÃ BIẾT: khi một cảm biến lệch xa ngoài phạm vi đã học, điểm Isolation Forest bị
"bão hòa" (Liu et al. 2008), nên phần trăm theo từng cảm biến ở hồ sơ giờ mới là thước đo
chính cho giá trị cực đoan.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import joblib
import numpy as np
from scipy.special import ndtr

from src.config import get_settings
from src.models.schemas import DuLieuCamBien, KetQuaIsolationForest

log = logging.getLogger(__name__)

CAC_COT_CAM_BIEN = ["nhiet_do_C", "khoi_ppm", "gas_pct_lel", "muc_nuoc_cm"]
TEN_CAM_BIEN = {"nhiet_do_C": "nhiệt độ", "khoi_ppm": "khói", "gas_pct_lel": "gas", "muc_nuoc_cm": "mực nước"}
PHIEN_BAN_MODEL = 2
GIO_VN = timedelta(hours=7)  # Asia/Ho_Chi_Minh, không có giờ mùa hè
# Độ lệch tối thiểu của số đo trong 1 phút (phút có độ lệch 0 hoặc chỉ 1 số đo)
DO_LECH_SAN = {"nhiet_do_C": 0.05, "khoi_ppm": 0.1, "gas_pct_lel": 0.05, "muc_nuoc_cm": 0.02}
NGUONG_LA_PHAN_TRAM = 99.0  # la_bat_thuong khi tổ hợp IF lạ hơn 99% các phút đã học
# Thang điểm 0–100 (không phải muc_rule 0–4): rất lạ ≥99, lạ ≥95, hơi lạ ≥80.
NGUONG_DIEM_RAT_LA = 99.0
NGUONG_DIEM_LA = 95.0
NGUONG_DIEM_HOI_LA = 80.0
TEN_NHAN_DO_LA = {
    "binh_thuong": "bình thường",
    "hoi_la": "hơi lạ",
    "la": "lạ",
    "rat_la": "rất lạ",
}

settings = get_settings()


def gio_vn(thoi_diem: datetime) -> float:
    """Giờ trong ngày theo giờ Việt Nam, dạng thập phân (15.5 = 15:30)."""
    if thoi_diem.tzinfo is None:
        thoi_diem = thoi_diem.replace(tzinfo=UTC)
    vn = thoi_diem.astimezone(UTC) + GIO_VN
    return vn.hour + vn.minute / 60 + vn.second / 3600


def ma_tran_dac_trung(gia_tri: np.ndarray, gio: np.ndarray) -> np.ndarray:
    """(n, 4) giá trị cảm biến + (n,) giờ thập phân -> (n, 6): thêm sin, cos của giờ để 23 giờ
    gần 0 giờ. Dùng chung cho huấn luyện và dự đoán."""
    goc = 2 * math.pi * np.asarray(gio, dtype=float) / 24
    return np.column_stack([np.asarray(gia_tri, dtype=float), np.sin(goc), np.cos(goc)])


def tinh_diem_do_la(phan_tram_la: float, phan_vi_cam_bien: dict[str, float]) -> float:
    """Điểm 0–100: max(tổ hợp IF, lệch mạnh nhất của một kênh so với giữa dải hồ sơ giờ)."""
    lech_kenh = max((abs(p - 50.0) * 2.0 for p in phan_vi_cam_bien.values()), default=0.0)
    return round(min(100.0, max(float(phan_tram_la), lech_kenh)), 1)


def gan_nhan_do_la(diem: float) -> str:
    if diem >= NGUONG_DIEM_RAT_LA:
        return "rat_la"
    if diem >= NGUONG_DIEM_LA:
        return "la"
    if diem >= NGUONG_DIEM_HOI_LA:
        return "hoi_la"
    return "binh_thuong"


def phan_vi(gia_tri: float, ho_so: np.ndarray, do_lech_san: float) -> float:
    """% số đo (theo giây) thấp hơn gia_tri, ước từ trung bình và độ lệch của từng phút:
    trung bình của Φ((x - tb) / dl) trên các phút trong hồ sơ."""
    tb = ho_so[:, 0]
    dl = np.maximum(np.nan_to_num(ho_so[:, 1], nan=do_lech_san), do_lech_san)
    return float(ndtr((gia_tri - tb) / dl).mean() * 100)


def mo_ta_do_la(kq: KetQuaIsolationForest) -> str | None:
    """Câu tiếng Việt cho BQL, vd "So với 7 ngày đã học của vị trí 3 lúc 15 giờ: nhiệt độ cao
    hơn 99.8% số đo. Tổ hợp 4 cảm biến lạ hơn 99.5% các phút đã học." None nếu chưa có hồ sơ."""
    if not kq.co_baseline or kq.phan_tram_la is None:
        return None
    phan = []
    for cot, p in kq.phan_vi_cam_bien.items():
        if p >= 95:
            phan.append(f"{TEN_CAM_BIEN[cot]} cao hơn {p:.1f}% số đo")
        elif p <= 5:
            phan.append(f"{TEN_CAM_BIEN[cot]} thấp hơn {100 - p:.1f}% số đo")
    tung_cam_bien = "; ".join(phan) if phan else "từng cảm biến nằm trong khoảng thường gặp"
    cau = (
        f"So với {kq.so_ngay_ho_so:g} ngày đã học của vị trí {kq.can_ho} lúc {kq.gio} giờ: "
        f"{tung_cam_bien}. Tổ hợp 4 cảm biến lạ hơn {kq.phan_tram_la:.1f}% các phút đã học."
    )
    if kq.diem_do_la is not None and kq.nhan_do_la:
        cau += f" Điểm độ lạ {kq.diem_do_la:g}/100 ({TEN_NHAN_DO_LA[kq.nhan_do_la]})."
    return cau


# Phần đầu câu của mo_ta_do_la, chứa mã vị trí và giờ. Đổi định dạng câu ở trên thì sửa cả mẫu này.
_DAU_CAU_DO_LA = re.compile(r"So với (?P<so_ngay>\S+) ngày đã học của vị trí .+? lúc \d{1,2} giờ: ")


def do_la_cho_llm(do_la: str | None) -> str | None:
    """Câu độ lạ (mo_ta_do_la) để gửi LLM bên ngoài: bỏ mã vị trí và giờ, như llm_advisor không gửi
    mã căn hộ hay thời điểm. Câu không đúng định dạng thì trả None (không gửi), không gửi nguyên văn."""
    if not do_la:
        return None
    dau = _DAU_CAU_DO_LA.match(do_la)
    if dau is None:
        return None
    return f"So với {dau['so_ngay']} ngày đã học của chính vị trí này, cùng khung giờ: {do_la[dau.end() :]}"


def _doc_thoi_gian(timestamp: str) -> datetime:
    thoi_gian = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    return thoi_gian if thoi_gian.tzinfo else thoi_gian.replace(tzinfo=UTC)


@dataclass
class QuanLyModel:
    """Giữ gói model trong bộ nhớ; chỉ nạp khi gọi nap_lai_tat_ca() chủ động."""

    _models: dict = field(default_factory=dict, init=False, repr=False)

    def nap_lai_tat_ca(self) -> None:
        """Quét settings.model_dir, nạp mọi file .joblib. Gọi lại sau khi
        src/ml/train_isolation_forest.py chạy, để dùng hồ sơ mới mà không khởi động lại.

        Nạp vào dict mới rồi gán một lần: luồng MQTT đang dự đoán ở thread khác không thấy
        khoảng trống "chưa có hồ sơ" giữa lúc xoá và lúc nạp xong."""
        thu_muc = settings.model_dir
        if not thu_muc.exists():
            log.warning(
                "Thư mục model '%s' chưa tồn tại: chưa có hồ sơ độ lạ. Chạy src/ml/train_isolation_forest.py trước.",
                thu_muc,
            )
            self._models = {}
            return

        moi: dict = {}
        for file_model in thu_muc.glob("*.joblib"):
            try:
                goi = joblib.load(file_model)
                moi[str(goi["can_ho"])] = goi
            except Exception as loi:
                log.error("Lỗi nạp model '%s': %s", file_model, loi)
        self._models = moi
        log.info("Đã nạp %d hồ sơ độ lạ từ '%s'.", len(moi), thu_muc)

    def co_model(self, can_ho: str) -> bool:
        return can_ho in self._models

    def lay_goi(self, can_ho: str) -> dict | None:
        """Gói model định dạng hiện tại của vị trí, hoặc None."""
        goi = self._models.get(can_ho)
        return goi if goi is not None and goi.get("phien_ban") == PHIEN_BAN_MODEL else None

    def du_doan(self, row: DuLieuCamBien, trung_binh: dict[str, float] | None = None) -> KetQuaIsolationForest:
        """Độ lạ của 1 số đo. trung_binh: trung bình 60 giây gần nhất (khớp số đo gộp theo phút
        lúc học); None thì dùng chính số đo này."""
        if row.can_ho not in self._models:
            return KetQuaIsolationForest(
                co_baseline=False,
                can_ho=row.can_ho,
                ghi_chu=f"Vị trí '{row.can_ho}' chưa có hồ sơ (chưa đủ dữ liệu hoặc chưa chạy "
                "src/ml/train_isolation_forest.py).",
            )
        goi = self.lay_goi(row.can_ho)
        if goi is None:
            return KetQuaIsolationForest(
                co_baseline=False,
                can_ho=row.can_ho,
                ghi_chu="Model định dạng cũ: chạy lại src/ml/train_isolation_forest.py.",
            )

        gio = gio_vn(_doc_thoi_gian(row.timestamp))
        gia_tri = [trung_binh[c] if trung_binh else getattr(row, c) for c in CAC_COT_CAM_BIEN]
        diem = float(goi["model"].decision_function(ma_tran_dac_trung([gia_tri], [gio]))[0])
        diem_hoc = goi["diem_huan_luyen"]
        phan_tram_la = round(
            100.0 * (len(diem_hoc) - np.searchsorted(diem_hoc, diem, side="right")) / len(diem_hoc), 1
        )

        phan_vi_cam_bien = {}
        for cot in CAC_COT_CAM_BIEN:
            ho_so = goi["ho_so_gio"].get(cot, {}).get(int(gio))
            if ho_so is not None and len(ho_so):
                phan_vi_cam_bien[cot] = round(phan_vi(getattr(row, cot), ho_so, DO_LECH_SAN[cot]), 1)

        diem_thang = tinh_diem_do_la(phan_tram_la, phan_vi_cam_bien)
        return KetQuaIsolationForest(
            co_baseline=True,
            la_bat_thuong=phan_tram_la >= NGUONG_LA_PHAN_TRAM,
            anomaly_score=diem,
            phan_tram_la=phan_tram_la,
            phan_vi_cam_bien=phan_vi_cam_bien,
            diem_do_la=diem_thang,
            nhan_do_la=gan_nhan_do_la(diem_thang),
            gio=int(gio),
            so_ngay_ho_so=round(float(goi["so_ngay_ho_so"]), 1),
            can_ho=row.can_ho,
        )
