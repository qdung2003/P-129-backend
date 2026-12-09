"""
src/ml/suc_khoe_cam_bien.py
============================
Sức khỏe cảm biến (docs/detection_architecture.md mục 4.4): thông báo bảo trì cho BQL,
KHÔNG nâng mức sự cố.

| Loại | Xét trên | Điều kiện |
|---|---|---|
| dung_so | bộ nhớ đệm (60 giây gần nhất) | mọi số đo bằng nhau, phủ >= 55 giây, có số đo ở >= 90% bản tin |
| dung_so | số đo gộp theo phút | độ lệch = 0 suốt >= 10 phút liên tiếp |
| mat_so_do | số đo gộp theo phút | > 10% số phút thiếu hoặc có < 54/60 số đo |
| khong_co_so_do | số đo gộp theo phút | vị trí có hồ sơ mà không có phút nào trong cửa sổ |
| nhieu_tang | phút + hồ sơ | trung vị độ lệch gấp > 2 lần trung vị trong hồ sơ |
| nen_troi | phút + hồ sơ | trung vị (trung bình phút - trung bình hồ sơ cùng giờ) / độ phân tán > 3 |

Giá trị ở biên dải đo (<= 0, ví dụ nước 0 cm ở sàn khô) không tính là đứng số.
Cửa sổ kết thúc ở phút mới nhất có trong database (số đo lên database theo lô 20 phút), nên
độ trễ lưu không bị tính là mất số đo.

Cách chạy: python -m src.ml.suc_khoe_cam_bien [--gio 6]
API (BQL): GET /api/v1/telemetry/suc_khoe
"""

from __future__ import annotations

import argparse
from datetime import timedelta

import numpy as np
import pandas as pd
from pydantic import BaseModel

from src.agents.tools.isolation_forest import CAC_COT_CAM_BIEN, DO_LECH_SAN, TEN_CAM_BIEN
from src.services.sensor_data_second import COT_DB, Mang

COT_DB_THEO_SCHEMA = {cot: cot_db for cot_db, cot in COT_DB.items()}  # nhiet_do_C -> temp_c, ...

SO_MAU_MOI_PHUT = 60
TY_LE_DU_MAU = 0.9  # phút có < 54 số đo là thiếu
TY_LE_THIEU_TOI_DA = 0.10
SO_PHUT_DUNG_SO = 10
GIAY_DUNG_SO = 60
TY_LE_NHIEU_TOI_DA = 2.0
Z_TROI_TOI_DA = 3.0


class ThongBaoBaoTri(BaseModel):
    vi_tri: str
    cam_bien: str  # cột cảm biến, "tat_ca" nếu cả vị trí
    loai: str  # dung_so | mat_so_do | khong_co_so_do | nhieu_tang | nen_troi
    noi_dung: str


def _ten(cot: str) -> str:
    return TEN_CAM_BIEN.get(cot, cot).capitalize()


def kiem_tra_dung_so_bo_dem(mang: Mang) -> list[ThongBaoBaoTri]:
    """Đứng số trên bộ nhớ đệm (6 mảng song song, mỗi phần tử một bản tin): 60 giây gần nhất
    của một cảm biến ở một vị trí chỉ có một giá trị."""
    theo_vi_tri: dict[int, list[int]] = {}  # apartment_id -> chỉ số các bản tin trong mảng
    for i, vi in enumerate(mang.apartment_id):
        theo_vi_tri.setdefault(vi, []).append(i)

    thong_bao = []
    for vi, chi_so in sorted(theo_vi_tri.items()):
        moi_nhat = max(mang.created_at[i] for i in chi_so)
        gan = [i for i in chi_so if mang.created_at[i] >= moi_nhat - timedelta(seconds=GIAY_DUNG_SO)]
        for cot in CAC_COT_CAM_BIEN:
            mang_cot = getattr(mang, COT_DB_THEO_SCHEMA[cot])
            co_so = [i for i in gan if mang_cot[i] is not None]  # None = đầu dò hỏng trong bản tin
            # Đầu dò hỏng ở nhiều bản tin: đó là mất số đo (mat_so_do), vài số đo còn lại trùng nhau
            # không đủ để kết luận đứng số.
            if not co_so or len(co_so) < TY_LE_DU_MAU * len(gan):
                continue
            phu = (moi_nhat - min(mang.created_at[i] for i in co_so)).total_seconds()
            if phu < GIAY_DUNG_SO - 5:
                continue
            gia_tri = {mang_cot[i] for i in co_so}
            if len(gia_tri) == 1 and next(iter(gia_tri)) > 0:
                vi_tri = str(vi)
                thong_bao.append(
                    ThongBaoBaoTri(
                        vi_tri=vi_tri,
                        cam_bien=cot,
                        loai="dung_so",
                        noi_dung=f"{_ten(cot)} vị trí {vi_tri} trả đúng {next(iter(gia_tri)):g} suốt "
                        f"{phu:.0f} giây gần nhất: kiểm tra cảm biến.",
                    )
                )
    return thong_bao


