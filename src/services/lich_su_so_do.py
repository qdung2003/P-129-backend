"""Lịch sử số đo của một vị trí theo khoảng thời gian, cho trang Lịch sử cảm biến của BQL.

Ba nguồn (lịch dọn dữ liệu: backend/src/sql/function_cron.sql):
- sensor_data_second: từng số đo, giữ từ 00:00 hôm qua (giờ Việt Nam), tức luôn phủ 24 giờ gần nhất;
- sensor_data_minute: gộp theo phút (min / max / avg), giữ 1-2 tháng, chỉ có các ngày đã qua;
- 6 mảng trong RAM backend (sensor_data_second.lay_bo_dem): số đo chưa ghi DB (tới 20 phút) và khung vừa ghi.

Độ phân giải theo khoảng (KHOANG): 1 giờ → từng số đo; 24 giờ → mỗi phút; 7 ngày → mỗi 10 phút. Dòng gộp lấy
giá trị CAO NHẤT của từng cảm biến trong mốc đó: cháy, khói, gas, ngập đều là số đo tăng, trung bình sẽ làm mất
các đỉnh ngắn (T2 chỉ kéo dài vài giây). Lấy max nên một số đo có ở hai nguồn (RAM và DB, bảng giây và bảng
phút) không làm sai kết quả. DB lỗi thì trả phần trong RAM, kèm cờ chi_trong_bo_nho.

DB không lưu kết quả T1/T2/T3 của từng số đo: chỉ dòng từng số đo trùng với số đo vừa nhận trong
so_do_gan_nhat (200 số đo mới nhất mỗi vị trí) có kèm ket_qua_rule, như /telemetry/moi_nhat.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from src.config import get_settings
from src.services import so_do_gan_nhat
from src.services.sensor_data_second import (
    COT_DB,
    VI_TRI_HOP_LE,
    _doc_thoi_gian,
    lay_bo_dem,
    lay_engine,
    mo_ta_loi_db,
)

log = logging.getLogger(__name__)

GIO_VIET_NAM = ZoneInfo("Asia/Ho_Chi_Minh")


class KhoangLichSu(NamedTuple):
    giay: int  # độ dài khoảng tính tới hiện tại
    gop_giay: int  # độ phân giải: 1 = từng số đo, còn lại = mốc gộp (giá trị cao nhất trong mốc)


KHOANG: dict[str, KhoangLichSu] = {
    "1h": KhoangLichSu(3600, 1),
    "24h": KhoangLichSu(24 * 3600, 60),
    "7d": KhoangLichSu(7 * 24 * 3600, 600),
}

# Cột DB → tên trường trả về (cùng dạng so_do_gan_nhat / sensor_data_second.doc_so_do_gan_nhat).
TEN_TRUONG: dict[str, str] = {"temp_c": "nhiet_do", "smoke_ppm": "khoi", "gas_lel": "gas", "water_cm": "nuoc"}
# Cột DuLieuCamBien (6 mảng trong RAM) → tên trường trả về.
_TRUONG_TU_BO_DEM = {cot: TEN_TRUONG[cot_db] for cot_db, cot in COT_DB.items()}

# Một mốc: thời điểm (đầu mốc khi gộp) → {nhiet_do, khoi, gas, nuoc}; đầu dò hỏng cả mốc = None.
SoDo = dict[datetime, dict[str, float | None]]

_SQL_TUNG_SO_DO = text(
    "SELECT created_at AS moc, temp_c, smoke_ppm, gas_lel, water_cm FROM sensor_data_second "
    "WHERE apartment_id = :vi_tri AND created_at >= :tu"
)

# Gộp theo mốc `buoc` (date_bin, gốc 2000-01-01 UTC: mốc 1 / 10 phút trùng nhau ở mọi múi giờ lệch giờ chẵn).
# Bảng phút: lấy *_max, thời điểm phút là giờ Việt Nam (date_created + minute_created). date_created >= :ngay_tu
# để dùng khóa chính (apartment_id, date_created, minute_created).
_SQL_GOP = text("""
    SELECT date_bin(CAST(:buoc AS interval), so_do.luc, TIMESTAMPTZ '2000-01-01 00:00:00+00') AS moc,
           max(so_do.temp_c) AS temp_c, max(so_do.smoke_ppm) AS smoke_ppm,
           max(so_do.gas_lel) AS gas_lel, max(so_do.water_cm) AS water_cm
    FROM (
        SELECT s.created_at AS luc, s.temp_c, s.smoke_ppm, s.gas_lel, s.water_cm
        FROM   sensor_data_second AS s
        WHERE  s.apartment_id = :vi_tri AND s.created_at >= :tu
        UNION ALL
        SELECT (m.date_created + make_interval(mins => m.minute_created)) AT TIME ZONE 'Asia/Ho_Chi_Minh',
               m.temp_c_max, m.smoke_ppm_max, m.gas_lel_max, m.water_cm_max
        FROM   sensor_data_minute AS m
        WHERE  m.apartment_id = :vi_tri AND m.date_created >= :ngay_tu
    ) AS so_do
    WHERE  so_do.luc >= :tu
    GROUP  BY 1
