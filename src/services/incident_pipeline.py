"""Luồng sự cố tự động: số đo → phát hiện → mở / gộp sự cố → hết hạn duyệt → phân tích nền.

- Phát hiện: BoPhatHienCamBien đọc mức từ 10 mảng nhãn (không tính lại T1/T2/T3); bằng chứng là các số
  đo gần nhất trong 6 mảng kèm nhãn từng số đo (services/sensor_detection.py).
- Chỉ mở sự cố ở mức Cao hoặc Khẩn cấp: Thấp chỉ ghi log; Trung bình thông báo Kỹ thuật BQL và
  cư dân của căn một lần mỗi đợt, qua kênh stub notification_stub (schemas.MucNguyHiem).
- Gộp theo đợt cảnh báo: mỗi căn một sự cố cho tới khi hết đợt. Sự cố đang chờ được nâng mức
  Cao → Khẩn cấp khi bằng chứng mới nặng hơn, và được cập nhật khi đợt có thêm loại sự cố ở đúng
  mức của sự cố (vd nhiệt lên Cao trong lúc sự cố rò gas Cao đang chờ). Nếu sự cố của đợt đã được
  quyết định mà mức mới cao hơn hoặc có loại sự cố mới thì mở sự cố mới. Sau từ chối 300 giây,
  nếu bằng chứng mới vẫn Cao/Khẩn cấp thì mở sự cố mới để nhắc BQL, không đổi quyết định cũ.
- Tư vấn và lệnh (incident_advice.py): loại sự cố lấy từ cảm biến ở mức cao nhất. Mở sự cố ngay
  với hướng dẫn và đề xuất soạn sẵn; ở mức Khẩn cấp (kể cả khi nâng mức hoặc thêm loại) tự chạy
  lệnh `auto` của action_policy trước. LLM tư vấn (llm_advisor) chạy nền rồi cập nhật giải thích,
  hướng dẫn bổ sung và đề xuất.
- Hết hạn duyệt không được coi là đồng ý: Khẩn cấp chỉ đánh dấu quá hạn và nhắc BQL;
  Cao nâng ưu tiên lên Khẩn cấp, nhắc BQL rồi đánh dấu nếu quá hạn lần nữa.
  Lệnh đề xuất (ngoài lệnh đã tự chạy ở Khẩn cấp) luôn chờ BQL quyết định duyệt hoặc từ chối.
- Phân tích LLM chạy nền, chỉ BQL thấy; cư dân nhận bản tóm tắt local.

Trạng thái đợt cảnh báo giữ trong bộ nhớ nên chỉ đúng với một process (giống khoá phiên
chat ở routes.py). Đợt bắt đầu từ số đo không bình thường đầu tiên (Thấp trở lên) và kết thúc khi số
đo (đủ 4 đầu dò: không nhãn nào null) bình thường liên tục GIAY_BINH_THUONG_KET_THUC_DOT giây, hoặc số đo của căn ngắt quá
noi_tiep_dot_canh_bao_toi_da_giay. Một số đo bình thường lẻ không kết thúc đợt: mức theo tốc độ
tăng (T2) chỉ kéo dài vài giây nên mức dao động lên xuống trong cùng một sự việc. Cảnh báo sau khi
hết đợt mở sự cố mới, không gắn vào sự cố cũ còn chờ duyệt. Vừa khởi động (chưa biết gì về căn) thì
tra sự cố đang chờ trong kho và chỉ nối tiếp khi bằng chứng cuối của nó cách số đo mới không quá
noi_tiep_dot_canh_bao_toi_da_giay; thời hạn duyệt nằm trong kho nên worker hết hạn không mất việc.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import ValidationError

from src.agents.evidence_analysis import phan_tich_bang_chung, phan_tich_bang_chung_llm
from src.agents.tools.llm_advisor import TIMEOUT_EMERGENCY, TIMEOUT_HIGH, incidents_of, llm_advice, mo_ta_ly_do
from src.agents.tools.notification_stub import gui_thong_bao
from src.config import get_settings
from src.models.schemas import KetQuaBuoc3, ten_vi_tri
from src.services import alert_delivery, incident_advice, incident_store
from src.services.incident_store import TRANG_THAI_CHO_DUYET, SupabaseStoreError
from src.services.sensor_detection import BoPhatHienCamBien

logger = logging.getLogger("ai20k.incident_pipeline")

THONG_BAO_CHO_BQL = "BQL quyết định duyệt hoặc từ chối hành động đề xuất. Hết thời gian chờ không được coi là đồng ý."
_HANG_MUC = {"cao": 1, "khan_cap": 2}
_SO_LAN_THU_CAP_NHAT = 3
GIAY_BINH_THUONG_KET_THUC_DOT = 60
GIAY_NHAC_LAI_SAU_TU_CHOI = 300
GIAY_KIEM_TRA_QUYET_DINH = 30


@dataclass
class _Dot:
    """Đợt cảnh báo đang diễn ra của một căn (xem docstring module)."""

    lan_cuoi: datetime  # số đo không bình thường gần nhất của đợt
    su_kien_id: int | None = None  # sự cố của đợt; None = đợt chưa lên mức Cao
    muc_do: str | None = None  # mức của sự cố đó: "cao" | "khan_cap"
    loai_su_co: frozenset[str] = frozenset()  # loại sự cố đã ghi vào sự cố
    da_bao_trung_binh: bool = False
    kiem_tra_quyet_dinh_luc: datetime | None = None  # giới hạn đọc kho khi mức không thay đổi
    # Đợt bắt đầu khi chưa biết gì về căn (vừa khởi động): sự cố đang chờ trong kho có thể thuộc đợt này.
    tra_kho: bool = False


_bo_phat_hien = BoPhatHienCamBien()
_khoa_phat_hien = threading.Lock()
# can_ho -> đợt cảnh báo đang diễn ra. None = không có đợt; không có khóa = chưa biết (vừa khởi động).
_dot_canh_bao: dict[str, _Dot | None] = {}
# can_ho -> thời điểm số đo đầu của chuỗi số đo bình thường (đủ 4 đầu dò) liên tục hiện tại.
_binh_thuong_tu: dict[str, datetime] = {}
_khoa_can_ho: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()
_tac_vu_nen: set[asyncio.Task] = set()

# (phan_tich mới, bang_chung mới hoặc None); None = không cần đổi gì
ThayDoi = tuple[dict[str, Any], list[dict[str, Any]] | None] | None


def dat_lai_trang_thai() -> None:
    """Xoá trạng thái phát hiện và đợt cảnh báo trong bộ nhớ (dùng trong test)."""
    global _bo_phat_hien
    with _khoa_phat_hien:
        _bo_phat_hien = BoPhatHienCamBien()
    _dot_canh_bao.clear()
    _binh_thuong_tu.clear()


def _khoa(can_ho: str) -> asyncio.Lock:
    lock = _khoa_can_ho.get(can_ho)
    if lock is None:
        lock = asyncio.Lock()
        _khoa_can_ho[can_ho] = lock
    return lock


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def _doc_thoi_gian(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def tao_hitl(muc_do: str, now: datetime) -> dict[str, Any]:
    wait = get_settings().incident_wait_seconds
    return {
        "muc_do": muc_do,
        "muc_uu_tien": muc_do,
        "thoi_gian_cho_giay": wait,
        "han_duyet_luc": _iso(now + timedelta(seconds=wait)),
        "qua_han_duyet": False,
    }


def tao_phan_tich(
    can_ho: str,
    bang_chung: list[dict[str, Any]],
    *,
    hitl: dict[str, Any],
    ly_do_phat_hien: str | None = None,
    do_la: str | None = None,
    tu_van: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Phân tích local + dữ liệu luồng duyệt, lưu chung trong phan_tich (bảng analysis, incident_tables.py).

    do_la: câu độ lạ so với chính vị trí (docs/detection_architecture.md mục 4.4), chỉ BQL thấy.
    tu_van: các khóa tư vấn / lệnh từ incident_advice.tu_van_ban_dau.
    """
    co_ban = phan_tich_bang_chung({"can_ho": can_ho, "bang_chung": bang_chung})["phan_tich"]
    return {
        **co_ban,
        "ly_do_phat_hien": ly_do_phat_hien,
        "do_la": do_la,
        "phien_ban": 1,
        "hitl": hitl,
        **(tu_van or {}),
    }