def _chuoi_dai_nhat(mat_na: np.ndarray) -> int:
    dai = dai_nhat = 0
    for co in mat_na:
        dai = dai + 1 if co else 0
        dai_nhat = max(dai_nhat, dai)
    return dai_nhat


def danh_gia_tu_phut(df: pd.DataFrame, goi_theo_vi_tri: dict[str, dict], so_gio: float = 6) -> list[ThongBaoBaoTri]:
    """df: số đo gộp theo phút dạng rộng (src/ml/du_lieu_phut.py); goi_theo_vi_tri: gói hồ sơ
    (src/ml/train_isolation_forest.py) của các vị trí đã có."""
    thong_bao: list[ThongBaoBaoTri] = []
    if df.empty:
        return [
            ThongBaoBaoTri(
                vi_tri=v,
                cam_bien="tat_ca",
                loai="khong_co_so_do",
                noi_dung=f"Vị trí {v} không có số đo nào trong {so_gio:g} giờ qua.",
            )
            for v in sorted(goi_theo_vi_tri)
        ]

    den = pd.to_datetime(df["phut"]).max()
    tu = den - pd.Timedelta(hours=so_gio)
    gan_day = df[pd.to_datetime(df["phut"]) > tu]

    for vi_tri in sorted(set(goi_theo_vi_tri) | set(df["vi_tri"])):
        nhom = gan_day[gan_day["vi_tri"] == vi_tri].sort_values("phut")
        if nhom.empty:
            thong_bao.append(
                ThongBaoBaoTri(
                    vi_tri=vi_tri,
                    cam_bien="tat_ca",
                    loai="khong_co_so_do",
                    noi_dung=f"Vị trí {vi_tri} không có số đo nào trong {so_gio:g} giờ tính tới {den:%H:%M}.",
                )
            )
            continue
        phut = pd.to_datetime(nhom["phut"])
        so_phut_ky_vong = int((den - max(phut.min(), tu)).total_seconds() // 60) + 1
        goi = goi_theo_vi_tri.get(vi_tri)

        for cot in CAC_COT_CAM_BIEN:
            tb, dl, n = nhom[cot].to_numpy(), nhom[f"{cot}__dl"].to_numpy(), nhom[f"{cot}__n"].to_numpy()

            so_phut_du = int((n >= SO_MAU_MOI_PHUT * TY_LE_DU_MAU).sum())
            ty_le_thieu = 1 - so_phut_du / so_phut_ky_vong
            if ty_le_thieu > TY_LE_THIEU_TOI_DA:
                thong_bao.append(
                    ThongBaoBaoTri(
                        vi_tri=vi_tri,
                        cam_bien=cot,
                        loai="mat_so_do",
                        noi_dung=f"{_ten(cot)} vị trí {vi_tri} thiếu số đo ở {ty_le_thieu:.0%} số phút "
                        f"trong {so_gio:g} giờ qua: kiểm tra kết nối, nguồn.",
                    )
                )

            dung = _chuoi_dai_nhat((np.nan_to_num(dl, nan=1.0) == 0) & (tb > 0) & (n > 1))
            if dung >= SO_PHUT_DUNG_SO:
                thong_bao.append(
                    ThongBaoBaoTri(
                        vi_tri=vi_tri,
                        cam_bien=cot,
                        loai="dung_so",
                        noi_dung=f"{_ten(cot)} vị trí {vi_tri} không đổi giá trị suốt {dung} phút liên tiếp: "
                        "kiểm tra cảm biến.",
                    )
                )

            if goi is None:
                continue
            ho_so = goi["ho_so_gio"].get(cot, {})
            tat_ca_dl = np.concatenate([a[:, 1] for a in ho_so.values()]) if ho_so else np.array([])
            dl_ho_so = float(np.nanmedian(tat_ca_dl)) if tat_ca_dl.size else float("nan")
            dl_gan = float(np.nanmedian(dl)) if np.isfinite(dl).any() else float("nan")
            if (
                np.isfinite(dl_ho_so)
                and dl_ho_so > 0
                and np.isfinite(dl_gan)
                and dl_gan > TY_LE_NHIEU_TOI_DA * dl_ho_so
            ):
                thong_bao.append(
                    ThongBaoBaoTri(
                        vi_tri=vi_tri,
                        cam_bien=cot,
                        loai="nhieu_tang",
                        noi_dung=f"{_ten(cot)} vị trí {vi_tri} nhiễu gấp {dl_gan / dl_ho_so:.1f} lần bình thường "
                        f"(độ lệch trong phút {dl_gan:.3g} so với {dl_ho_so:.3g}): kiểm tra cảm biến.",
                    )
                )

            z, lech = [], []
            for t, gia_tri in zip(phut, tb, strict=True):
                gio = ho_so.get(int(t.hour))
                if gio is None or len(gio) < 2 or not np.isfinite(gia_tri):  # NaN = đầu dò hỏng cả phút
                    continue
                tb_gio = float(np.mean(gio[:, 0]))
                phan_tan = max(float(np.std(gio[:, 0])), DO_LECH_SAN[cot])
                z.append((gia_tri - tb_gio) / phan_tan)
                lech.append(gia_tri - tb_gio)
            if z and abs(float(np.median(z))) > Z_TROI_TOI_DA:
                huong = "lên" if np.median(z) > 0 else "xuống"
                thong_bao.append(
                    ThongBaoBaoTri(
                        vi_tri=vi_tri,
                        cam_bien=cot,
                        loai="nen_troi",
                        noi_dung=f"{_ten(cot)} vị trí {vi_tri} trôi {huong} khoảng {abs(float(np.median(lech))):.3g} "
                        f"so với hồ sơ cùng giờ trong {so_gio:g} giờ qua: kiểm tra, hiệu chuẩn lại.",
                    )
                )
    return thong_bao


def kiem_tra_suc_khoe(so_gio: float = 6) -> list[ThongBaoBaoTri]:
    """Gộp kiểm tra trên bộ nhớ đệm và trên database. Đọc database: chạy ngoài event loop."""
    from src.agents.nodes.detect_anomaly import lay_quan_ly_model
    from src.ml.du_lieu_phut import doc_phut, tao_engine
    from src.services.sensor_data_second import lay_bo_dem

    quan_ly = lay_quan_ly_model()
    # Học máy chế độ thủ công nên lúc khởi động chưa nạp hồ sơ. BQL gọi kiểm tra là yêu cầu chủ động
    # (như chay_hoc_may=true ở detect_anomaly.tinh_do_la): chưa có thì nạp, nếu không nhiễu tăng,
    # nền trôi và vị trí mất hẳn số đo bị bỏ qua mà kết quả vẫn trông như "không có thông báo".
    if not quan_ly._models:
        quan_ly.nap_lai_tat_ca()
    goi_theo_vi_tri = {v: g for v in list(quan_ly._models) if (g := quan_ly.lay_goi(v)) is not None}
    engine = tao_engine()
    try:
        df = doc_phut(engine, so_gio)
    finally:
        engine.dispose()
    return kiem_tra_dung_so_bo_dem(lay_bo_dem().ban_sao()) + danh_gia_tu_phut(df, goi_theo_vi_tri, so_gio)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--gio", type=float, default=6.0, help="Số giờ gần nhất để xét (mặc định 6).")
    args = parser.parse_args()
    thong_bao = kiem_tra_suc_khoe(args.gio)
    if not thong_bao:
        print("Không có thông báo bảo trì.")
    for tb in thong_bao:
        print(f"[{tb.loai}] {tb.noi_dung}")


if __name__ == "__main__":
    main()