""")


def _so(gia_tri: Any) -> float | None:
    # Cột REAL (float4) đọc ra có đuôi nhị phân (25.100000381...): làm tròn cho bảng và CSV.
    return None if gia_tri is None else round(float(gia_tri), 3)


def doc_db(vi_tri: int, tu: datetime, gop_giay: int) -> SoDo:
    """Số đo của vị trí từ `tu` trong DB; gop_giay > 1 thì gộp theo mốc (giá trị cao nhất)."""
    if gop_giay == 1:
        cau, tham_so = _SQL_TUNG_SO_DO, {"vi_tri": vi_tri, "tu": tu}
    else:
        ngay_tu = tu.astimezone(GIO_VIET_NAM).date()
        cau, tham_so = _SQL_GOP, {"vi_tri": vi_tri, "tu": tu, "ngay_tu": ngay_tu, "buoc": timedelta(seconds=gop_giay)}
    with lay_engine().connect() as conn:
        dong = conn.execute(cau, tham_so).mappings().all()
    return {r["moc"].astimezone(UTC): {ten: _so(r[cot]) for cot, ten in TEN_TRUONG.items()} for r in dong}


def _moc(thoi_diem: datetime, gop_giay: int) -> datetime:
    if gop_giay == 1:
        return thoi_diem
    return datetime.fromtimestamp(thoi_diem.timestamp() // gop_giay * gop_giay, UTC)


def _gop_vao(dich: SoDo, moc: datetime, gia_tri: dict[str, float | None]) -> None:
    """Giá trị cao nhất của từng cảm biến trong mốc; None (đầu dò hỏng) không che giá trị có thật."""
    cu = dich.setdefault(moc, dict.fromkeys(TEN_TRUONG.values()))
    for ten, v in gia_tri.items():
        if v is not None and (cu[ten] is None or v > cu[ten]):
            cu[ten] = v


def _ket_qua_rule_vua_nhan(can_ho: str) -> dict[datetime, dict[str, Any]]:
    """Kết quả T1/T2/T3 của các số đo vừa nhận (so_do_gan_nhat), theo thời điểm số đo."""
    ket_qua: dict[datetime, dict[str, Any]] = {}
    for dong in so_do_gan_nhat.moi_nhat(can_ho, so_do_gan_nhat.SO_DONG_TOI_DA):
        if dong.get("ket_qua_rule") is None:
            continue
        try:
            ket_qua[_doc_thoi_gian(dong["thoi_gian"])] = dong["ket_qua_rule"]
        except ValueError:
            continue
    return ket_qua


def doc_lich_su(
    can_ho: str,
    khoang: str,
    *,
    now: datetime | None = None,
    doc: Callable[[int, datetime, int], SoDo] = doc_db,
) -> dict[str, Any]:
    """Lịch sử `khoang` ("1h" | "24h" | "7d") của vị trí `can_ho` ("0"-"4"), mới nhất trước."""
    cau_hinh = KHOANG[khoang]
    vi_tri = VI_TRI_HOP_LE[can_ho]
    now = now or datetime.now(UTC)
    tu = now - timedelta(seconds=cau_hinh.giay)

    ket_qua: SoDo = {}
    chi_trong_bo_nho = False
    if not get_settings().db_host:
        chi_trong_bo_nho = True
    else:
        try:
            for moc, gia_tri in doc(vi_tri, tu, cau_hinh.gop_giay).items():
                _gop_vao(ket_qua, moc, gia_tri)
        except SQLAlchemyError as exc:
            log.warning("Không đọc được lịch sử số đo của vị trí %s: %s", can_ho, mo_ta_loi_db(exc))
            chi_trong_bo_nho = True

    for thoi_diem, gia_tri in lay_bo_dem().so_do_vi_tri(vi_tri, now):
        if thoi_diem >= tu:
            _gop_vao(
                ket_qua,
                _moc(thoi_diem, cau_hinh.gop_giay),
                {_TRUONG_TU_BO_DEM[cot]: _so(v) for cot, v in gia_tri.items()},
            )

    ket_qua_rule = _ket_qua_rule_vua_nhan(can_ho) if cau_hinh.gop_giay == 1 else {}
    du_lieu = []
    for moc, gia_tri in sorted(ket_qua.items(), key=lambda muc: muc[0], reverse=True):
        dong = {"id": f"{can_ho}:{moc.isoformat()}", "can_ho": can_ho, "thoi_gian": moc.isoformat(), **gia_tri}
        if moc in ket_qua_rule:
            dong["ket_qua_rule"] = ket_qua_rule[moc]
        du_lieu.append(dong)
    return {
        "khoang": khoang,
        "gop_giay": cau_hinh.gop_giay,
        "tu": tu.isoformat(),
        "chi_trong_bo_nho": chi_trong_bo_nho,
        "du_lieu": du_lieu,
    }
