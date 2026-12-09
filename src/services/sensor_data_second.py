"""Số đo cảm biến: giữ trong bộ nhớ dưới 6 mảng song song, gửi sang bảng
sensor_data_second (src/sql/create_table.sql) theo khung tròn 20 phút.

Sáu mảng ứng với 6 cột apartment_id, temp_c, smoke_ppm, gas_lel, water_cm, created_at. Mỗi
bản tin của một vị trí (đủ 4 cảm biến) → 1 phần tử, cùng chỉ số i ở cả 6 mảng:

    apartment_id[i]  temp_c[i]  smoke_ppm[i]  gas_lel[i]  water_cm[i]  created_at[i]

Worker thức dậy ở các mốc tròn T (20 phút: :00, :20, :40 theo đồng hồ):
- khung vừa xong [T-20, T) không có số đo nào → bỏ qua cả lần;
- THÊM vào DB mọi số đo chưa gửi có created_at < T (một câu INSERT unnest(6 mảng)); dòng trùng
  (apartment_id, created_at) bị bỏ qua, nên gửi lại một lô đã lưu không sinh dòng trùng;
- XÓA khỏi 6 mảng các số đo đã gửi có created_at < T-20: khung vừa gửi còn giữ thêm 20 phút.
Ví dụ bắt đầu 5:05: 5:20 thêm 5:05-5:20; 5:40 thêm 5:20-5:40, xóa 5:05-5:20;
6:00 thêm 5:40-6:00, xóa 5:20-5:40; ...
Trước 09/12/2026 điều kiện bỏ qua là "phút đầu khung không có số đo" (giống lỗi cron đã sửa ngày
08/12): đợt demo ngắn (vd 10:05-10:15 rồi nghỉ) không rơi vào phút đầu khung nào, nên số đo nằm
trong RAM tới khi tắt server và mất nếu server dừng đột ngột.
received_at do Postgres điền bằng now() lúc nhận lô (backend không gửi giá trị này).
INSERT lỗi → số đo trở lại phần chưa gửi, mốc sau gửi lại. Tắt server → gửi nốt mọi số đo chưa gửi.
Kết nối: settings.sensor_database_url (biến DB_*).

Đọc lại: doc_so_do_gan_nhat() trả dòng cùng dạng so_do_gan_nhat.moi_nhat — dùng khi RAM chưa
có số đo (incident_store.latest_telemetry). Khóa chính (apartment_id, created_at) làm index.
Khởi động lại: dung_lai_bo_dem() nạp GIAY_DUNG_LAI giây số đo gần nhất của bảng vào 6 mảng (đoạn
đã gửi, không gửi lại) để T1/T2/T3 không phải tích lũy lại từ đầu. Số đo chưa kịp ghi khi server
dừng đột ngột (từ mốc tròn gần nhất, tối đa 20 phút; lâu hơn nếu DB đang lỗi) không có trong bảng
nên không dựng lại được.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from src.config import get_settings

log = logging.getLogger(__name__)

# Cột số đo của sensor_data_second → trường tương ứng của DuLieuCamBien (thứ tự cột trong bảng).
COT_DB: dict[str, str] = {
    "temp_c": "nhiet_do_C",  # °C
    "smoke_ppm": "khoi_ppm",  # ppm
    "gas_lel": "gas_pct_lel",  # % LEL
    "water_cm": "muc_nuoc_cm",  # cm
}
# apartment_id: 0 = hành lang chung, 1-4 = căn hộ
VI_TRI_HOP_LE: dict[str, int] = {str(i): i for i in range(5)}

CUA_SO_GIAY = 1200  # khung tròn 20 phút, chạy ở các mốc :00, :20, :40
# Bộ nhớ bình thường giữ 20-40 phút; giới hạn khi DB lỗi lâu: 5 vị trí × 7200 giây ≈ 2 giờ
SO_PHAN_TU_TOI_DA = 36_000
# Khởi động: đọc lại 30 phút số đo gần nhất. Phải phủ thời gian giữ mức khi mất đầu dò
# (noi_tiep_dot_canh_bao_toi_da_giay, 600 giây) cộng dòng T1/T2 dài nhất (nước Thấp: 300 + 4 số đo).
GIAY_DUNG_LAI = 30 * 60


class Mang(NamedTuple):
    """6 mảng song song cùng độ dài; phần tử i của cả 6 mảng là một bản tin.
    Đầu dò hỏng trong bản tin → None ở mảng của cảm biến đó (NULL trong DB)."""

    apartment_id: list[int]
    temp_c: list[float | None]
    smoke_ppm: list[float | None]
    gas_lel: list[float | None]
    water_cm: list[float | None]
    created_at: list[datetime]


TEN_MANG: tuple[str, ...] = Mang._fields


def mang_rong() -> Mang:
    return Mang(*([] for _ in TEN_MANG))


_SQL_GHI = text(
    "INSERT INTO sensor_data_second "
    "(apartment_id, temp_c, smoke_ppm, gas_lel, water_cm, created_at, received_at) "
    "SELECT t.apartment_id, t.temp_c, t.smoke_ppm, t.gas_lel, t.water_cm, t.created_at, now() "
    "FROM unnest(CAST(:apartment_id AS smallint[]), CAST(:temp_c AS real[]), "
    "CAST(:smoke_ppm AS real[]), CAST(:gas_lel AS real[]), CAST(:water_cm AS real[]), "
    "CAST(:created_at AS timestamptz[])) "
    "AS t(apartment_id, temp_c, smoke_ppm, gas_lel, water_cm, created_at) "
    "ON CONFLICT (apartment_id, created_at) DO NOTHING"
)


# Đọc lại: 1 dòng = 1 bản tin; đổi tên cột về dạng của so_do_gan_nhat (nhiet_do, khoi, gas, nuoc).
_COT_DOC = (
    "apartment_id AS vi_tri, created_at, "
    "temp_c AS nhiet_do, smoke_ppm AS khoi, gas_lel AS gas, water_cm AS nuoc "
    "FROM sensor_data_second WHERE apartment_id = ANY(CAST(:vi_tri AS smallint[]))"
)
# Một vị trí: `so_dong` bản tin mới nhất.
_SQL_DOC_1_VI_TRI = text(f"SELECT {_COT_DOC} ORDER BY created_at DESC LIMIT :so_dong")
# Nhiều vị trí: bản tin mới nhất của mỗi vị trí.
_SQL_DOC_MOI_VI_TRI = text(f"SELECT DISTINCT ON (apartment_id) {_COT_DOC} ORDER BY apartment_id, created_at DESC")
# Khởi động: mọi bản tin từ :tu, giữ tên cột của 6 mảng. Điều kiện apartment_id = ANY(...) để dùng
# được khóa chính (apartment_id, created_at) làm index.
_SQL_DOC_DUNG_LAI = text(
    "SELECT apartment_id, temp_c, smoke_ppm, gas_lel, water_cm, created_at FROM sensor_data_second "
    "WHERE apartment_id = ANY(CAST(:vi_tri AS smallint[])) AND created_at >= :tu ORDER BY created_at"
)


def _doc_thoi_gian(value: Any) -> datetime:
    moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def tach_mang(sensor_row: Mapping[str, Any]) -> Mang | None:
    """1 bản tin (timestamp, can_ho, 4 cột DuLieuCamBien) → Mang 1 phần tử.

    Cột cảm biến thiếu hoặc None (đầu dò hỏng) → None, các cột còn lại vẫn giữ.
    Trả None khi vị trí ngoài 0-4 (apartment_id của bảng chỉ có 0-4) hoặc cả 4 cột đều None.
    Thời điểm sai định dạng → ValueError.
    """
    created_at = _doc_thoi_gian(sensor_row["timestamp"])
    vi_tri = str(sensor_row["can_ho"])
    if vi_tri not in VI_TRI_HOP_LE:
        return None
    gia_tri = {
        cot_db: None if sensor_row.get(cot) is None else float(sensor_row[cot]) for cot_db, cot in COT_DB.items()
    }
    if all(v is None for v in gia_tri.values()):
        return None
    return Mang(
        apartment_id=[VI_TRI_HOP_LE[vi_tri]],
        created_at=[created_at],
        **{cot_db: [v] for cot_db, v in gia_tri.items()},
    )


class BoDemSensorDataSecond:
    """6 mảng song song apartment_id / temp_c / smoke_ppm / gas_lel / water_cm / created_at,
    dùng chung giữa luồng MQTT và worker.

    Mọi thao tác trên 6 mảng làm cùng lúc dưới một khóa nên chỉ số i luôn khớp nhau.
    Con trỏ _so_da_gui chia các mảng làm 2 đoạn: [0, _so_da_gui) đã gửi lên DB (còn giữ thêm
    1 khung rồi mới xóa), phần sau chưa gửi. Số đo mới luôn nối vào cuối, tức đoạn chưa gửi,
    nên số đo đến trễ sau một mốc vẫn được gửi ở mốc sau.
    """

    def __init__(self, toi_da: int = SO_PHAN_TU_TOI_DA):
        self.apartment_id: list[int] = []
        self.temp_c: list[float | None] = []  # None = đầu dò hỏng trong bản tin
        self.smoke_ppm: list[float | None] = []
        self.gas_lel: list[float | None] = []
        self.water_cm: list[float | None] = []
        self.created_at: list[datetime] = []
        self._so_da_gui = 0
        self._toi_da = toi_da
        self._so_da_bo = 0
        self._lock = threading.Lock()

    def __len__(self) -> int:
        with self._lock:
            return len(self.created_at)

    def them(self, mang: Mang) -> None:
        if len({len(m) for m in mang}) > 1:
            raise ValueError("6 mảng phải cùng độ dài")
        with self._lock:
            for ten in TEN_MANG:
                getattr(self, ten).extend(getattr(mang, ten))
            self._cat_bot()

    def nap_da_gui(self, mang: Mang) -> None:
        """Khởi động lại: chèn số đo đọc từ sensor_data_second vào cuối đoạn ĐÃ gửi. Chúng không
        được gửi lại, và mốc tròn sau xóa chúng như mọi số đo đã gửi (created_at < T-20)."""
        if len({len(m) for m in mang}) > 1:
            raise ValueError("6 mảng phải cùng độ dài")
        with self._lock:
            p = self._so_da_gui
            for ten in TEN_MANG:
                getattr(self, ten)[p:p] = getattr(mang, ten)
            self._so_da_gui = p + len(mang.created_at)
            self._cat_bot()

    def co_so_do_trong(self, tu: datetime, den: datetime) -> bool:
        with self._lock:
            return any(tu <= t < den for t in self.created_at)

    def danh_dau_gui(self, moc: datetime) -> Mang:
        """Chuyển các số đo CHƯA gửi có created_at < moc sang đoạn đã gửi; trả bản sao để INSERT."""
        with self._lock:
            p = self._so_da_gui
            gui = [i for i in range(p, len(self.created_at)) if self.created_at[i] < moc]
            if not gui:
                return mang_rong()
            con = [i for i in range(p, len(self.created_at)) if self.created_at[i] >= moc]
            self._sap_lai([*range(p), *gui, *con])
            self._so_da_gui = p + len(gui)
            return Mang(*(getattr(self, ten)[p : self._so_da_gui] for ten in TEN_MANG))

    def huy_gui(self, so_luong: int) -> None:
        """INSERT lỗi: trả `so_luong` số đo vừa đánh dấu (nằm ngay trước con trỏ) về đoạn chưa gửi."""
        with self._lock:
            self._so_da_gui = max(0, self._so_da_gui - so_luong)

    def xoa_da_gui(self, moc: datetime) -> int:
        """Xóa các số đo ĐÃ gửi có created_at < moc. Số đo chưa gửi không bao giờ bị xóa ở đây."""
        with self._lock:
            p = self._so_da_gui
            so_xoa = sum(1 for i in range(p) if self.created_at[i] < moc)
            if so_xoa:
                self._sap_lai([i for i in range(len(self.created_at)) if i >= p or self.created_at[i] >= moc])
                self._so_da_gui = p - so_xoa
            return so_xoa

    def ban_sao(self) -> Mang:
        """Bản sao 6 mảng tại một thời điểm (đọc an toàn khi luồng khác đang thêm)."""
        with self._lock:
            return Mang(*(list(getattr(self, ten)) for ten in TEN_MANG))

    def so_do_vi_tri(self, apartment_id: int, den: datetime) -> list[tuple[datetime, dict[str, float | None]]]:
        """Số đo của một vị trí có created_at <= den, cũ trước mới sau (chỉ đọc, không đổi mảng).

        Mỗi số đo: (created_at, {cột DuLieuCamBien: giá trị}); đầu dò hỏng = None. Bản tin trùng
        created_at (vd MQTT gửi lại) chỉ lấy một lần. Dùng cho T1/T2/T3 (rule_threshold.py).
        """
        with self._lock:
            theo_thoi_diem = {
                self.created_at[i]: {cot: getattr(self, cot_db)[i] for cot_db, cot in COT_DB.items()}
                for i in range(len(self.created_at))
                if self.apartment_id[i] == apartment_id and self.created_at[i] <= den
            }
        return sorted(theo_thoi_diem.items(), key=lambda so_do: so_do[0])

    def doc_so_da_bo(self) -> int:
        """Số đo CHƯA gửi đã bị bỏ vì đầy kể từ lần đọc trước (rồi đặt lại về 0)."""
        with self._lock:
            so, self._so_da_bo = self._so_da_bo, 0
            return so

    def _sap_lai(self, thu_tu: list[int]) -> None:
        for ten in TEN_MANG:
            cu = getattr(self, ten)
            setattr(self, ten, [cu[i] for i in thu_tu])

    def _cat_bot(self) -> None:
        """DB lỗi lâu: giới hạn bộ nhớ, bỏ số đo cũ nhất (đã gửi trước, rồi mới tới chưa gửi)."""
        du = len(self.created_at) - self._toi_da
        if du > 0:
            for ten in TEN_MANG:
                del getattr(self, ten)[:du]
            self._so_da_bo += max(0, du - self._so_da_gui)
            self._so_da_gui = max(0, self._so_da_gui - du)


_bo_dem = BoDemSensorDataSecond()
_engine: Engine | None = None


def lay_bo_dem() -> BoDemSensorDataSecond:
    return _bo_dem


def _lay_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = create_engine(get_settings().sensor_database_url, pool_pre_ping=True, pool_recycle=300)
    return _engine


def lay_engine() -> Engine:
    """Kết nối dùng chung cho các bảng *_second (sensor_data_second, incident_second)."""
    return _lay_engine()


def dong_ket_noi() -> None:
    global _engine
    if _engine is not None:
        _engine.dispose()
        _engine = None


def vi_tri_can_doc(can_ho: str | None, prefix: str | None = None) -> list[int]:
    """apartment_id cần đọc: một vị trí (can_ho), hoặc mọi vị trí 0-4 có tên bắt đầu bằng prefix.
    Vị trí ngoài 0-4 không có trong sensor_data_second → []."""
    if can_ho is not None:
        return [VI_TRI_HOP_LE[can_ho]] if can_ho in VI_TRI_HOP_LE else []
    return [so for ten, so in VI_TRI_HOP_LE.items() if not prefix or ten.startswith(prefix)]


def _dong_telemetry(row: Mapping[str, Any]) -> dict[str, Any]:
    """1 dòng sensor_data_second → dạng của so_do_gan_nhat.moi_nhat (id, can_ho, thoi_gian,
    nhiet_do, khoi, gas, nuoc). Đầu dò hỏng → None."""
    thoi_gian: datetime = row["created_at"]
    return {
        # Bảng không có cột id; (vị trí, thời điểm) là duy nhất cho mỗi bản tin.
        "id": f"{row['vi_tri']}:{thoi_gian.isoformat()}",
        "can_ho": str(row["vi_tri"]),
        "thoi_gian": thoi_gian.isoformat(),
        "nhiet_do": row["nhiet_do"],
        "khoi": row["khoi"],
        "gas": row["gas"],
        "nuoc": row["nuoc"],
    }


def doc_so_do_gan_nhat(can_ho: str | None, limit: int, *, prefix: str | None = None) -> list[dict[str, Any]]:
    """Số đo gần nhất trong sensor_data_second, mới nhất trước.

    can_ho có giá trị → `limit` bản tin mới nhất của vị trí đó; None → bản tin mới nhất của mỗi
    vị trí (lọc theo prefix), tối đa `limit` dòng. Bảng chỉ được ghi theo khung tròn 20 phút nên
    số đo ở đây có thể trễ 20-40 phút so với thực tế. Lỗi DB ném SQLAlchemyError cho người gọi.
    """
    vi_tri = vi_tri_can_doc(can_ho, prefix)
    if not vi_tri:
        return []
    sql = _SQL_DOC_1_VI_TRI if can_ho is not None else _SQL_DOC_MOI_VI_TRI
    with _lay_engine().connect() as conn:
        rows = conn.execute(sql, {"vi_tri": vi_tri, "so_dong": limit}).mappings().all()
    moi_truoc = sorted(rows, key=lambda r: r["created_at"], reverse=True)
    return [_dong_telemetry(r) for r in moi_truoc[:limit]]


def doc_de_dung_lai(tu: datetime) -> Mang:
    """Bản tin có created_at >= tu của mọi vị trí 0-4 trong sensor_data_second, cũ trước mới sau,
    dưới dạng 6 mảng (đầu dò hỏng = None). Lỗi DB ném SQLAlchemyError cho người gọi."""
    with _lay_engine().connect() as conn:
        rows = conn.execute(_SQL_DOC_DUNG_LAI, {"vi_tri": list(VI_TRI_HOP_LE.values()), "tu": tu}).all()
    return Mang(
        apartment_id=[r.apartment_id for r in rows],
        temp_c=[r.temp_c for r in rows],
        smoke_ppm=[r.smoke_ppm for r in rows],
        gas_lel=[r.gas_lel for r in rows],
        water_cm=[r.water_cm for r in rows],
        created_at=[r.created_at.astimezone(UTC) for r in rows],
    )


def dung_lai_bo_dem(
    bo_dem: BoDemSensorDataSecond,
    now: datetime | None = None,
    giay: int = GIAY_DUNG_LAI,
    doc: Callable[[datetime], Mang] = doc_de_dung_lai,
) -> int:
    """Khởi động lại: nạp số đo `giay` giây gần nhất (theo đồng hồ backend) từ sensor_data_second vào
    đoạn đã gửi của 6 mảng. Trả số bản tin đã nạp. Server tắt lâu hơn `giay` thì không nạp gì: số đo
    cũ hơn thế không còn dùng được cho T1/T2/T3 (mất liên tục, quá thời gian giữ mức)."""
    mang = doc((now or datetime.now(UTC)) - timedelta(seconds=giay))
    bo_dem.nap_da_gui(mang)
    return len(mang.created_at)


def ghi_xuong_db(mang: Mang) -> None:
    """Một câu INSERT cho cả lô; mỗi mảng là một tham số (tên tham số = tên cột)."""
    with _lay_engine().begin() as conn:
        conn.execute(_SQL_GHI, mang._asdict())


def _gui(bo_dem: BoDemSensorDataSecond, moc: datetime, ghi: Callable[[Mang], None]) -> int:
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
    bo_dem: BoDemSensorDataSecond,
    moc_chay: datetime,
    cua_so_giay: int = CUA_SO_GIAY,
    ghi: Callable[[Mang], None] = ghi_xuong_db,
) -> tuple[int, int] | None:
    """Việc ở một mốc tròn T = moc_chay. Trả (số bản tin đã thêm vào DB, số đã xóa khỏi bộ đệm).

    Khung [T - cua_so, T) không có số đo nào → bỏ qua cả lần, trả None.
    INSERT lỗi → số đo trở lại đoạn chưa gửi, không xóa gì, ném lỗi.
    """
    dau_khung = moc_chay - timedelta(seconds=cua_so_giay)
    if not bo_dem.co_so_do_trong(dau_khung, moc_chay):
        return None
    so_them = _gui(bo_dem, moc_chay, ghi)
    return so_them, bo_dem.xoa_da_gui(dau_khung)


def gui_het(bo_dem: BoDemSensorDataSecond, ghi: Callable[[Mang], None] = ghi_xuong_db) -> int:
    """Tắt server: gửi nốt mọi số đo chưa gửi, không xét khung."""
    return _gui(bo_dem, datetime.max.replace(tzinfo=UTC), ghi)


def mo_ta_loi_db(exc: BaseException) -> str:
    """Một dòng mô tả lỗi để log: tên lỗi + dòng đầu thông báo gốc (cắt 200 ký tự). Không kèm tham số
    câu lệnh (mảng dài, có thể lộ dữ liệu)."""
    dong = str(getattr(exc, "orig", exc)).splitlines()
    return f"{type(exc).__name__}: {dong[0][:200]}" if dong else type(exc).__name__


def moc_tron_ke_tiep(now: datetime, cua_so_giay: int = CUA_SO_GIAY) -> datetime:
    """Mốc tròn kế tiếp, sau hẳn `now` (20 phút: :00, :20, :40 theo đồng hồ)."""
    return datetime.fromtimestamp((now.timestamp() // cua_so_giay + 1) * cua_so_giay, UTC)


async def chay_worker_luu(
    stop: asyncio.Event,
    cua_so_giay: int = CUA_SO_GIAY,
    ghi: Callable[[Mang], None] = ghi_xuong_db,
) -> None:
    """Chạy trong lifespan: ở mỗi mốc tròn gọi xu_ly_moc; khi `stop` được set thì gửi nốt rồi dừng."""
    bo_dem = lay_bo_dem()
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
                    log.info("Tắt server: đã thêm %d số đo vào sensor_data_second", so_them)
            else:
                # Dùng mốc đã hẹn (không dùng giờ thức dậy) để khung luôn tròn dù worker thức trễ.
                kq = await asyncio.to_thread(xu_ly_moc, bo_dem, moc_chay, cua_so_giay, ghi)
                if kq is None:
                    log.info("Mốc %s: khung vừa qua không có số đo, bỏ qua", moc_chay.isoformat())
                elif any(kq):
                    log.info(
                        "Mốc %s: thêm %d số đo vào sensor_data_second, xóa %d khỏi bộ nhớ", moc_chay.isoformat(), *kq
                    )
            loi_truoc = None
        except Exception as exc:
            # Chỉ log khi lỗi đổi.
            loi = mo_ta_loi_db(exc)
            if loi != loi_truoc:
                log.warning("Không ghi được sensor_data_second, giữ lại trong bộ nhớ: %s", loi)
                loi_truoc = loi
        if so_bo := bo_dem.doc_so_da_bo():
            log.warning("Bộ nhớ số đo đầy: đã bỏ %d số đo cũ nhất chưa kịp gửi", so_bo)
        if dang_tat:
            if ghi is ghi_xuong_db:
                await asyncio.to_thread(dong_ket_noi)
            return
