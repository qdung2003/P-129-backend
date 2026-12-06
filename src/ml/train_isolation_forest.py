"""
src/ml/train_isolation_forest.py
====================================
Học hồ sơ bình thường của từng vị trí (0 = hành lang chung, 1-4 = căn hộ) cho độ lạ
(docs/detection_architecture.md mục 4.4). Học máy KHÔNG quyết định mức cảnh báo.

Dữ liệu: số đo gộp theo phút của settings.so_ngay_ho_so ngày gần nhất (src/ml/du_lieu_phut.py:
bảng sensor_data_minute + phần chưa gộp của sensor_data_second). Mỗi vị trí 1 gói, lưu ở
models/isolation_forest/<vị trí>.joblib:
- model: Isolation Forest trên trung bình phút của 4 cảm biến + sin, cos của giờ trong ngày;
- diem_huan_luyen: điểm của các phút đã học, sắp tăng dần, để đổi điểm thành phần trăm;
- ho_so_gio: cột -> giờ (0-23) -> mảng (trung bình, độ lệch) của từng phút trong giờ đó.
Vị trí có ít hơn settings.so_phut_toi_thieu_train phút thì bỏ qua.

File CHẠY NGOÀI LUỒNG agent (thủ công hoặc định kỳ); xong thì gọi
POST /api/v1/telemetry/models/reload (token BQL) hoặc khởi động lại backend để nạp gói mới.

Cách chạy: python -m src.ml.train_isolation_forest   (từ thư mục gốc dự án)
"""

from __future__ import annotations

import logging
import sys

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest

from src.agents.tools.isolation_forest import CAC_COT_CAM_BIEN, PHIEN_BAN_MODEL, ma_tran_dac_trung
from src.config import get_settings
from src.ml.du_lieu_phut import doc_phut, tao_engine

settings = get_settings()
log = logging.getLogger("train_isolation_forest")

GIOI_HAN_HOP_LY = {
    "nhiet_do_C": settings.gioi_han_nhiet_do,
    "khoi_ppm": settings.gioi_han_khoi,
    "gas_pct_lel": settings.gioi_han_gas,
    "muc_nuoc_cm": settings.gioi_han_muc_nuoc,
}
SO_DIEM_LUU_TOI_DA = 10_001  # đủ mịn để đổi điểm thành phần trăm 0.01%


def lam_sach(df: pd.DataFrame) -> pd.DataFrame:
    """Bỏ phút thiếu cảm biến (đầu dò hỏng cả phút: model cần đủ 4 cảm biến) và phút có trung bình
    ngoài giới hạn vật lý (nghi lỗi cảm biến)."""
    du = df[CAC_COT_CAM_BIEN].notna().all(axis=1)
    if (~du).any():
        log.warning("Loại %d phút thiếu cảm biến (đầu dò hỏng cả phút).", int((~du).sum()))
        df = df[du].reset_index(drop=True)
    hop_le = pd.Series(True, index=df.index)
    for cot, (gtmin, gtmax) in GIOI_HAN_HOP_LY.items():
        hop_le &= df[cot].between(gtmin, gtmax)
    if (~hop_le).any():
        log.warning("Loại %d phút ngoài giới hạn vật lý.", int((~hop_le).sum()))
    return df[hop_le].reset_index(drop=True)


