"""
src/ml/sinh_du_lieu_baseline.py
================================
Sinh số đo BÌNH THƯỜNG (không có sự cố) theo PRD mục 6.2 cho 5 vị trí (0 = hành lang,
1-4 = căn hộ) × 4 cảm biến, mỗi giây một bản tin mỗi vị trí, ghi thẳng vào bảng
sensor_data_second (1 dòng/bản tin: temp_c, smoke_ppm, gas_lel, water_cm) với mốc thời gian
lùi về quá khứ. Dùng để train Isolation Forest (src/ml/train_isolation_forest.py)
mà không phải chạy simulator nhiều giờ.

Mỗi vị trí, mỗi cảm biến:
    giá trị = nền + dao động ngày/đêm + lệch nền chậm + nhiễu đo, không làm tròn, không cắt về >= 0
- dao động ngày/đêm: chỉ nhiệt độ, chênh cao nhất - thấp nhất 3.5 °C, cao nhất lúc 15:00 giờ VN;
- lệch nền chậm: AR(1) hằng số thời gian 30 phút, độ lệch chuẩn = "độ lệch chuẩn baseline" PRD 6.2;
- nhiễu đo: theo datasheet ở src/ml/nhieu_cam_bien.py (dùng chung với simulator), gồm cả số đo
  nhảy sai thỉnh thoảng của mực nước.
Mực nước lấy nền 0.2 cm, không lệch nền (sàn khô, khớp simulator; docs/detection_architecture.md
mục 3.4) thay vì nền 0.5 ± 0.2 cm của PRD.

Hai chế độ:
- mặc định: ghi số đo theo giây vào sensor_data_second, theo lô 20 phút bằng đúng câu INSERT
  của backend (src/services/sensor_data_second.py, received_at = now());
- --bang-phut: sinh theo giây cho --ngay ngày tròn trước hôm nay (giờ VN), gộp theo phút như
  hàm sensor_data_gop_phut() (src/sql/function_cron.sql) rồi ghi vào sensor_data_minute. Dùng
  để có hồ sơ nhiều ngày cho độ lạ theo giờ (docs/detection_architecture.md mục 4.4).
Khoảng thời gian đã có dữ liệu thì dừng, không ghi trùng.

Cách chạy (từ thư mục gốc dự án):
    python -m src.ml.sinh_du_lieu_baseline                       # 8 giờ gần nhất, seed 42
    python -m src.ml.sinh_du_lieu_baseline --bang-phut --ngay 7  # 7 ngày trước hôm nay
rồi:
    python -m src.ml.train_isolation_forest
"""

from __future__ import annotations

import argparse
import logging
import math
import sys
from datetime import UTC, datetime, timedelta, timezone

import numpy as np
from scipy.signal import lfilter
from sqlalchemy import create_engine, text

