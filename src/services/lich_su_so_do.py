"""Lịch sử số đo của một vị trí theo khoảng thời gian, cho trang Lịch sử cảm biến của BQL.

Ba nguồn số đo (lịch dọn dữ liệu: backend/src/sql/function_cron.sql):
- sensor_data_second: từng số đo, giữ từ 00:00 hôm qua (giờ Việt Nam), tức luôn phủ 24 giờ gần nhất;
- sensor_data_minute: gộp theo phút (min / max / avg), giữ 1-2 tháng, chỉ có các ngày đã qua;
- 6 mảng trong RAM backend (sensor_data_second.lay_bo_dem): số đo chưa ghi DB (tới 20 phút) và khung vừa ghi.

Độ phân giải theo khoảng (KHOANG): 1 giờ → từng số đo; 24 giờ → mỗi phút; 7 ngày → mỗi 10 phút. Dòng gộp lấy
giá trị CAO NHẤT của từng cảm biến trong mốc đó: cháy, khói, gas, ngập đều là số đo tăng, trung bình sẽ làm mất
các đỉnh ngắn (T2 chỉ kéo dài vài giây). Lấy max nên một số đo có ở hai nguồn (RAM và DB, bảng giây và bảng
phút) không làm sai kết quả. DB lỗi thì trả phần trong RAM, kèm cờ chi_trong_bo_nho.

Mức cảnh báo của dòng (muc_canh_bao, 0-4): nhãn cao nhất trong 8 nhãn T1/T2/T3 của số đo, tức đúng muc_rule
bộ phát hiện đã tính lúc nhận (muc_rule = max của 4 cảm biến, mỗi cảm biến = max(threshold, speed)). Dòng gộp
lấy nhãn cao nhất trong mốc. Nhãn ở incident_second và 10 mảng nhãn trong RAM (agents/tools/mang_nhan.py):
mỗi bản tin có 1 dòng nhãn, nhãn null (cảm biến lỗi) bị bỏ qua khi lấy cao nhất. Số đo không có dòng nhãn
(dữ liệu trước khi 10 mảng ghi mọi bản tin) là mức 0 (An toàn). Bảng nhãn giữ cùng thời gian với
sensor_data_second: mốc chỉ còn trong sensor_data_minute (cũ hơn 00:00 hôm qua) không còn nhãn để phân biệt
"an toàn" với "đã xóa" → muc_canh_bao = None.
Giới hạn: nhãn không phân biệt An toàn với "chưa đủ dữ liệu T3"; cảm biến đang giữ mức khi mất đầu dò có
nhãn null nên không góp vào mức của dòng.

Dòng từng số đo trùng với số đo vừa nhận trong so_do_gan_nhat (200 số đo mới nhất mỗi vị trí) kèm thêm
ket_qua_rule đầy đủ, như /telemetry/moi_nhat.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from src.agents.tools.mang_nhan import CAM_BIEN, lay_bo_dem_nhan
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
# 8 mảng / cột nhãn: <cảm biến>_threshold, <cảm biến>_speed (incident_second, mang_nhan).
_COT_NHAN = tuple(f"{ten}_{duong}" for ten in CAM_BIEN for duong in ("threshold", "speed"))

# Một mốc: thời điểm (đầu mốc khi gộp) → {nhiet_do, khoi, gas, nuoc}; đầu dò hỏng cả mốc = None.
SoDo = dict[datetime, dict[str, float | None]]


class KetQuaDb(NamedTuple):
    so_do: SoDo
    # Mốc có số đo trong sensor_data_second: bảng nhãn còn phủ mốc này (cùng lịch xóa).
    moc_co_nhan: set[datetime]
    # Mốc → nhãn cao nhất trong incident_second (bỏ nhãn null; mốc chỉ có nhãn null thì không có).
    muc: dict[datetime, int]


_SQL_TUNG_SO_DO = text(
    "SELECT created_at AS moc, temp_c, smoke_ppm, gas_lel, water_cm FROM sensor_data_second "
    "WHERE apartment_id = :vi_tri AND created_at >= :tu"
)

# Gộp theo mốc `buoc` (date_bin, gốc 2000-01-01 UTC: mốc 1 / 10 phút trùng nhau ở mọi múi giờ lệch giờ chẵn).
# Bảng phút: lấy *_max, thời điểm phút là giờ Việt Nam (date_created + minute_created). date_created >= :ngay_tu
# để dùng khóa chính (apartment_id, date_created, minute_created). co_tung_so_do: mốc có số đo ở bảng giây.
_SQL_GOP = text("""
    SELECT date_bin(CAST(:buoc AS interval), so_do.luc, TIMESTAMPTZ '2000-01-01 00:00:00+00') AS moc,
           max(so_do.temp_c) AS temp_c, max(so_do.smoke_ppm) AS smoke_ppm,
           max(so_do.gas_lel) AS gas_lel, max(so_do.water_cm) AS water_cm,
           bool_or(so_do.tu_bang_giay) AS co_tung_so_do
    FROM (
        SELECT s.created_at AS luc, s.temp_c, s.smoke_ppm, s.gas_lel, s.water_cm, TRUE AS tu_bang_giay
        FROM   sensor_data_second AS s
        WHERE  s.apartment_id = :vi_tri AND s.created_at >= :tu
        UNION ALL
        SELECT (m.date_created + make_interval(mins => m.minute_created)) AT TIME ZONE 'Asia/Ho_Chi_Minh',
               m.temp_c_max, m.smoke_ppm_max, m.gas_lel_max, m.water_cm_max, FALSE
        FROM   sensor_data_minute AS m
        WHERE  m.apartment_id = :vi_tri AND m.date_created >= :ngay_tu
    ) AS so_do
    WHERE  so_do.luc >= :tu
    GROUP  BY 1