def huan_luyen_1_vi_tri(vi_tri: str, nhom: pd.DataFrame) -> dict:
    """Gói model của 1 vị trí từ các phút (dạng rộng của du_lieu_phut)."""
    phut = pd.to_datetime(nhom["phut"])
    gio = (phut.dt.hour + phut.dt.minute / 60).to_numpy()
    X = ma_tran_dac_trung(nhom[CAC_COT_CAM_BIEN].to_numpy(), gio)

    model = IsolationForest(
        n_estimators=settings.isolation_forest_n_estimators,
        contamination="auto",
        random_state=settings.isolation_forest_random_state,
        n_jobs=-1,
    ).fit(X)
    diem = np.sort(model.decision_function(X))
    if len(diem) > SO_DIEM_LUU_TOI_DA:
        diem = np.quantile(diem, np.linspace(0, 1, SO_DIEM_LUU_TOI_DA))

    gio_nguyen = gio.astype(int)
    ho_so_gio = {
        cot: {
            int(h): nhom.loc[gio_nguyen == h, [cot, f"{cot}__dl"]].to_numpy(dtype=np.float32)
            for h in np.unique(gio_nguyen)
        }
        for cot in CAC_COT_CAM_BIEN
    }
    return {
        "phien_ban": PHIEN_BAN_MODEL,
        "can_ho": str(vi_tri),
        "model": model,
        "cac_cot": CAC_COT_CAM_BIEN,
        "diem_huan_luyen": diem.astype(np.float64),
        "ho_so_gio": ho_so_gio,
        "so_phut_huan_luyen": len(nhom),
        "so_ngay_ho_so": (phut.max() - phut.min()).total_seconds() / 86400 + 1 / 1440,
        "tu": phut.min().isoformat(),
        "den": phut.max().isoformat(),
    }


def huan_luyen_theo_vi_tri(df: pd.DataFrame) -> pd.DataFrame:
    settings.model_dir.mkdir(parents=True, exist_ok=True)
    tong_ket = []
    for vi_tri, nhom in df.groupby("vi_tri"):
        if len(nhom) < settings.so_phut_toi_thieu_train:
            log.warning(
                "Vị trí '%s' chỉ có %d phút (< %d) -> BỎ QUA.", vi_tri, len(nhom), settings.so_phut_toi_thieu_train
            )
            tong_ket.append({"vi_tri": vi_tri, "so_phut": len(nhom), "da_train": False})
            continue
        goi = huan_luyen_1_vi_tri(str(vi_tri), nhom)
        duong_dan = settings.model_dir / f"{vi_tri}.joblib"
        joblib.dump(goi, duong_dan)
        log.info(
            "Train xong '%s': %d phút (%.1f ngày, %s -> %s), lưu tại %s",
            vi_tri,
            goi["so_phut_huan_luyen"],
            goi["so_ngay_ho_so"],
            goi["tu"],
            goi["den"],
            duong_dan.name,
        )
        tong_ket.append(
            {
                "vi_tri": vi_tri,
                "so_phut": len(nhom),
                "da_train": True,
                "so_ngay": round(goi["so_ngay_ho_so"], 2),
                "tu": goi["tu"],
                "den": goi["den"],
                "file_model": duong_dan.name,
            }
        )
    return pd.DataFrame(tong_ket)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )
    log.info("Đọc số đo gộp theo phút của %d ngày gần nhất ...", settings.so_ngay_ho_so)
    try:
        df = doc_phut(tao_engine(), so_gio=settings.so_ngay_ho_so * 24)
    except Exception as loi:
        log.error("Không đọc được dữ liệu: %s. Kiểm tra biến DB_* trong .env.", loi)
        sys.exit(1)
    log.info("Đọc được %d phút (mỗi dòng 1 vị trí × 1 phút), %d vị trí.", len(df), df["vi_tri"].nunique())
    df = lam_sach(df)
    if df.empty:
        log.error("Không có dữ liệu sau khi làm sạch -> dừng.")
        sys.exit(1)

    bang_tong_ket = huan_luyen_theo_vi_tri(df)
    duong_dan_bao_cao = settings.model_dir / "bao_cao_huan_luyen.csv"
    bang_tong_ket.to_csv(duong_dan_bao_cao, index=False, encoding="utf-8-sig")
    print("\n" + "=" * 60)
    print("TỔNG KẾT HUẤN LUYỆN")
    print("=" * 60)
    print(bang_tong_ket.to_string(index=False))
    print(f"\nBáo cáo: {duong_dan_bao_cao.name}  |  Model: {settings.model_dir}")


if __name__ == "__main__":
    main()
