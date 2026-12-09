"""
src/agents/tools/mang_nhan.py
=============================
Nhãn sự cố theo bảng T1/T2/T3, giữ trong bộ nhớ backend dưới 10 mảng song song: apartment_id,
created_at và 8 mảng nhãn (4 cảm biến × 2 đường). Phần tử i của cả 10 mảng là một số đo:

    apartment_id[i]  created_at[i]
    temp_threshold[i]  temp_speed[i]  smoke_threshold[i]  smoke_speed[i]
    gas_threshold[i]   gas_speed[i]   water_threshold[i]  water_speed[i]

- <cảm biến>_threshold: mức 0-4 của đường T1 + T3 (giá trị hiện tại giữ đủ thời gian T3).
- <cảm biến>_speed: mức 0-4 của đường T2 + T3 (hiệu hai trung bình T3 số đo, trừ nhiễu).

Mức lấy từ rule_threshold.kiem_tra_rule. Chỉ thêm phần tử khi ít nhất 1 trong 8 loại có mức
>= 1 (các loại không có sự cố ghi 0); số đo cả 8 loại = 0 thì không thêm. Không có end_at: mỗi
phần tử là một số đo, cùng created_at với 6 mảng số đo. Vị trí ngoài 0-4 bỏ qua (apartment_id:
0 = hành lang chung, 1-4 = căn hộ).

Thêm và xóa định kỳ như 6 mảng số đo (sensor_data_second.py). Worker thức dậy ở các mốc tròn T
(20 phút: :00, :20, :40 theo đồng hồ):
- THÊM vào bảng incident_second (src/sql/create_table.sql) mọi phần tử chưa gửi có created_at < T,
  một câu INSERT unnest(10 mảng); dòng trùng (apartment_id, created_at) bị bỏ qua;
- XÓA khỏi 10 mảng các phần tử đã gửi có created_at < T - 20 phút (bộ nhớ giữ 20-40 phút).
received_at do Postgres điền bằng now() lúc nhận lô. INSERT lỗi → phần tử trở lại phần chưa gửi,
mốc sau gửi lại, không xóa gì. Tắt server → gửi nốt mọi phần tử chưa gửi (trước worker số đo, vì dùng chung kết nối). Khác 6 mảng số đo: không
bỏ qua mốc khi khung trống, vì phần tử chỉ có khi có sự cố.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, NamedTuple

from sqlalchemy import text

from src.services.sensor_data_second import (
    CUA_SO_GIAY,
    SO_PHAN_TU_TOI_DA,
    VI_TRI_HOP_LE,
    lay_engine,
    mo_ta_loi_db,
    moc_tron_ke_tiep,
)

if TYPE_CHECKING:
    from src.models.schemas import KetQuaRule

log = logging.getLogger(__name__)

# Tên cảm biến trong 8 mảng nhãn → cột của DuLieuCamBien.
CAM_BIEN: dict[str, str] = {
    "temp": "nhiet_do_C",
    "smoke": "khoi_ppm",
    "gas": "gas_pct_lel",
    "water": "muc_nuoc_cm",
}


class MangNhan(NamedTuple):
    """10 mảng song song cùng độ dài; phần tử i của cả 10 mảng là một số đo có sự cố."""

    apartment_id: list[int]
    created_at: list[datetime]
    temp_threshold: list[int]
    temp_speed: list[int]
    smoke_threshold: list[int]
    smoke_speed: list[int]
    gas_threshold: list[int]
    gas_speed: list[int]
    water_threshold: list[int]
    water_speed: list[int]


TEN_MANG: tuple[str, ...] = MangNhan._fields


def tach_nhan(ket_qua_rule: KetQuaRule) -> dict[str, int]:
    """8 nhãn của một số đo: <cảm biến>_threshold / <cảm biến>_speed → mức 0-4."""
    nhan: dict[str, int] = {}
    for ten, cot in CAM_BIEN.items():
        nhan[f"{ten}_threshold"] = int(ket_qua_rule.muc_threshold_tung_cam_bien.get(cot, 0))
        nhan[f"{ten}_speed"] = int(ket_qua_rule.muc_speed_tung_cam_bien.get(cot, 0))
    return nhan


_SQL_GHI = text(
    "INSERT INTO incident_second "
    "(apartment_id, temp_threshold, temp_speed, smoke_threshold, smoke_speed, "
    "gas_threshold, gas_speed, water_threshold, water_speed, created_at, received_at) "
    "SELECT t.apartment_id, t.temp_threshold, t.temp_speed, t.smoke_threshold, t.smoke_speed, "
    "t.gas_threshold, t.gas_speed, t.water_threshold, t.water_speed, t.created_at, now() "
    "FROM unnest(CAST(:apartment_id AS smallint[]), CAST(:temp_threshold AS smallint[]), "
    "CAST(:temp_speed AS smallint[]), CAST(:smoke_threshold AS smallint[]), "
    "CAST(:smoke_speed AS smallint[]), CAST(:gas_threshold AS smallint[]), "
    "CAST(:gas_speed AS smallint[]), CAST(:water_threshold AS smallint[]), "
    "CAST(:water_speed AS smallint[]), CAST(:created_at AS timestamptz[])) "
    "AS t(apartment_id, temp_threshold, temp_speed, smoke_threshold, smoke_speed, "
    "gas_threshold, gas_speed, water_threshold, water_speed, created_at) "
    "ON CONFLICT (apartment_id, created_at) DO NOTHING"
)


class BoDemNhan:
    """10 mảng song song; mọi thao tác làm dưới một khóa nên chỉ số i luôn khớp nhau.

    Con trỏ _so_da_gui chia các mảng làm 2 đoạn: [0, _so_da_gui) đã gửi lên incident_second (còn giữ
    thêm 1 khung rồi mới xóa), phần sau chưa gửi. Phần tử mới luôn nối vào cuối, tức đoạn chưa gửi.
    """

    def __init__(self, toi_da: int = SO_PHAN_TU_TOI_DA) -> None:
        for ten in TEN_MANG:
            setattr(self, ten, [])
        self._so_da_gui = 0
        self._so_da_bo = 0
        self._toi_da = toi_da
        self._lock = threading.Lock()

    def __len__(self) -> int:
        with self._lock:
            return len(self.created_at)

    def them(self, can_ho: str, created_at: datetime, ket_qua_rule: KetQuaRule) -> bool:
        """Thêm 1 phần tử nếu ít nhất 1 trong 8 loại có mức >= 1. Trả True nếu đã thêm."""
        vi_tri = VI_TRI_HOP_LE.get(str(can_ho))
        if vi_tri is None:
            return False
        nhan = tach_nhan(ket_qua_rule)
        if not any(nhan.values()):
            return False
        with self._lock:
            self.apartment_id.append(vi_tri)
            self.created_at.append(created_at)
            for ten, muc in nhan.items():
                getattr(self, ten).append(muc)
            self._cat_bot()
        return True

    def ban_sao(self) -> MangNhan:
        """Bản sao 10 mảng tại một thời điểm (đọc an toàn khi luồng khác đang thêm)."""
        with self._lock:
            return MangNhan(*(list(getattr(self, ten)) for ten in TEN_MANG))

    def danh_dau_gui(self, moc: datetime) -> MangNhan:
        """Chuyển các phần tử CHƯA gửi có created_at < moc sang đoạn đã gửi; trả bản sao để INSERT."""
        with self._lock:
            p = self._so_da_gui
            gui = [i for i in range(p, len(self.created_at)) if self.created_at[i] < moc]
            if not gui:
                return MangNhan(*([] for _ in TEN_MANG))
            con = [i for i in range(p, len(self.created_at)) if self.created_at[i] >= moc]
            self._sap_lai([*range(p), *gui, *con])
            self._so_da_gui = p + len(gui)
            return MangNhan(*(getattr(self, ten)[p : self._so_da_gui] for ten in TEN_MANG))

    def huy_gui(self, so_luong: int) -> None:
        """INSERT lỗi: trả `so_luong` phần tử vừa đánh dấu (nằm ngay trước con trỏ) về đoạn chưa gửi."""
        with self._lock:
            self._so_da_gui = max(0, self._so_da_gui - so_luong)

    def xoa_da_gui(self, moc: datetime) -> int:
        """Xóa các phần tử ĐÃ gửi có created_at < moc. Phần tử chưa gửi không bao giờ bị xóa ở đây."""
        with self._lock:
            p = self._so_da_gui
            so_xoa = sum(1 for i in range(p) if self.created_at[i] < moc)
            if so_xoa:
                self._sap_lai([i for i in range(len(self.created_at)) if i >= p or self.created_at[i] >= moc])
                self._so_da_gui = p - so_xoa
            return so_xoa

    def doc_so_da_bo(self) -> int:
        """Số phần tử CHƯA gửi đã bị bỏ vì đầy kể từ lần đọc trước (rồi đặt lại về 0)."""
        with self._lock:
            so, self._so_da_bo = self._so_da_bo, 0
            return so

    def xoa_het(self) -> None:
        """Chỉ dùng trong test."""
        with self._lock:
            self._sap_lai([])
            self._so_da_gui = 0
            self._so_da_bo = 0

    def _sap_lai(self, thu_tu: list[int]) -> None:
        for ten in TEN_MANG:
            cu = getattr(self, ten)
            setattr(self, ten, [cu[i] for i in thu_tu])

    def _cat_bot(self) -> None:
        """DB lỗi lâu: giới hạn bộ nhớ, bỏ phần tử cũ nhất (đã gửi trước, rồi mới tới chưa gửi)."""
        du = len(self.created_at) - self._toi_da
        if du > 0:
            for ten in TEN_MANG:
                del getattr(self, ten)[:du]
            self._so_da_bo += max(0, du - self._so_da_gui)
            self._so_da_gui = max(0, self._so_da_gui - du)


_bo_dem_nhan = BoDemNhan()


def lay_bo_dem_nhan() -> BoDemNhan:
    return _bo_dem_nhan


def ghi_xuong_db(mang: MangNhan) -> None:
    """Một câu INSERT cho cả lô; mỗi mảng là một tham số (tên tham số = tên cột)."""
    with lay_engine().begin() as conn:
        conn.execute(_SQL_GHI, mang._asdict())


def _gui(bo_dem: BoDemNhan, moc: datetime, ghi: Callable[[MangNhan], None]) -> int:
    mang = bo_dem.danh_dau_gui(moc)
    so = len(mang.created_at)
    if so:
        try:
            ghi(mang)
        except Exception:
            bo_dem.huy_gui(so)
            raise
    return so


def xu_ly_moc(
    bo_dem: BoDemNhan,
    moc_chay: datetime,
    cua_so_giay: int = CUA_SO_GIAY,
    ghi: Callable[[MangNhan], None] = ghi_xuong_db,
) -> tuple[int, int]:
    """Việc ở một mốc tròn T = moc_chay. Trả (số phần tử đã thêm vào DB, số đã xóa khỏi bộ nhớ).

    INSERT lỗi → phần tử trở lại đoạn chưa gửi, không xóa gì, ném lỗi.
    """
    so_them = _gui(bo_dem, moc_chay, ghi)
    return so_them, bo_dem.xoa_da_gui(moc_chay - timedelta(seconds=cua_so_giay))


def gui_het(bo_dem: BoDemNhan, ghi: Callable[[MangNhan], None] = ghi_xuong_db) -> int:
    """Tắt server: gửi nốt mọi phần tử chưa gửi."""
    return _gui(bo_dem, datetime.max.replace(tzinfo=UTC), ghi)


async def chay_worker(
    stop: asyncio.Event,
    cua_so_giay: int = CUA_SO_GIAY,
    ghi: Callable[[MangNhan], None] = ghi_xuong_db,
) -> None:
    """Chạy trong lifespan: ở mỗi mốc tròn gọi xu_ly_moc; khi `stop` được set thì gửi nốt rồi dừng."""
    bo_dem = lay_bo_dem_nhan()
    loi_truoc: str | None = None
    while True:
        moc_chay = moc_tron_ke_tiep(datetime.now(UTC), cua_so_giay)
        try:
            await asyncio.wait_for(stop.wait(), timeout=(moc_chay - datetime.now(UTC)).total_seconds())
        except TimeoutError:
            pass
        dang_tat = stop.is_set()
        try:
            if dang_tat:
                if so_them := await asyncio.to_thread(gui_het, bo_dem, ghi):
                    log.info("Tắt server: đã thêm %d phần tử nhãn vào incident_second", so_them)
            else:
                kq = await asyncio.to_thread(xu_ly_moc, bo_dem, moc_chay, cua_so_giay, ghi)
                if any(kq):
                    log.info(
                        "Mốc %s: thêm %d phần tử nhãn vào incident_second, xóa %d khỏi bộ nhớ",
                        moc_chay.isoformat(),
                        *kq,
                    )
            loi_truoc = None
        except Exception as exc:
            # Chỉ log khi lỗi đổi; không log tham số (mảng dài). mo_ta_loi_db chịu được lỗi không có thông
            # báo (tự cắt dòng đầu sẽ ném IndexError ngay trong khối này và làm worker dừng hẳn).
            loi = mo_ta_loi_db(exc)
            if loi != loi_truoc:
                log.warning("Không ghi được incident_second, giữ lại trong bộ nhớ: %s", loi)
                loi_truoc = loi
        if so_bo := bo_dem.doc_so_da_bo():
            log.warning("Bộ nhớ nhãn đầy: đã bỏ %d phần tử cũ nhất chưa kịp gửi", so_bo)
        if dang_tat:
            return  # kết nối dùng chung được worker số đo đóng sau cùng