async def _cap_nhat_co_thu_lai(
    su_kien_id: int, bien_doi: Callable[[dict[str, Any]], ThayDoi], nguyen_nhan: str | None = None
) -> tuple[str, dict[str, Any] | None]:
    """Đọc → biến đổi → ghi có kiểm tra phiên bản; ghi hụt vì bị sửa đồng thời thì thử lại.

    Lệnh tự chạy có trong phan_tich mới mà sự cố chưa có ghi thành một dòng audit kèm `nguyen_nhan`
    ("nang_muc" | "them_loai_su_co"), cùng giao dịch với cập nhật (incident_store.update_pending).
    Trả ("da_cap_nhat" | "khong_doi" | "khong_con_cho" | "xung_dot", sự cố).
    """
    for _ in range(_SO_LAN_THU_CAP_NHAT):
        su_co = await incident_store.get_incident(su_kien_id)
        if su_co is None or su_co["trang_thai"] != TRANG_THAI_CHO_DUYET:
            return "khong_con_cho", su_co
        thay_doi = bien_doi(su_co)
        if thay_doi is None:
            return "khong_doi", su_co
        phan_tich, bang_chung = thay_doi
        da_co = su_co["hanh_dong_tu_dong"]
        saved = await incident_store.update_pending(
            su_kien_id,
            int(su_co["phan_tich"].get("phien_ban") or 0),
            phan_tich=phan_tich,
            bang_chung=bang_chung,
            lenh_tu_dong=[item for item in phan_tich.get("hanh_dong_tu_dong") or [] if item not in da_co],
            nguyen_nhan=nguyen_nhan,
        )
        if saved is not None:
            return "da_cap_nhat", saved
    logger.warning("Bỏ cập nhật sự cố %s: bị sửa đồng thời %s lần liên tiếp", su_kien_id, _SO_LAN_THU_CAP_NHAT)
    return "xung_dot", None


# ============================================================
# 1 + 3. Số đo → phát hiện → mở hoặc gộp sự cố theo đợt cảnh báo
# ============================================================


