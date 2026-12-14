"""Mô phỏng 20 cảm biến realtime trong process backend — không dùng MQTT/EMQX.

Mỗi giây, 5 vị trí × 4 cảm biến đi cùng pipeline với bản tin MQTT cũ
(`xu_ly_dong_cam_bien_realtime` + luồng sự cố).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from src.agents.tools.rule_threshold import BANG_T1, BANG_T2, nguong_hieu_speed
from src.config import get_settings
from src.ml.nhieu_cam_bien import them_nhieu
from src.services.sensor_data_second import VI_TRI_HOP_LE

log = logging.getLogger("sensor_simulator")

TOPIC_TEMPLATE = "building/{vi_tri}/sensors"
CAN_HO = ("1", "2", "3", "4")
HANH_LANG = "0"
VI_TRI = (HANH_LANG, *CAN_HO)
CAM_BIEN = ("khoi", "gas", "nhiet_do", "nuoc")
COT_CAM_BIEN = {"nhiet_do": "nhiet_do_C", "khoi": "khoi_ppm", "gas": "gas_pct_lel", "nuoc": "muc_nuoc_cm"}
GAS_NEN_PCT_LEL = 0.5
NUOC_NEN_CM = 0.2
NEN = (28.0, 6.0, GAS_NEN_PCT_LEL, NUOC_NEN_CM)
MUC_TOC_DO = {"thap": 0, "trung_binh": 1, "cao": 2, "khan_cap": 3}
Muc = Literal["thap", "trung_binh", "cao", "khan_cap"]

assert set(VI_TRI) == set(VI_TRI_HOP_LE)


def dinh_theo_muc(muc: str) -> tuple[float, ...]:
    index = MUC_TOC_DO[muc]
    dinh = []
    for cot in COT_CAM_BIEN.values():
        bang = BANG_T1[cot]
        dinh.append(
            round((bang[index].nguong + bang[index + 1].nguong) / 2 if index < 3 else bang[index].nguong * 1.2, 6)
        )
    return tuple(dinh)


def toc_do_theo_muc(muc: str) -> tuple[float, ...]:
    index = MUC_TOC_DO[muc]
    thoi_gian_tang = max(int(BANG_T2[cot][index].giay) + 3 for cot in COT_CAM_BIEN.values())
    rates = []
    for cot, nen, dinh in zip(COT_CAM_BIEN.values(), NEN, dinh_theo_muc(muc), strict=True):
        nguong = [hieu / ((dong.giay - 3) / 2) for dong, hieu in zip(BANG_T2[cot], nguong_hieu_speed(cot), strict=True)]
        # s = T1 + T2/2: khi T1 đã đạt mức đích, T2 >= 2 sẽ đẩy mức gộp lên thêm.
        # Giữ tốc độ dưới mọi dòng T2 từ Trung bình trở lên (có biên an toàn 10%).
        if index < 3:
            rate = 0.9 * min(nguong[1:])
            if muc == "cao" and cot == "khoi_ppm":
                # Khói cần đi từ 6 tới 200 ppm; tăng nhanh trước rồi giảm tốc trước ngưỡng Cao.
                rate = 0.9 * nguong[3]
        else:
            rate = min(nguong[index] * 1.1, (dinh - nen) / thoi_gian_tang)
        rates.append(rate)
    return tuple(rates)


TOC_DO = {muc: toc_do_theo_muc(muc) for muc in MUC_TOC_DO}


def gioi_han_do() -> tuple[float, ...]:
    settings = get_settings()
    return (
        settings.gioi_han_nhiet_do[1],
        settings.gioi_han_khoi[1],
        settings.gioi_han_gas[1],
        settings.gioi_han_muc_nuoc[1],
    )


def so_do_theo_thoi_gian(elapsed: float, *, muc: str = "thap") -> tuple[str, float, float, float, float]:
    elapsed = max(0.0, elapsed)
    gia_tri = []
    for cot, nen, rate, tran in zip(COT_CAM_BIEN.values(), NEN, TOC_DO[muc], dinh_theo_muc(muc), strict=True):
        tang = rate * elapsed
        if muc == "cao" and cot == "khoi_ppm":
            cham = TOC_DO["trung_binh"][1]  # tốc độ khói chỉ cho T2 tối đa mức Thấp
            cua_so = max(dong.giay + 3 for dong in BANG_T2[cot][1:])
            bat_dau_cham = BANG_T1[cot][2].nguong - cham * cua_so
            giay_chuyen = (bat_dau_cham - nen) / rate
            # Trước khi chạm 200 ppm, mọi cửa sổ T2 >= 2 đã nằm trọn trong đoạn tăng chậm.
            tang = rate * min(elapsed, giay_chuyen) + cham * max(0.0, elapsed - giay_chuyen)
        gia_tri.append(round(min(tran, nen + tang), 6))
    phase = "BINH THUONG" if elapsed == 0 else f"TOC DO {muc.upper()}"
    return phase, *gia_tri


def topic_cho(vi_tri: str) -> str:
    return TOPIC_TEMPLATE.format(vi_tri=vi_tri)


def so_do_kich_ban(elapsed: float, scenario: str):
    t = max(0.0, elapsed)
    normal = ("BINH THUONG", 28.0, 6.0, 0.5, 0.2)

    if scenario == "normal":
        return normal
    if scenario == "spike":
        if 10 <= t < 12:
            return "GAS VOT 2 GIAY", 28.0, 6.0, 26.0, 0.2
        return normal
    if scenario == "high":
        return "GAS CAO - CHO BQL", 28.0, 6.0, 8.5, 0.2
    if scenario == "critical":
        return "KHAN CAP - CHUA DU F3", 58.0, 6.0, 0.5, 0.2
    if scenario == "trend":
        return "NHIET TANG THEO T2", round(min(42.0, 28.0 + 0.12 * t), 2), 6.0, 0.5, 0.2
    if scenario == "f3-gas":
        return "F3 GAS - MO PHONG", 28.0, 6.0, 26.0, 0.2
    if scenario == "f3-fire":
        return "F3 NHIET VA KHOI - MO PHONG", 72.0, 40.0, 0.5, 0.2
    if scenario == "recovery":
        if t < 25:
            return "DOT CANH BAO 1", 28.0, 6.0, 8.5, 0.2
        if t < 110:
            return normal
        return "DOT CANH BAO 2", 28.0, 6.0, 8.5, 0.2
    raise ValueError(f"Kich ban khong hop le: {scenario}")


def tao_ban_tin(
    vi_tri: str,
    elapsed: float,
    now: datetime | None = None,
    *,
    chay: bool = True,
    muc: str = "thap",
    rng=None,
    trang_thai_nhieu: dict[str, dict] | None = None,
    scenario: str = "legacy",
) -> tuple[str, dict]:
    if scenario == "legacy":
        phase, heat, smoke, gas, water = so_do_theo_thoi_gian(elapsed if chay else 0.0, muc=muc)
    else:
        phase, heat, smoke, gas, water = so_do_kich_ban(elapsed if chay else 0.0, scenario if chay else "normal")
    gia_tri = {"nhiet_do": heat, "khoi": smoke, "gas": gas, "nuoc": water}
    if rng is not None:
        gia_tri = {
            ten: max(
                0.0,
                float(
                    them_nhieu(
                        COT_CAM_BIEN[ten],
                        v,
                        rng,
                        None if trang_thai_nhieu is None else trang_thai_nhieu.setdefault(ten, {}),
                    )
                ),
            )
            for ten, v in gia_tri.items()
        }
        gia_tri = {ten: min(tran, gia_tri[ten]) for ten, tran in zip(COT_CAM_BIEN, gioi_han_do(), strict=True)}
    return phase, {
        "message_id": str(uuid4()),
        "can_ho": vi_tri,
        "thoi_gian": (now or datetime.now(UTC)).isoformat(),
        **gia_tri,
    }


OnSample = Callable[[dict[str, Any]], None]


@dataclass
class TrangThaiMoPhong:
    running: bool = False
    muc: Muc = "thap"
    vi_tri: list[str] = field(default_factory=list)
    started: float = 0.0
    sent: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "chay": self.running,
            "muc": self.muc,
            "can_ho": list(self.vi_tri),
            "so_ban_tin": self.sent,
        }


_state = TrangThaiMoPhong()
_on_sample: OnSample | None = None


def gan_callback(callback: OnSample | None) -> None:
    global _on_sample
    _on_sample = callback


def trang_thai() -> dict[str, Any]:
    return _state.as_dict()


def dat_mo_phong(*, chay: bool, can_ho: list[str] | None = None, muc: Muc = "thap") -> dict[str, Any]:
    """chay=False dừng gửi. chay=True: can_ho rỗng = mọi vị trí nền; có can_ho thì những vị trí đó tăng theo muc."""
    hop_le = [v for v in (can_ho or []) if v in VI_TRI]
    _state.running = chay
    _state.muc = muc
    _state.vi_tri = hop_le if chay else []
    _state.started = time.monotonic()
    _state.sent = 0
    return trang_thai()


async def _gui_mot_giay() -> None:
    from src.services.mqtt_service import xu_ly_dong_cam_bien_realtime

    elapsed = time.monotonic() - _state.started
    now = datetime.now(UTC)
    chay_o = set(_state.vi_tri)
    callback = _on_sample
    for vi_tri in VI_TRI:
        _, payload = tao_ban_tin(vi_tri, elapsed, now, chay=vi_tri in chay_o, muc=_state.muc)
        ket_qua = await asyncio.to_thread(
            xu_ly_dong_cam_bien_realtime,
            topic_cho(vi_tri),
            payload,
        )
        _state.sent += 1
        goc = ket_qua.get("du_lieu_goc") if ket_qua.get("thanh_cong") else None
        if goc and callback is not None:
            callback(goc)


async def chay_worker(stop: asyncio.Event) -> None:
    log.info("Worker mô phỏng cảm biến đã sẵn sàng (không dùng MQTT broker).")
    while not stop.is_set():
        if not _state.running:
            try:
                await asyncio.wait_for(stop.wait(), timeout=0.25)
            except TimeoutError:
                continue
            continue
        moc = time.monotonic()
        try:
            await _gui_mot_giay()
        except Exception as exc:
            log.warning("Mô phỏng bỏ một giây: %s", exc)
        con_lai = 1.0 - (time.monotonic() - moc)
        if con_lai > 0:
            try:
                await asyncio.wait_for(stop.wait(), timeout=con_lai)
            except TimeoutError:
                pass