""")

_NHAN_CAO_NHAT = f"GREATEST({', '.join(_COT_NHAN)})"

_SQL_NHAN_TUNG_SO_DO = text(
    f"SELECT created_at AS moc, {_NHAN_CAO_NHAT} AS muc FROM incident_second "
    "WHERE apartment_id = :vi_tri AND created_at >= :tu"
)

_SQL_NHAN_GOP = text(
    "SELECT date_bin(CAST(:buoc AS interval), created_at, TIMESTAMPTZ '2000-01-01 00:00:00+00') AS moc, "
    f"max({_NHAN_CAO_NHAT}) AS muc FROM incident_second "
    "WHERE apartment_id = :vi_tri AND created_at >= :tu GROUP BY 1"
)


def _so(gia_tri: Any) -> float | None:
    # Cột REAL (float4) đọc ra có đuôi nhị phân (25.100000381...): làm tròn cho bảng và CSV.
    return None if gia_tri is None else round(float(gia_tri), 3)


def doc_db(vi_tri: int, tu: datetime, gop_giay: int) -> KetQuaDb:
    """Số đo và nhãn của vị trí từ `tu` trong DB; gop_giay > 1 thì gộp theo mốc (giá trị cao nhất)."""
    if gop_giay == 1:
        tham_so: dict[str, Any] = {"vi_tri": vi_tri, "tu": tu}
        cau_so_do, cau_nhan = _SQL_TUNG_SO_DO, _SQL_NHAN_TUNG_SO_DO
    else:
        buoc = timedelta(seconds=gop_giay)
        tham_so = {"vi_tri": vi_tri, "tu": tu, "ngay_tu": tu.astimezone(GIO_VIET_NAM).date(), "buoc": buoc}
        cau_so_do, cau_nhan = _SQL_GOP, _SQL_NHAN_GOP
    with lay_engine().connect() as conn:
        dong_so_do = conn.execute(cau_so_do, tham_so).mappings().all()
        dong_nhan = conn.execute(cau_nhan, tham_so).mappings().all()
    so_do = {r["moc"].astimezone(UTC): {ten: _so(r[cot]) for cot, ten in TEN_TRUONG.items()} for r in dong_so_do}
    moc_co_nhan = {r["moc"].astimezone(UTC) for r in dong_so_do if r.get("co_tung_so_do", True)}
    # GREATEST / max bỏ qua NULL; mọi nhãn của mốc đều NULL (cảm biến lỗi) thì muc = NULL → bỏ.
    muc = {r["moc"].astimezone(UTC): int(r["muc"]) for r in dong_nhan if r["muc"] is not None}
    return KetQuaDb(so_do, moc_co_nhan, muc)


def _moc(thoi_diem: datetime, gop_giay: int) -> datetime:
    # Luôn UTC: số đo MQTT có thể mang múi +07:00, cùng thời điểm với dòng DB nhưng chuỗi ISO khác.
    if gop_giay == 1:
        return thoi_diem.astimezone(UTC)
    return datetime.fromtimestamp(thoi_diem.timestamp() // gop_giay * gop_giay, UTC)


def _gop_vao(dich: SoDo, moc: datetime, gia_tri: dict[str, float | None]) -> None:
    """Giá trị cao nhất của từng cảm biến trong mốc; None (đầu dò hỏng) không che giá trị có thật."""
    cu = dich.setdefault(moc, dict.fromkeys(TEN_TRUONG.values()))
    for ten, v in gia_tri.items():
        if v is not None and (cu[ten] is None or v > cu[ten]):
            cu[ten] = v


def _gop_muc(dich: dict[datetime, int], moc: datetime, muc: int) -> None:
    dich[moc] = max(dich.get(moc, 0), muc)


def _nhan_trong_bo_nho(vi_tri: int, tu: datetime) -> list[tuple[datetime, int]]:
    """(thời điểm, nhãn cao nhất) của các số đo có nhãn trong RAM (chưa ghi hoặc vừa ghi incident_second).
    Nhãn null (cảm biến lỗi) bị bỏ qua; số đo chỉ có nhãn null thì không có mức."""
    mang = lay_bo_dem_nhan().ban_sao()
    cot_nhan = [getattr(mang, cot) for cot in _COT_NHAN]
    ket_qua = []
    for i, (vi_tri_i, thoi_diem) in enumerate(zip(mang.apartment_id, mang.created_at, strict=True)):
        if vi_tri_i != vi_tri or thoi_diem < tu:
            continue
        nhan = [cot[i] for cot in cot_nhan if cot[i] is not None]
        if nhan:
            ket_qua.append((thoi_diem, max(nhan)))
    return ket_qua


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
    doc: Callable[[int, datetime, int], KetQuaDb] = doc_db,
) -> dict[str, Any]:
    """Lịch sử `khoang` ("1h" | "24h" | "7d") của vị trí `can_ho` ("0"-"4"), mới nhất trước."""
    cau_hinh = KHOANG[khoang]
    gop_giay = cau_hinh.gop_giay
    vi_tri = VI_TRI_HOP_LE[can_ho]
    now = now or datetime.now(UTC)
    tu = now - timedelta(seconds=cau_hinh.giay)

    so_do: SoDo = {}
    moc_co_nhan: set[datetime] = set()
    muc: dict[datetime, int] = {}
    chi_trong_bo_nho = False
    if not get_settings().db_host:
        chi_trong_bo_nho = True
    else:
        try:
            tu_db = doc(vi_tri, tu, gop_giay)
        except SQLAlchemyError as exc:
            log.warning("Không đọc được lịch sử số đo của vị trí %s: %s", can_ho, mo_ta_loi_db(exc))
            chi_trong_bo_nho = True
        else:
            for moc, gia_tri in tu_db.so_do.items():
                _gop_vao(so_do, moc, gia_tri)
            moc_co_nhan |= tu_db.moc_co_nhan
            for moc, muc_moc in tu_db.muc.items():
                _gop_muc(muc, moc, muc_moc)

    for thoi_diem, gia_tri in lay_bo_dem().so_do_vi_tri(vi_tri, now):
        if thoi_diem >= tu:
            moc = _moc(thoi_diem, gop_giay)
            _gop_vao(so_do, moc, {_TRUONG_TU_BO_DEM[cot]: _so(v) for cot, v in gia_tri.items()})
            moc_co_nhan.add(moc)
    for thoi_diem, muc_so_do in _nhan_trong_bo_nho(vi_tri, tu):
        _gop_muc(muc, _moc(thoi_diem, gop_giay), muc_so_do)

    ket_qua_rule = _ket_qua_rule_vua_nhan(can_ho) if gop_giay == 1 else {}
    du_lieu = []
    for moc, gia_tri in sorted(so_do.items(), key=lambda muc_so_do: muc_so_do[0], reverse=True):
        dong = {
            "id": f"{can_ho}:{moc.isoformat()}",
            "can_ho": can_ho,
            "thoi_gian": moc.isoformat(),
            **gia_tri,
            "muc_canh_bao": muc.get(moc, 0) if moc in moc_co_nhan else None,
        }
        if moc in ket_qua_rule:
            dong["ket_qua_rule"] = ket_qua_rule[moc]
        du_lieu.append(dong)
    return {
        "khoang": khoang,
        "gop_giay": gop_giay,
        "tu": tu.isoformat(),
        "chi_trong_bo_nho": chi_trong_bo_nho,
        "du_lieu": du_lieu,
    }