def _danh_gia(row: dict[str, Any]) -> dict[str, Any]:
    with _khoa_phat_hien:
        return _bo_phat_hien.danh_gia(row)


async def xu_ly_so_do(sensor_row: dict[str, Any]) -> dict[str, Any]:
    """Nhận một số đo (DuLieuCamBien.model_dump()), trả kết quả phát hiện và sự cố liên quan."""
    thoi_gian = _doc_thoi_gian(sensor_row["timestamp"])
    if thoi_gian is None:
        raise ValueError("Số đo thiếu thời điểm.")
    can_ho = sensor_row["can_ho"]
    row = {
        "can_ho": can_ho,
        "thoi_gian": thoi_gian.isoformat(),
        "nhiet_do": sensor_row["nhiet_do_C"],
        "khoi": sensor_row["khoi_ppm"],
        "gas": sensor_row["gas_pct_lel"],
        "nuoc": sensor_row["muc_nuoc_cm"],
    }
    # Đọc 10 mảng nhãn và 6 mảng số đo (duyệt mảng) → đặt trong thread, không chặn event loop.
    ket_qua = await asyncio.to_thread(_danh_gia, row)
    trang_thai = ket_qua["trang_thai"]
    ket_qua_tra = {"trang_thai": trang_thai, "muc_do": ket_qua.get("muc_do")}
    if trang_thai == "binh_thuong":
        if not ket_qua.get("du_dau_do", True):
            # Thiếu đầu dò (nhãn null) mà phần còn lại bình thường: chưa biết cảm biến đã mất về bình thường
            # chưa, nên không tính vào chuỗi bình thường (cũng không kéo dài đợt); đợt tự hết sau
            # noi_tiep_dot_canh_bao_toi_da_giay.
            _binh_thuong_tu.pop(can_ho, None)
        elif (thoi_gian - _binh_thuong_tu.setdefault(can_ho, thoi_gian)).total_seconds() >= (
            GIAY_BINH_THUONG_KET_THUC_DOT
        ):
            _dot_canh_bao[can_ho] = None  # bình thường liên tục đủ lâu: hết đợt
            await alert_delivery.notify(can_ho, "close", thoi_gian, 0)
        return ket_qua_tra
    if trang_thai not in ("theo_doi", "canh_bao"):
        return ket_qua_tra  # bản tin cũ / trùng thời điểm / chưa có nhãn trong 10 mảng: không đổi đợt

    _binh_thuong_tu.pop(can_ho, None)
    if trang_thai == "theo_doi":
        dot = _dot_cho_muc_thap(can_ho, thoi_gian)
        await alert_delivery.notify(
            can_ho,
            ket_qua.get("muc_do"),
            thoi_gian,
            get_settings().noi_tiep_dot_canh_bao_toi_da_giay,
            reading=sensor_row,
        )
        # Đợt đã có sự cố (Cao/Khẩn cấp) thì BQL và cư dân đã được báo qua sự cố đó.
        if ket_qua["muc_do"] == "trung_binh" and dot.su_kien_id is None and not dot.da_bao_trung_binh:
            dot.da_bao_trung_binh = True
            _bao_trung_binh(can_ho, ket_qua)
            ket_qua_tra["da_thong_bao"] = True
        return ket_qua_tra

    su_co = await _mo_hoac_gop_su_co(can_ho, ket_qua, thoi_gian)
    if su_co.get("su_kien_id"):
        await alert_delivery.notify(
            can_ho,
            ket_qua["muc_do"],
            thoi_gian,
            get_settings().noi_tiep_dot_canh_bao_toi_da_giay,
            su_co["su_kien_id"],
            reading=sensor_row,
        )
    return {**ket_qua_tra, **su_co}


def _dot_cho_muc_thap(can_ho: str, thoi_gian: datetime) -> _Dot:
    """Thấp / Trung bình: kéo dài đợt đang diễn ra, hoặc bắt đầu đợt mới chưa có sự cố. Không tra kho
    (không gọi mạng cho số đo mức thấp); đợt bắt đầu ngay sau khởi động được đánh dấu để cảnh báo Cao
    sau đó tra sự cố đang chờ (_dot_hien_tai)."""
    dot = _dot_canh_bao.get(can_ho)
    if dot is not None and _con_trong_dot(dot.lan_cuoi, thoi_gian):
        dot.lan_cuoi = thoi_gian
        return dot
    dot = _Dot(lan_cuoi=thoi_gian, tra_kho=can_ho not in _dot_canh_bao)
    _dot_canh_bao[can_ho] = dot
    return dot