from src.config import get_settings
from src.ml.nhieu_cam_bien import them_nhieu
from src.services.sensor_data_second import (
    COT_DB,
    CUA_SO_GIAY,
    VI_TRI_HOP_LE,
    dong_ket_noi,
    ghi_xuong_db,
    mang_rong,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
log = logging.getLogger("sinh_du_lieu_baseline")

GIO_VN = 7 * 3600  # Asia/Ho_Chi_Minh, không có giờ mùa hè
HANG_SO_THOI_GIAN_GIAY = 30 * 60  # lệch nền chậm đổi trong khoảng 30 phút

# cột -> (nền, độ lệch chuẩn lệch nền chậm), theo PRD 6.2; nhiễu đo ở src/ml/nhieu_cam_bien.py
CAU_HINH: dict[str, tuple[float, float]] = {
    "nhiet_do_C": (27.0, 0.0),
    "khoi_ppm": (5.0, 1.5),
    "gas_pct_lel": (0.5, 0.3),
    "muc_nuoc_cm": (0.2, 0.0),
}
NHIET_CHENH_NGAY_DEM = 3.5  # °C, cao nhất - thấp nhất
NHIET_GIO_CAO_NHAT = 15.0  # giờ VN

# Mã cảm biến trong hạt giống ngẫu nhiên (số cũ của sensor_type, bảng `sensor` đã bỏ).
# Thứ tự: khói, gas, nhiệt độ, nước. Từ khi đổi nhiễu đo (04/12/2026), cùng --seed không còn ra
# đúng dữ liệu cũ.
MA_HAT_GIONG: dict[str, int] = {"khoi_ppm": 1, "gas_pct_lel": 2, "nhiet_do_C": 3, "muc_nuoc_cm": 4}


def sinh_chuoi(cot: str, giay_unix: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Chuỗi số đo của 1 cảm biến tại các mốc giây_unix (UTC)."""
    nen, lech_nen = CAU_HINH[cot]
    n = len(giay_unix)
    gia_tri = np.full(n, nen)

    if cot == "nhiet_do_C":
        gio_vn = ((giay_unix + GIO_VN) % 86400) / 3600.0
        gia_tri += NHIET_CHENH_NGAY_DEM / 2 * np.cos(2 * math.pi * (gio_vn - NHIET_GIO_CAO_NHAT) / 24)

    if lech_nen > 0:
        phi = math.exp(-1.0 / HANG_SO_THOI_GIAN_GIAY)
        dau = rng.normal(0.0, lech_nen)  # bắt đầu ở trạng thái dừng
        gia_tri += lfilter([math.sqrt(1 - phi * phi) * lech_nen], [1.0, -phi], rng.normal(0.0, 1.0, n), zi=[phi * dau])[
            0
        ]

    return them_nhieu(cot, gia_tri, rng)


def kiem_tra_truoc(tu: datetime, den: datetime) -> None:
    """Dừng nếu khoảng thời gian đã có số đo trong sensor_data_second."""
    engine = create_engine(get_settings().sensor_database_url, connect_args={"connect_timeout": 15})
    with engine.connect() as conn:
        da_co = conn.execute(
            text("SELECT count(*) FROM sensor_data_second WHERE created_at >= :tu AND created_at < :den"),
            {"tu": tu, "den": den},
        ).scalar()
    engine.dispose()
    if da_co:
        log.error(
            "sensor_data_second đã có %s số đo trong khoảng %s - %s: dừng để không ghi trùng.",
            da_co,
            tu.isoformat(),
            den.isoformat(),
        )
        sys.exit(1)


# Cột của sensor_data_minute (src/sql/create_table.sql) và kiểu mảng tương ứng; tên tham số = tên cột.
_COT_PHUT: dict[str, str] = {
    "apartment_id": "smallint",
    **{
        f"{db}_{hau_to}": ("smallint" if hau_to == "samples" else "real")
        for db in COT_DB
        for hau_to in ("min", "max", "avg", "std", "samples")
    },
    "minute_created": "smallint",
    "date_created": "date",
    "minute_received": "smallint",
    "date_received": "date",
}
_SQL_GHI_PHUT = text(
    f"INSERT INTO sensor_data_minute ({', '.join(_COT_PHUT)}) "
    f"SELECT * FROM unnest({', '.join(f'CAST(:{c} AS {k}[])' for c, k in _COT_PHUT.items())})"
)


def ghi_bang_phut(so_ngay: int, seed: int) -> None:
    """Sinh theo giây cho so_ngay ngày tròn trước hôm nay (giờ VN), gộp theo phút, ghi
    sensor_data_minute; mỗi ngày một câu INSERT."""
    vn = timezone(timedelta(seconds=GIO_VN))
    hom_nay = datetime.now(vn).date()
    ngay_dau = hom_nay - timedelta(days=so_ngay)
    tu = datetime.combine(ngay_dau, datetime.min.time(), tzinfo=vn)
    so_giay = so_ngay * 86400
    giay_unix = np.arange(so_giay, dtype=np.int64) + int(tu.timestamp())

    engine = create_engine(get_settings().sensor_database_url, connect_args={"connect_timeout": 15})
    with engine.connect() as conn:
        da_co = conn.execute(
            text("SELECT count(*) FROM sensor_data_minute WHERE date_created >= :tu AND date_created < :den"),
            {"tu": ngay_dau, "den": hom_nay},
        ).scalar()
    if da_co:
        engine.dispose()
        log.error(
            "sensor_data_minute đã có %s dòng từ %s tới trước %s: dừng để không ghi trùng.", da_co, ngay_dau, hom_nay
        )
        sys.exit(1)

    vi_tri_list = sorted(VI_TRI_HOP_LE, key=int)
    nhan = datetime.now(vn)
    phut_nhan = nhan.hour * 60 + nhan.minute
    gop: dict[tuple[str, str], tuple[np.ndarray, ...]] = {}  # (vị trí, cột) -> (min, max, tb, dl) theo phút
    for vi_tri in vi_tri_list:
        for cot, ma in MA_HAT_GIONG.items():
            x = sinh_chuoi(cot, giay_unix, np.random.default_rng([seed, int(vi_tri), ma, 1])).reshape(-1, 60)
            gop[(vi_tri, cot)] = (x.min(1), x.max(1), x.mean(1), x.std(1, ddof=1))

    log.info(
        "Ghi %d ngày × 1440 phút × %d vị trí vào sensor_data_minute (%s -> %s).",
        so_ngay,
        len(vi_tri_list),
        ngay_dau,
        hom_nay - timedelta(days=1),
    )
    try:
        for i in range(so_ngay):
            ngay = ngay_dau + timedelta(days=i)
            sl = slice(i * 1440, (i + 1) * 1440)
            tham_so: dict[str, list] = {c: [] for c in _COT_PHUT}  # mỗi dòng = 1 vị trí × 1 phút
            for vi_tri in vi_tri_list:
                tham_so["apartment_id"] += [VI_TRI_HOP_LE[vi_tri]] * 1440
                for db, cot in COT_DB.items():
                    mn, mx, tb, dl = gop[(vi_tri, cot)]
                    tham_so[f"{db}_min"] += mn[sl].tolist()
                    tham_so[f"{db}_max"] += mx[sl].tolist()
                    tham_so[f"{db}_avg"] += tb[sl].tolist()
                    tham_so[f"{db}_std"] += dl[sl].tolist()
                    tham_so[f"{db}_samples"] += [60] * 1440
                tham_so["minute_created"] += list(range(1440))
                tham_so["date_created"] += [ngay] * 1440
                tham_so["minute_received"] += [phut_nhan] * 1440
                tham_so["date_received"] += [nhan.date()] * 1440
            with engine.begin() as conn:
                conn.execute(_SQL_GHI_PHUT, tham_so)
            log.info("  ngày %s: %d dòng", ngay, len(tham_so["apartment_id"]))
    finally:
        engine.dispose()
    log.info("Xong. Train: python -m src.ml.train_isolation_forest")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--gio", type=float, default=8.0, help="Số giờ dữ liệu, tính lùi từ bây giờ (mặc định 8).")
    parser.add_argument("--bang-phut", action="store_true", help="Ghi gộp theo phút vào sensor_data_minute.")
    parser.add_argument("--ngay", type=int, default=7, help="Số ngày tròn trước hôm nay cho --bang-phut (mặc định 7).")
    parser.add_argument("--seed", type=int, default=42, help="Hạt giống ngẫu nhiên (mặc định 42).")
    args = parser.parse_args()
    if args.bang_phut:
        if not 1 <= args.ngay <= 31:
            parser.error("--ngay phải từ 1 đến 31.")
        ghi_bang_phut(args.ngay, args.seed)
        return
    if args.gio <= 0:
        parser.error("--gio phải lớn hơn 0.")

    den = datetime.now(UTC).replace(microsecond=0)
    so_giay = int(args.gio * 3600)
    tu = den - timedelta(seconds=so_giay)
    kiem_tra_truoc(tu, den)

    giay_unix = np.arange(so_giay, dtype=np.int64) + int(tu.timestamp())
    vi_tri_list = sorted(VI_TRI_HOP_LE, key=int)
    du_lieu = {
        (vi_tri, cot): sinh_chuoi(cot, giay_unix, np.random.default_rng([args.seed, int(vi_tri), ma]))
        for vi_tri in vi_tri_list
        for cot, ma in MA_HAT_GIONG.items()
    }
    log.info(
        "Ghi %d giây × %d vị trí = %d bản tin (4 cảm biến mỗi bản tin), %s → %s (UTC), lô %d phút.",
        so_giay,
        len(vi_tri_list),
        so_giay * len(vi_tri_list),
        tu.isoformat(),
        den.isoformat(),
        CUA_SO_GIAY // 60,
    )
    da_ghi = 0
    try:
        for dau in range(0, so_giay, CUA_SO_GIAY):
            cuoi = min(dau + CUA_SO_GIAY, so_giay)
            lo = mang_rong()  # 6 mảng song song, mỗi phần tử = 1 vị trí × 1 giây
            for i in range(dau, cuoi):
                thoi_diem = tu + timedelta(seconds=i)
                for vi_tri in vi_tri_list:
                    lo.apartment_id.append(VI_TRI_HOP_LE[vi_tri])
                    for cot_db, cot in COT_DB.items():
                        getattr(lo, cot_db).append(float(du_lieu[(vi_tri, cot)][i]))
                    lo.created_at.append(thoi_diem)
            ghi_xuong_db(lo)
            da_ghi += len(lo.created_at)
            log.info(
                "  lô %s: %d bản tin (tổng %d)", (tu + timedelta(seconds=dau)).isoformat(), len(lo.created_at), da_ghi
            )
    finally:
        dong_ket_noi()

    log.info("Xong: %d bản tin. Train: python -m src.ml.train_isolation_forest", da_ghi)


if __name__ == "__main__":
    main()
