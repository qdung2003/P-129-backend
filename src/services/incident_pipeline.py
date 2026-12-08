"""Luồng sự cố tự động: số đo → phát hiện → mở / gộp sự cố → hết hạn duyệt → phân tích nền.

- Phát hiện: BoPhatHienCamBien (sensor_graph đủ 4 bước), bằng chứng là cửa sổ mẫu gần nhất.
- Chỉ mở sự cố ở mức Cao hoặc Khẩn cấp: Thấp chỉ ghi log, Trung bình chỉ thông báo
  (schemas.MucNguyHiem).
- Gộp theo đợt cảnh báo: mỗi căn một sự cố cho tới khi số đo về bình thường. Sự cố đang
  chờ được nâng mức Cao → Khẩn cấp khi bằng chứng mới nặng hơn; nếu sự cố của đợt đã
  được quyết định mà mức mới cao hơn thì mở sự cố mới.
- Hết hạn duyệt không được coi là đồng ý: Khẩn cấp chỉ đánh dấu quá hạn và nhắc BQL;
  Cao nâng ưu tiên lên Khẩn cấp, nhắc BQL rồi đánh dấu nếu quá hạn lần nữa.
  Hành động đề xuất luôn chờ BQL quyết định duyệt hoặc từ chối.
- Phân tích LLM chạy nền, chỉ BQL thấy; cư dân nhận bản tóm tắt local.

Trạng thái đợt cảnh báo giữ trong bộ nhớ nên chỉ đúng với một process (giống khoá phiên
chat ở routes.py). Đợt kết thúc khi số đo (đủ 4 đầu dò) về bình thường hoặc số đo của căn ngắt quá
noi_tiep_dot_canh_bao_toi_da_giay; cảnh báo sau đó mở sự cố mới, không gắn vào sự cố cũ còn
chờ duyệt. Vừa khởi động (chưa biết gì về căn) thì tra sự cố đang chờ trong kho và chỉ nối tiếp
khi bằng chứng cuối của nó cách số đo mới không quá khoảng đó; thời hạn duyệt nằm trong kho nên
worker hết hạn không mất việc.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import weakref
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from src.agents.evidence_analysis import phan_tich_bang_chung, phan_tich_bang_chung_llm
from src.agents.tools.window_buffer import lay_window_buffer
from src.config import get_settings
from src.models.incidents import CanhBaoRequest
from src.services import incident_store
from src.services.incident_store import TRANG_THAI_CHO_DUYET, SupabaseStoreError
from src.services.sensor_detection import BoPhatHienCamBien

logger = logging.getLogger("ai20k.incident_pipeline")

THONG_BAO_CHO_BQL = (
    "BQL quyết định duyệt hoặc từ chối hành động đề xuất. Hết thời gian chờ không được coi là đồng ý."
)
_HANG_MUC = {"cao": 1, "khan_cap": 2}
_COT_SO_DO = ("nhiet_do", "khoi", "gas", "nuoc")
_SO_LAN_THU_CAP_NHAT = 3

_bo_phat_hien = BoPhatHienCamBien()
_khoa_phat_hien = threading.Lock()
# can_ho -> đợt cảnh báo đang diễn ra: (su_kien_id, mức cao nhất đã mở trong đợt, thời điểm số đo
# không bình thường gần nhất của đợt). None = đợt đã kết thúc trong process này; không có khóa = chưa
# biết (vừa khởi động) → tra sự cố đang chờ trong kho.
_dot_canh_bao: dict[str, tuple[int, str, datetime] | None] = {}
_khoa_can_ho: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()
_tac_vu_nen: set[asyncio.Task] = set()

# (phan_tich mới, bang_chung mới hoặc None); None = không cần đổi gì
ThayDoi = tuple[dict[str, Any], list[dict[str, Any]] | None] | None


def dat_lai_trang_thai() -> None:
    """Xoá trạng thái phát hiện và đợt cảnh báo trong bộ nhớ (dùng trong test)."""
    global _bo_phat_hien
    with _khoa_phat_hien:
        _bo_phat_hien = BoPhatHienCamBien()
        lay_window_buffer().xoa_het()
    _dot_canh_bao.clear()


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
) -> dict[str, Any]:
    """Phân tích local + dữ liệu luồng duyệt, lưu chung trong cột phan_tich.

    do_la: câu độ lạ so với chính vị trí (docs/detection_architecture.md mục 4.4), chỉ BQL thấy.
    """
    co_ban = phan_tich_bang_chung({"can_ho": can_ho, "bang_chung": bang_chung})["phan_tich"]
    return {
        **co_ban,
        # Bản local luôn giữ lại: cư dân chỉ được xem bản này, kể cả khi đã có bản LLM.
        "nhan_dinh_co_ban": co_ban["nhan_dinh"],
        "ly_do_phat_hien": ly_do_phat_hien,
        "do_la": do_la,
        "phien_ban": 1,
        "hitl": hitl,
    }


async def _cap_nhat_co_thu_lai(
    su_kien_id: int, bien_doi: Callable[[dict[str, Any]], ThayDoi]
) -> tuple[str, dict[str, Any] | None]:
    """Đọc → biến đổi → ghi có kiểm tra phiên bản; ghi hụt vì bị sửa đồng thời thì thử lại.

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
        saved = await incident_store.update_pending(
            su_kien_id,
            int(su_co["phan_tich"].get("phien_ban") or 0),
            phan_tich=phan_tich,
            bang_chung=bang_chung,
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
    # sensor_graph chạy asyncio.run riêng → đặt trong thread, không chặn event loop.
    ket_qua = await asyncio.to_thread(_danh_gia, row)
    trang_thai = ket_qua["trang_thai"]
    thieu_dau_do = any(row[cot] is None for cot in _COT_SO_DO)
    if trang_thai == "binh_thuong" and not thieu_dau_do:
        _dot_canh_bao[can_ho] = None  # về bình thường: hết đợt
    # Thiếu đầu dò mà phần còn lại bình thường: chưa biết cảm biến đã mất về bình thường chưa, nên
    # không kết thúc đợt (cũng không kéo dài); đợt tự hết sau noi_tiep_dot_canh_bao_toi_da_giay.
    elif trang_thai == "theo_doi" and (dot := _dot_canh_bao.get(can_ho)) is not None:
        # Thấp / Trung bình giữa đợt: đợt còn tiếp diễn, trừ khi số đo đã ngắt quá lâu.
        _dot_canh_bao[can_ho] = (dot[0], dot[1], thoi_gian) if _con_trong_dot(dot[2], thoi_gian) else None
    if trang_thai != "canh_bao":
        return {"trang_thai": trang_thai, "muc_do": ket_qua.get("muc_do")}

    su_co = await _mo_hoac_gop_su_co(can_ho, ket_qua, thoi_gian)
    return {"trang_thai": trang_thai, "muc_do": ket_qua["muc_do"], **su_co}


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


async def _dot_hien_tai(can_ho: str, thoi_gian: datetime) -> tuple[int, str] | None:
    """(su_kien_id, mức của đợt) mà cảnh báo lúc `thoi_gian` thuộc về, hoặc None để mở sự cố mới."""
    if can_ho in _dot_canh_bao:
        dot = _dot_canh_bao[can_ho]
        if dot is not None and _con_trong_dot(dot[2], thoi_gian):
            return dot[0], dot[1]
        return None  # đợt trước đã kết thúc trong process này: không gắn vào sự cố cũ

    # Vừa khởi động: nối tiếp sự cố đang chờ của căn nếu bằng chứng của nó còn gần.
    dang_cho = await incident_store.pending_for_apartment(can_ho)
    if dang_cho is not None and _con_trong_dot(_mau_cuoi(dang_cho), thoi_gian):
        return dang_cho["su_kien_id"], dang_cho.get("muc_do") or "cao"
    if dang_cho is not None:
        logger.info(
            "Không nối tiếp sự cố %s của %s: bằng chứng cuối đã cũ, mở sự cố mới", dang_cho["su_kien_id"], can_ho
        )
    return None


async def _mo_hoac_gop_su_co(can_ho: str, ket_qua: dict[str, Any], thoi_gian: datetime) -> dict[str, Any]:
    ket_qua = {**ket_qua, "bang_chung": _bang_chung_lien_tuc(ket_qua["bang_chung"])}
    muc_moi = ket_qua["muc_do"]
    async with _khoa(can_ho):
        dot = await _dot_hien_tai(can_ho, thoi_gian)

        if dot is not None:
            su_kien_id, muc_dot = dot
            _dot_canh_bao[can_ho] = (su_kien_id, muc_dot, thoi_gian)
            if _HANG_MUC[muc_moi] <= _HANG_MUC[muc_dot]:
                return {"su_kien_id": su_kien_id, "tao_moi": False, "nang_muc": False}

            ket_qua_cap_nhat, su_co = await _cap_nhat_co_thu_lai(
                su_kien_id, lambda current: _nang_muc_phat_hien(current, ket_qua)
            )
            if ket_qua_cap_nhat in ("da_cap_nhat", "khong_doi", "xung_dot"):
                if ket_qua_cap_nhat != "xung_dot":
                    _dot_canh_bao[can_ho] = (su_kien_id, muc_moi, thoi_gian)
                if ket_qua_cap_nhat == "da_cap_nhat":
                    _len_lich_phan_tich(su_kien_id)
                return {
                    "su_kien_id": su_kien_id,
                    "tao_moi": False,
                    "nang_muc": ket_qua_cap_nhat == "da_cap_nhat",
                    **({"hitl_status": su_co["trang_thai"]} if su_co else {}),
                }
            # khong_con_cho: sự cố của đợt đã được quyết định mà mức mới cao hơn → mở sự cố mới.

        phan_tich = tao_phan_tich(
            can_ho,
            ket_qua["bang_chung"],
            hitl=tao_hitl(muc_moi, datetime.now(UTC)),
            ly_do_phat_hien=ket_qua.get("ly_do"),
            do_la=ket_qua.get("do_la"),
        )
        created = await incident_store.create_from_evidence(can_ho, ket_qua["bang_chung"], phan_tich)
        _dot_canh_bao[can_ho] = (created["su_kien_id"], muc_moi, thoi_gian)
        _len_lich_phan_tich(created["su_kien_id"])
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


def _nang_muc_phat_hien(su_co: dict[str, Any], ket_qua: dict[str, Any]) -> ThayDoi:
    """Cao → Khẩn cấp do bằng chứng mới; thay bằng chứng bằng cửa sổ hiện tại."""
    hitl = dict(su_co["phan_tich"].get("hitl") or {})
    if hitl.get("muc_do") == "khan_cap":
        return None
    now = datetime.now(UTC)
    wait = int(hitl.get("thoi_gian_cho_giay") or get_settings().incident_wait_seconds)
    # Đã ở ưu tiên Khẩn cấp do quá hạn và còn thời hạn → giữ thời hạn đang chạy.
    giu_han = hitl.get("muc_uu_tien") == "khan_cap" and hitl.get("han_duyet_luc")
    hitl.update(
        muc_do="khan_cap",
        muc_uu_tien="khan_cap",
        nang_muc_phat_hien_luc=_iso(now),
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
    )
    return phan_tich, ket_qua["bang_chung"]


async def tao_su_co_thu_cong(canh_bao: CanhBaoRequest, actor: str) -> dict[str, Any]:
    """POST /su_co: BQL tự mở sự cố mức Cao (không tự thực thi, không phân tích LLM)."""
    evidence = {
        "can_ho": canh_bao.can_ho,
        "thoi_gian": canh_bao.thoi_gian,
        "nhiet_do": canh_bao.nhiet_do,
        "khoi": canh_bao.khoi,
        "gas": canh_bao.gas,
        "nuoc": canh_bao.nuoc,
        "trang_thai": canh_bao.trang_thai,
        "ly_do": canh_bao.ly_do,
    }
    phan_tich = tao_phan_tich(
        canh_bao.can_ho, [evidence], hitl=tao_hitl("cao", datetime.now(UTC)), ly_do_phat_hien=canh_bao.ly_do
    )
    phan_tich["nhan_dinh"] = phan_tich["nhan_dinh_co_ban"] = canh_bao.ly_do
    return await incident_store.create_from_evidence(canh_bao.can_ho, [evidence], phan_tich, actor=actor)


# ============================================================
# 2. Hết hạn duyệt
# ============================================================


async def quet_het_han(now: datetime | None = None) -> int:
    """Một lượt quét sự cố chờ duyệt đã quá hạn. Trả số sự cố đã xử lý."""
    now = now or datetime.now(UTC)
    so_xu_ly = 0
    for su_co in await incident_store.list_pending(limit=200):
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
        han_duyet_truoc=hitl.get("han_duyet_luc"),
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
    hitl["han_duyet_truoc"] = hitl.get("han_duyet_luc")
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


def an_phan_tich_llm(su_co: dict[str, Any]) -> dict[str, Any]:
    """Bản cho cư dân: nội dung LLM và độ lạ chỉ dành cho BQL (docs/detection_architecture.md
    mục 4.3, 4.4)."""
    phan_tich = {k: v for k, v in (su_co.get("phan_tich") or {}).items() if k != "do_la"}
    if phan_tich.get("nguon") == "llm":
        phan_tich.update(
            nguon="local",
            nhan_dinh=phan_tich.get("nhan_dinh_co_ban") or "Cảnh báo từ bộ phát hiện.",
        )
    return {**su_co, "phan_tich": phan_tich}