def _bao_trung_binh(can_ho: str, ket_qua: dict[str, Any]) -> None:
    """Mức Trung bình: thông báo Kỹ thuật BQL và cư dân của căn (kênh stub notification_stub, ghi file).
    Không mở sự cố, không đề xuất lệnh, không gọi LLM. Vừa khởi động thì có thể báo lại một đợt đã báo
    trước đó (trạng thái đã báo chỉ nằm trong bộ nhớ)."""
    kq3 = _kq3(ket_qua)
    ly_do = "; ".join(mo_ta_ly_do(kq3.ket_qua_buoc2.ket_qua_rule)) if kq3 is not None else ""
    chi_tiet = f": {ly_do}" if ly_do else ""
    gui_thong_bao(
        "ky_thuat_bql",
        f"{ten_vi_tri(can_ho).capitalize()} có cảm biến ở mức Trung bình{chi_tiet}. "
        "Đề nghị kiểm tra; chưa có lệnh nào được đề xuất.",
        "TRUNG_BINH",
        can_ho,
    )
    gui_thong_bao(
        "cu_dan_can_ho",
        f"Cảm biến trong căn hộ của bạn ghi nhận bất thường mức Trung bình{chi_tiet}. "
        "BQL đã được thông báo để kiểm tra; hãy báo BQL nếu ngửi thấy gas, thấy khói hoặc nước tràn.",
        "TRUNG_BINH",
        can_ho,
    )
    logger.info("[TRUNG BÌNH] Đã thông báo BQL và cư dân căn %s", can_ho)


def _con_trong_dot(lan_cuoi: datetime | None, thoi_gian: datetime) -> bool:
    """Số đo lúc `thoi_gian` còn thuộc đợt có hoạt động gần nhất lúc `lan_cuoi` không."""
    if lan_cuoi is None:
        return False
    return 0 <= (thoi_gian - lan_cuoi).total_seconds() <= get_settings().noi_tiep_dot_canh_bao_toi_da_giay


def _mau_cuoi(su_co: dict[str, Any]) -> datetime | None:
    """Thời điểm mẫu bằng chứng mới nhất của sự cố."""
    thoi_diem = [_doc_thoi_gian(mau.get("thoi_gian")) for mau in su_co.get("bang_chung") or []]
    return max((t for t in thoi_diem if t is not None), default=None)


