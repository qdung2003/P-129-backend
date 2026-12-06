"""
src/ml/nhieu_cam_bien.py
========================
Nhiễu đo của cảm biến dùng chung cho dữ liệu mô phỏng (docs/gate01/PRD.md mục 6.2, sửa
04/12/2026 theo datasheet): bộ sinh số đo bình thường (src/ml/sinh_du_lieu_baseline.py) và
simulator MQTT (scripts/simulate_fire_local.py).

Số đo = giá trị thật + nhiễu Gaussian, KHÔNG làm tròn và KHÔNG cắt về >= 0 để σ đo được đúng σ cài
(nền gas 0.5 %LEL bằng σ: cắt về 0 làm σ thực tế chỉ còn 0.43 và trung bình lệch +0.04). Gas và nước
nền gần 0 nên thỉnh thoảng ra âm (gas khoảng 16% số đo, nước 2%). Simulator MQTT gửi 0 thay cho số âm
(giá trị gửi đi luôn >= 0); bước nhận MQTT vẫn chấp nhận tới -10σ (config gioi_han_gas,
gioi_han_muc_nuoc) cho đầu dò thật lệch điểm 0, âm hơn mới là lỗi phần cứng. Mực nước (cảm biến siêu âm) có thêm số đo nhảy sai thỉnh thoảng.

| Cảm biến | σ nhiễu | Căn cứ |
|---|---|---|
| Nhiệt độ | 0.03 °C | Sensirion SHT3x: độ lặp lại 0.04-0.15 °C, bằng 3σ → σ 0.013-0.05 °C |
| Khói (CO) | 0.2 ppm | Ước tính (datasheet không ghi nhiễu); Winsen ZE07-CO đọc theo bước 0.1 ppm |
| Gas | 0.5 %LEL | Ước tính từ độ lặp lại ±1 %LEL / ±1 % thang đo của đầu dò khí cháy cố định |
| Mực nước | 0.1 cm | JSN-SR04T: độ phân giải 1-2 mm, độ chính xác ±1 cm |

Số đo nhảy sai của mực nước: mỗi số đo có xác suất 1/2000 bắt đầu một đợt sai, nhảy lên 5-30 cm
(ước tính từ báo cáo người dùng JSN-SR04T, chưa có số đo). Mỗi đợt dài 1 hoặc 2 số đo liên tiếp
(50% mỗi loại) và sau đợt luôn có ít nhất 1 số đo đúng: không bao giờ sai quá 2 số liên tiếp.
"""

from __future__ import annotations

import numpy as np

# Cột DuLieuCamBien -> độ lệch chuẩn nhiễu đo
NHIEU: dict[str, float] = {
    "nhiet_do_C": 0.03,
    "khoi_ppm": 0.2,
    "gas_pct_lel": 0.5,
    "muc_nuoc_cm": 0.1,
}

# Cột -> (xác suất mỗi số đo bắt đầu một đợt sai, cú nhảy nhỏ nhất, cú nhảy lớn nhất, tỉ lệ đợt dài 2 số).
# Đợt sai dài 1 hoặc 2 số đo liên tiếp, không dài hơn.
NHAY_SAI: dict[str, tuple[float, float, float, float]] = {
    "muc_nuoc_cm": (1 / 2000, 5.0, 30.0, 0.5),
}
SO_DO_SAI_TOI_DA = 2


def _them_nhay_sai_mang(so_do: np.ndarray, cot: str, rng: np.random.Generator) -> np.ndarray:
    """Cộng các đợt sai vào mảng (xét theo thứ tự phẳng): mỗi đợt dài 1-2 số, cách nhau ít nhất 1 số đúng."""
    xac_suat, nho_nhat, lon_nhat, ti_le_2_so = NHAY_SAI[cot]
    phang = so_do.reshape(-1).copy()
    cuoi_dot_truoc = -2  # chỉ số số đo sai cuối của đợt trước
    for vi_tri in np.flatnonzero(rng.random(phang.size) < xac_suat):
        if vi_tri < cuoi_dot_truoc + 2:  # sát đợt trước: bỏ, để luôn có ít nhất 1 số đúng giữa hai đợt
            continue
        dai = SO_DO_SAI_TOI_DA if rng.random() < ti_le_2_so else 1
        phang[vi_tri : vi_tri + dai] += rng.uniform(nho_nhat, lon_nhat)
        cuoi_dot_truoc = vi_tri + dai - 1
    return phang.reshape(so_do.shape)


def _them_nhay_sai_tung_so(so_do: float, cot: str, rng: np.random.Generator, trang_thai: dict | None) -> float:
    """Một số đo mỗi lần gọi (simulator). `trang_thai` nhớ đợt sai đang dở giữa các lần gọi; không có
    thì mỗi đợt chỉ dài 1 số."""
    xac_suat, nho_nhat, lon_nhat, ti_le_2_so = NHAY_SAI[cot]
    tt = trang_thai if trang_thai is not None else {}
    if tt.get("con_lai", 0) > 0:  # số đo thứ 2 của đợt đang dở
        tt["con_lai"] -= 1
        return so_do + tt["nhay"]
    if tt.get("nghi", 0) > 0:  # sau mỗi đợt luôn có 1 số đo đúng
        tt["nghi"] -= 1
        return so_do
    if rng.random() < xac_suat:
        nhay = float(rng.uniform(nho_nhat, lon_nhat))
        dai = SO_DO_SAI_TOI_DA if trang_thai is not None and rng.random() < ti_le_2_so else 1
        tt.update(nhay=nhay, con_lai=dai - 1, nghi=1)
        return so_do + nhay
    return so_do


def them_nhieu(
    cot: str,
    gia_tri: np.ndarray | float,
    rng: np.random.Generator,
    trang_thai: dict | None = None,
) -> np.ndarray:
    """Giá trị thật -> số đo của cảm biến `cot` (cùng shape), không làm tròn, không cắt về >= 0.

    Cảm biến có số đo nhảy sai (NHAY_SAI) sai theo đợt 1-2 số liên tiếp. Với một số đo mỗi lần gọi,
    truyền cùng một `trang_thai` (dict) cho mọi lần gọi của cùng một cảm biến để đợt 2 số không bị cắt."""
    gia_tri = np.asarray(gia_tri, dtype=float)
    so_do = gia_tri + rng.normal(0.0, NHIEU[cot], gia_tri.shape)
    if cot in NHAY_SAI:
        if so_do.ndim == 0:
            return np.asarray(_them_nhay_sai_tung_so(float(so_do), cot, rng, trang_thai))
        so_do = _them_nhay_sai_mang(so_do, cot, rng)
    return so_do