def _bang_chung_lien_tuc(bang_chung: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Chỉ lấy đoạn cuối liên tục của cửa sổ, bỏ mẫu thuộc đợt trước khi số đo ngắt lâu."""
    bat_dau = len(bang_chung) - 1
    while bat_dau > 0:
        truoc = _doc_thoi_gian(bang_chung[bat_dau - 1].get("thoi_gian"))
        sau = _doc_thoi_gian(bang_chung[bat_dau].get("thoi_gian"))
        if sau is None or not _con_trong_dot(truoc, sau):
            break
        bat_dau -= 1
    return bang_chung[max(0, bat_dau) :]


async def _dot_hien_tai(can_ho: str, thoi_gian: datetime) -> _Dot:
    """Đợt mà cảnh báo lúc `thoi_gian` thuộc về; đợt trước đã kết thúc thì bắt đầu đợt mới (chưa có sự
    cố, không gắn vào sự cố cũ còn chờ duyệt)."""
    dot = _dot_canh_bao.get(can_ho)
    if dot is None or not _con_trong_dot(dot.lan_cuoi, thoi_gian):
        dot = _Dot(lan_cuoi=thoi_gian, tra_kho=can_ho not in _dot_canh_bao)
        _dot_canh_bao[can_ho] = dot
    dot.lan_cuoi = thoi_gian
    if not dot.tra_kho or dot.su_kien_id is not None:
        return dot

    # Vừa khởi động: nối tiếp sự cố đang chờ của căn nếu bằng chứng của nó còn gần.
    dang_cho = await incident_store.pending_for_apartment(can_ho)
    dot.tra_kho = False
    if dang_cho is not None and _con_trong_dot(_mau_cuoi(dang_cho), thoi_gian):
        dot.su_kien_id = dang_cho["su_kien_id"]
        dot.muc_do = dang_cho.get("muc_do") or "cao"
        dot.loai_su_co = frozenset((dang_cho.get("tu_van") or {}).get("loai_su_co") or [])
    elif dang_cho is not None:
        logger.info(
            "Không nối tiếp sự cố %s của %s: bằng chứng cuối đã cũ, mở sự cố mới", dang_cho["su_kien_id"], can_ho
        )
    return dot


def _kq3(ket_qua: dict[str, Any]) -> KetQuaBuoc3 | None:
    """Kết quả Bước 3 của sensor_graph đi kèm kết quả phát hiện; None nếu thiếu / sai dạng."""
    raw = ket_qua.get("ket_qua_agent")
    if not raw:
        return None
    try:
        return KetQuaBuoc3.model_validate(raw)
    except ValidationError:
        logger.warning("Kết quả phát hiện thiếu ket_qua_agent hợp lệ: tư vấn theo loại sự cố chưa xác định")
        return None


def _lenh_tu_dong_luc(su_co: dict[str, Any], luc: datetime) -> list[dict[str, Any]]:
    """Lệnh tự chạy được thêm vào sự cố ở lần cập nhật lúc `luc`."""
    return [item for item in su_co.get("hanh_dong_tu_dong") or [] if item.get("luc") == _iso(luc)]


def _log_lenh_tu_dong(su_co: dict[str, Any], luc: datetime) -> None:
    """Lệnh mô phỏng 'thực thi' bằng việc ghi vào sự cố; log sau khi đã ghi được."""
    for item in _lenh_tu_dong_luc(su_co, luc):
        logger.warning(
            "[KHẨN CẤP] Tự động %s '%s' cho căn %s (sự cố %s), không chờ BQL",
            "thực thi" if item["ket_qua"] == "da_thuc_thi" else "bỏ qua (vừa chạy)",
            item["ten_hanh_dong"],
            su_co["can_ho"],
            su_co["su_kien_id"],
        )


async def _mo_hoac_gop_su_co(can_ho: str, ket_qua: dict[str, Any], thoi_gian: datetime) -> dict[str, Any]:
    ket_qua = {**ket_qua, "bang_chung": _bang_chung_lien_tuc(ket_qua["bang_chung"])}
    muc_moi = ket_qua["muc_do"]
    kq3 = _kq3(ket_qua)
    async with _khoa(can_ho):
        dot = await _dot_hien_tai(can_ho, thoi_gian)
        if dot.su_kien_id is not None:
            gop = await _gop_vao_su_co(dot, can_ho, ket_qua, kq3)
            if gop is not None:
                return gop
            # Sự cố của đợt đã được quyết định mà đợt nặng hơn hoặc có loại sự cố mới → mở sự cố mới.

        now = datetime.now(UTC)
        tu_van = incident_advice.tu_van_ban_dau(
            kq3, muc_moi, da_chay_gan_day=await incident_store.hanh_dong_gan_day(can_ho), now=now
        )
        phan_tich = tao_phan_tich(
            can_ho,
            ket_qua["bang_chung"],
            hitl=tao_hitl(muc_moi, now),
            ly_do_phat_hien=ket_qua.get("ly_do"),
            do_la=ket_qua.get("do_la"),
            tu_van=tu_van,
        )
        created = await incident_store.create_from_evidence(can_ho, ket_qua["bang_chung"], phan_tich)
        dot.su_kien_id, dot.muc_do = created["su_kien_id"], muc_moi
        dot.loai_su_co = frozenset(tu_van["tu_van"]["loai_su_co"])
        _log_lenh_tu_dong(created, now)
        _len_lich_phan_tich(created["su_kien_id"])
        _len_lich_tu_van(
            created["su_kien_id"],
            kq3,
            muc_moi,
            incident_advice.da_tu_dong(phan_tich),
            list(tu_van["tu_van"]["loai_su_co"]),
        )
        logger.info(
            "Mở sự cố %s cho %s, mức %s, %s mẫu bằng chứng",
            created["su_kien_id"],
            can_ho,
            muc_moi,
            len(ket_qua["bang_chung"]),
        )
        return {
            "su_kien_id": created["su_kien_id"],
            "tao_moi": True,
            "nang_muc": False,
            "hitl_status": created["trang_thai"],
        }


async def _gop_vao_su_co(
    dot: _Dot, can_ho: str, ket_qua: dict[str, Any], kq3: KetQuaBuoc3 | None
) -> dict[str, Any] | None:
    """Gộp cảnh báo; sau từ chối 300 giây, bằng chứng mới vẫn nguy hiểm thì mở sự cố mới.
    None = cần sự cố mới; không sửa hay thực thi lại quyết định cũ."""
    su_kien_id, muc_moi = dot.su_kien_id, ket_qua["muc_do"]
    nang_muc = _HANG_MUC[muc_moi] > _HANG_MUC[dot.muc_do]
    loai_moi = muc_moi == dot.muc_do and kq3 is not None and bool(set(incidents_of(kq3)) - dot.loai_su_co)
    now = datetime.now(UTC)
    if not (nang_muc or loai_moi):
        if dot.kiem_tra_quyet_dinh_luc is None or now >= dot.kiem_tra_quyet_dinh_luc:
            dot.kiem_tra_quyet_dinh_luc = now + timedelta(seconds=GIAY_KIEM_TRA_QUYET_DINH)
            current = await incident_store.get_history_item(su_kien_id)
            if current is not None and current["trang_thai"] == "tu_choi":
                decided = _doc_thoi_gian(current.get("quyet_dinh_luc"))
                sample = _mau_cuoi(ket_qua)
                if decided is not None:
                    remind_at = decided + timedelta(seconds=GIAY_NHAC_LAI_SAU_TU_CHOI)
                    if now >= remind_at and sample is not None and sample > decided:
                        return None
                    if now < remind_at:
                        dot.kiem_tra_quyet_dinh_luc = min(dot.kiem_tra_quyet_dinh_luc, remind_at)
        return {"su_kien_id": su_kien_id, "tao_moi": False, "nang_muc": False}

    gan_day = await incident_store.hanh_dong_gan_day(can_ho)

    def bien_doi(current: dict[str, Any]) -> ThayDoi:
        if nang_muc:
            return _nang_muc_phat_hien(current, ket_qua, kq3, gan_day, now)
        return _them_loai_phat_hien(current, ket_qua, kq3, gan_day, now)

    trang_thai, su_co = await _cap_nhat_co_thu_lai(su_kien_id, bien_doi, "nang_muc" if nang_muc else "them_loai_su_co")
    if trang_thai == "khong_con_cho":
        return None
    loai_da_ghi: list[str] = []
    if su_co is not None:  # da_cap_nhat / khong_doi: đồng bộ đợt theo bản ghi
        dot.muc_do = su_co.get("muc_do") or muc_moi
        loai_da_ghi = list((su_co.get("tu_van") or {}).get("loai_su_co") or [])
        dot.loai_su_co = frozenset(loai_da_ghi)
    if trang_thai == "da_cap_nhat":
        _log_lenh_tu_dong(su_co, now)
        _len_lich_phan_tich(su_kien_id)
        _len_lich_tu_van(su_kien_id, kq3, dot.muc_do, incident_advice.da_tu_dong(su_co["phan_tich"]), loai_da_ghi)
    return {
        "su_kien_id": su_kien_id,
        "tao_moi": False,
        "nang_muc": nang_muc and trang_thai == "da_cap_nhat",
        **({"them_loai_su_co": True} if loai_moi and trang_thai == "da_cap_nhat" else {}),
        **({"hitl_status": su_co["trang_thai"]} if su_co else {}),
    }


def _them_loai_phat_hien(
    su_co: dict[str, Any],
    ket_qua: dict[str, Any],
    kq3: KetQuaBuoc3 | None,
    da_chay_gan_day: set[str],
    now: datetime,
) -> ThayDoi:
    """Cùng mức, có thêm loại sự cố (incident_advice.them_loai_su_co): cập nhật loại, lệnh tự chạy (Khẩn
    cấp), đề xuất, và thay bằng chứng bằng cửa sổ hiện tại. Thời hạn duyệt giữ nguyên."""
    hitl = dict(su_co["phan_tich"].get("hitl") or {})
    if kq3 is None or hitl.get("muc_do") != ket_qua["muc_do"]:
        return None
    tu_van = incident_advice.them_loai_su_co(
        su_co["phan_tich"], kq3, ket_qua["muc_do"], da_chay_gan_day=da_chay_gan_day, now=now
    )
    if tu_van is None:
        return None
    phan_tich = tao_phan_tich(
        su_co["can_ho"],
        ket_qua["bang_chung"],
        hitl=hitl,
        ly_do_phat_hien=ket_qua.get("ly_do"),
        do_la=ket_qua.get("do_la"),
        tu_van=tu_van,
    )
    return phan_tich, ket_qua["bang_chung"]


def _nang_muc_phat_hien(
    su_co: dict[str, Any],
    ket_qua: dict[str, Any],
    kq3: KetQuaBuoc3 | None,
    da_chay_gan_day: set[str],
    now: datetime,
) -> ThayDoi:
    """Cao → Khẩn cấp do bằng chứng mới; thay bằng chứng bằng cửa sổ hiện tại, tự chạy lệnh `auto`
    của mức Khẩn cấp và chỉ giữ đề xuất còn phải chờ duyệt (incident_advice.tu_van_ban_dau)."""
    hitl = dict(su_co["phan_tich"].get("hitl") or {})
    if hitl.get("muc_do") == "khan_cap":
        return None
    wait = int(hitl.get("thoi_gian_cho_giay") or get_settings().incident_wait_seconds)
    # Đã ở ưu tiên Khẩn cấp do quá hạn và còn thời hạn → giữ thời hạn đang chạy.
    giu_han = hitl.get("muc_uu_tien") == "khan_cap" and hitl.get("han_duyet_luc")
    hitl.update(
        muc_do="khan_cap",
        muc_uu_tien="khan_cap",
        qua_han_duyet=False,
        thong_bao_bql="Bộ phát hiện nâng mức sự cố từ Cao lên Khẩn cấp.",
    )
    if not giu_han:
        hitl["thoi_gian_cho_giay"] = wait
        hitl["han_duyet_luc"] = _iso(now + timedelta(seconds=wait))
    phan_tich = tao_phan_tich(
        su_co["can_ho"],
        ket_qua["bang_chung"],
        hitl=hitl,
        ly_do_phat_hien=ket_qua.get("ly_do"),
        do_la=ket_qua.get("do_la"),
        tu_van=incident_advice.tu_van_ban_dau(
            kq3, "khan_cap", da_chay_gan_day=da_chay_gan_day, now=now, truoc=su_co["phan_tich"]
        ),
    )
    return phan_tich, ket_qua["bang_chung"]


# ============================================================
# 2. Hết hạn duyệt
# ============================================================


async def quet_het_han(now: datetime | None = None, *, so_toi_da: int = 200) -> int:
    """Một lượt quét sự cố chờ duyệt đã quá hạn. Trả số sự cố đã xử lý.

    Kho chỉ trả sự cố đã tới hạn, cũ nhất trước (incident_store.list_overdue): sự cố đã xử lý quá
    hạn mà BQL chưa quyết định không còn khớp nên không che sự cố khác; còn hơn `so_toi_da` sự cố
    tới hạn cùng lúc thì phần còn lại vào lượt quét sau.
    """
    now = now or datetime.now(UTC)
    so_xu_ly = 0
    for su_co in await incident_store.list_overdue(now, limit=so_toi_da):
        hitl = su_co["phan_tich"].get("hitl") or {}
        han = _doc_thoi_gian(hitl.get("han_duyet_luc"))
        if han is None or now < han:
            continue
        su_kien_id = su_co["su_kien_id"]
        try:
            if hitl.get("muc_do") == "khan_cap":
                ket_qua, _ = await _cap_nhat_co_thu_lai(su_kien_id, lambda current: _het_han_khan_cap(current, now))
                if ket_qua != "da_cap_nhat":
                    continue
                logger.warning("[HITL OVERDUE] Sự cố %s | căn %s vẫn chờ BQL", su_kien_id, su_co["can_ho"])
            else:
                ket_qua, _ = await _cap_nhat_co_thu_lai(su_kien_id, lambda current: _het_han_muc_cao(current, now))
                if ket_qua != "da_cap_nhat":
                    continue
                logger.warning("[HITL ESCALATE] Sự cố %s | căn %s quá hạn ở mức Cao", su_kien_id, su_co["can_ho"])
            so_xu_ly += 1
            await alert_delivery.notify(su_co["can_ho"], None, now, 0, su_kien_id, overdue=True)
        except SupabaseStoreError as exc:
            if exc.status_code in (404, 409):  # BQL vừa quyết định cùng lúc
                logger.info("Bỏ qua hết hạn sự cố %s: %s", su_kien_id, exc.detail)
            else:
                logger.warning("Không xử lý được hết hạn sự cố %s: %s", su_kien_id, exc.detail)
    return so_xu_ly


def _het_han_khan_cap(su_co: dict[str, Any], now: datetime) -> ThayDoi:
    """Timeout chỉ đánh dấu/nhắc BQL, không ghi quyết định hoặc thực thi đề xuất."""
    hitl = dict(su_co["phan_tich"].get("hitl") or {})
    han = _doc_thoi_gian(hitl.get("han_duyet_luc"))
    if hitl.get("muc_do") != "khan_cap" or han is None or now < han:
        return None
    hitl.update(
        han_duyet_luc=None,
        qua_han_duyet=True,
        thong_bao_bql="Đã quá hạn duyệt. " + THONG_BAO_CHO_BQL,
    )
    return {**su_co["phan_tich"], "hitl": hitl}, None


def _het_han_muc_cao(su_co: dict[str, Any], now: datetime) -> ThayDoi:
    """Cao quá hạn lần 1: nâng ưu tiên + thời hạn mới. Lần 2: đánh dấu, KHÔNG tự thực thi."""
    hitl = dict(su_co["phan_tich"].get("hitl") or {})
    han = _doc_thoi_gian(hitl.get("han_duyet_luc"))
    if hitl.get("muc_do") != "cao" or han is None or now < han:
        return None  # đã đổi kể từ lúc quét
    wait = int(hitl.get("thoi_gian_cho_giay") or get_settings().incident_wait_seconds)
    if hitl.get("muc_uu_tien") != "khan_cap":
        hitl.update(
            muc_uu_tien="khan_cap",
            leo_thang_luc=_iso(now),
            han_duyet_luc=_iso(now + timedelta(seconds=wait)),
            thong_bao_bql=(
                "BQL chưa quyết định trong thời hạn của mức Cao: đã nâng ưu tiên lên Khẩn cấp. "
                f"Mức Cao không tự thực thi; BQL có thêm {wait} giây. " + THONG_BAO_CHO_BQL
            ),
        )
    else:
        hitl.update(
            qua_han_duyet=True,
            han_duyet_luc=None,
            thong_bao_bql="Đã quá hạn hai lần. " + THONG_BAO_CHO_BQL,
        )
    return {**su_co["phan_tich"], "hitl": hitl}, None


async def chay_worker_het_han(stop: asyncio.Event, chu_ky_giay: float = 5.0) -> None:
    """Chạy trong lifespan của app: quét hết hạn định kỳ tới khi `stop` được set."""
    loi_truoc: str | None = None
    while not stop.is_set():
        try:
            await quet_het_han()
            loi_truoc = None
        except SupabaseStoreError as exc:
            # Thiếu cấu hình kho / Supabase tạm lỗi: chỉ log khi lỗi đổi, tránh spam mỗi chu kỳ.
            if exc.detail != loi_truoc:
                logger.warning("Worker hết hạn duyệt tạm dừng: %s", exc.detail)
                loi_truoc = exc.detail
        except Exception:
            logger.exception("Worker hết hạn duyệt gặp lỗi")
        try:
            await asyncio.wait_for(stop.wait(), timeout=chu_ky_giay)
        except TimeoutError:
            pass


# ============================================================
# 5. Phân tích bằng chứng bằng LLM, chạy nền
# ============================================================


def _len_lich_phan_tich(su_kien_id: int) -> None:
    if not get_settings().incident_analysis_llm:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(phan_tich_nen(su_kien_id))
    _tac_vu_nen.add(task)
    task.add_done_callback(_tac_vu_nen.discard)


async def phan_tich_nen(su_kien_id: int) -> bool:
    """Ghi bản LLM nếu sự cố còn chờ và bằng chứng chưa đổi trong lúc chờ LLM."""
    try:
        su_co = await incident_store.get_incident(su_kien_id)
        if su_co is None or su_co["trang_thai"] != TRANG_THAI_CHO_DUYET:
            return False
        bang_chung = su_co["bang_chung"]
        state = {
            "can_ho": su_co["can_ho"],
            "bang_chung": bang_chung,
            "muc_do": su_co.get("muc_do"),
            "do_la": su_co["phan_tich"].get("do_la"),
        }
        ket_qua = (await asyncio.to_thread(phan_tich_bang_chung_llm, state))["phan_tich"]
        if ket_qua["nguon"] != "llm":
            return False  # LLM tắt/lỗi: giữ bản local

        def ap_dung(current: dict[str, Any]) -> ThayDoi:
            if current["bang_chung"] != bang_chung:
                return None  # bằng chứng đã đổi → kết quả này cũ
            return {**current["phan_tich"], "nguon": "llm", "nhan_dinh": ket_qua["nhan_dinh"]}, None

        trang_thai, _ = await _cap_nhat_co_thu_lai(su_kien_id, ap_dung)
        return trang_thai == "da_cap_nhat"
    except Exception:
        logger.exception("Không hoàn tất phân tích nền sự cố %s", su_kien_id)
        return False


def _len_lich_tu_van(
    su_kien_id: int, kq3: KetQuaBuoc3 | None, muc_do: str, da_tu_dong: list[str], loai_su_co: list[str]
) -> None:
    """LLM tư vấn chạy nền; chỉ khi có OPENAI_API_KEY (không phụ thuộc INCIDENT_ANALYSIS_LLM).
    loai_su_co: loại sự cố đã ghi của sự cố lúc lên lịch."""
    if kq3 is None or not get_settings().openai_api_key:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(tu_van_nen(su_kien_id, kq3, muc_do, da_tu_dong, loai_su_co))
    _tac_vu_nen.add(task)
    task.add_done_callback(_tac_vu_nen.discard)


async def tu_van_nen(
    su_kien_id: int, kq3: KetQuaBuoc3, muc_do: str, da_tu_dong: list[str], loai_su_co: list[str]
) -> bool:
    """Ghi tư vấn LLM (giải thích, hướng dẫn bổ sung, đề xuất) nếu sự cố còn chờ, chưa đổi mức và
    chưa đổi loại sự cố.

    LLM nhận mọi loại đã ghi của sự cố (`loai_su_co`), không chỉ loại của số đo vừa tới: loại cũ
    vẫn giữ đề xuất. Kết quả về muộn sau khi sự cố có thêm loại thì bỏ — lần gọi mới đang chạy.
    Thời gian chờ LLM giữ như Bước 4: 8 giây ở mức Cao, 5 giây ở mức Khẩn cấp. LLM tắt / lỗi /
    sai định dạng thì giữ tư vấn soạn sẵn. Đề xuất đổi sau khi BQL đã mở hộp duyệt thì lần duyệt đó
    bị từ chối với 409 (incident_store.decide).
    """
    try:
        muc = incident_advice.MUC[muc_do]
        timeout = TIMEOUT_HIGH if muc_do == "cao" else TIMEOUT_EMERGENCY
        adv = await llm_advice(kq3, muc, timeout, da_tu_dong=da_tu_dong, loai_su_co=loai_su_co)
        if adv is None:
            return False

        def ap_dung(current: dict[str, Any]) -> ThayDoi:
            phan_tich = incident_advice.ap_dung_tu_van_llm(current["phan_tich"], adv, muc_do, loai_su_co)
            return None if phan_tich is None else (phan_tich, None)

        trang_thai, _ = await _cap_nhat_co_thu_lai(su_kien_id, ap_dung)
        return trang_thai == "da_cap_nhat"
    except Exception:
        logger.exception("Không hoàn tất tư vấn nền sự cố %s", su_kien_id)
        return False


# Thông tin nội bộ của BQL: ai duyệt, lý do duyệt / từ chối, lời nhắc cho BQL. Cư dân chỉ cần biết sự cố đã
# được quyết định lúc nào và kết quả (quyet_dinh, quyet_dinh_luc, ket_qua_thuc_thi).
_TRUONG_NOI_BO_BQL = ("quyet_dinh_boi", "ly_do_quyet_dinh", "thong_bao_bql")


def ban_xem_cho_cu_dan(su_co: dict[str, Any]) -> dict[str, Any]:
    """Bản cho cư dân: nội dung LLM và độ lạ chỉ dành cho BQL (docs/detection_architecture.md
    mục 4.3, 4.4); hướng dẫn LLM viết cho cư dân chỉ hiện ở mức Khẩn cấp. Thông tin nội bộ của BQL
    (_TRUONG_NOI_BO_BQL) để trống."""
    # tu_van / hanh_dong_de_xuat lưu trong phan_tich còn chứa chữ LLM viết; bản cho cư dân lấy ở
    # các trường cùng tên ngoài phan_tich, đã lọc bằng ban_cho_cu_dan.
    an = {"do_la", "tu_van", "hanh_dong_de_xuat"}
    phan_tich = {k: v for k, v in (su_co.get("phan_tich") or {}).items() if k not in an}
    if phan_tich.get("nguon") == "llm":
        phan_tich.update(
            nguon="local",
            nhan_dinh=phan_tich.get("nhan_dinh_co_ban") or "Cảnh báo từ bộ phát hiện.",
        )
    ket_qua = incident_advice.ban_cho_cu_dan({**su_co, "phan_tich": phan_tich})
    for truong in _TRUONG_NOI_BO_BQL:
        if truong in ket_qua:
            ket_qua[truong] = None
    return ket_qua
