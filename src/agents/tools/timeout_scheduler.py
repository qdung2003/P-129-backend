"""
src/agents/tools/timeout_scheduler.py
========================================
Scheduler nền (background asyncio task), chạy ĐỘC LẬP với các request
xử lý dữ liệu cảm biến, có nhiệm vụ DUY NHẤT: quét HitlRegistry mỗi
giây, và với mỗi yêu cầu HITL đã quá han_giay (mặc định 300s = 5 phút)
mà CHƯA ai duyệt/từ chối thủ công, TỰ GỌI graph.ainvoke(Command(resume=
"timeout")) để graph tiếp tục chạy với quyết định "timeout" (coi như
KHÔNG được duyệt - không tự động kích thiết bị đã đề xuất).

CÁCH CHẠY: gọi chay_scheduler_nen(graph) 1 LẦN khi ứng dụng khởi động
(vd trong src/main.py lúc startup của FastAPI), chạy nó như 1 asyncio
task nền song song với phần phục vụ request, KHÔNG gọi trong request
handler.

VÌ SAO DÙNG ĐỒNG HỒ THẬT (datetime.now()), KHÔNG PHẢI ĐẾM VÒNG LẶP:
Yêu cầu BTC là "timeout 5 phút KHÔNG TUA NHANH" - nghĩa là thời gian
chờ phải tính bằng giây thực tế trôi qua, không phụ thuộc vào agent
xử lý nhanh hay chậm. HitlRegistry.lay_cac_yeu_cau_qua_han() đã dùng
datetime.now(timezone.utc) - đồng hồ hệ thống thật.
"""

from __future__ import annotations

import asyncio
import logging

from langgraph.types import Command

from src.agents.tools.hitl_registry import lay_hitl_registry

log = logging.getLogger(__name__)

KHOANG_QUET_GIAY = 1.0  # quét registry mỗi 1 giây


async def _xu_ly_1_vong_quet(graph) -> None:
    registry = lay_hitl_registry()
    cac_yeu_cau_qua_han = registry.lay_cac_yeu_cau_qua_han()

    for muc in cac_yeu_cau_qua_han:
        # danh_dau_da_xu_ly() trả về False nếu 1 người thật vừa duyệt
        # NGAY TRƯỚC khi scheduler kịp xử lý (race condition) - khi đó
        # BỎ QUA, không resume đè lên quyết định của người thật.
        da_danh_dau = registry.danh_dau_da_xu_ly(muc.id_yeu_cau, "timeout")
        if not da_danh_dau:
            continue

        log.warning(
            "[HITL TIMEOUT] Yêu cầu %s (căn hộ %s) quá hạn %ds không ai duyệt - tự động coi là KHÔNG DUYỆT (timeout).",
            muc.id_yeu_cau,
            muc.can_ho,
            muc.han_giay,
        )
        try:
            await graph.ainvoke(
                Command(resume="timeout"),
                config={"configurable": {"thread_id": muc.thread_id}},
            )
        except Exception as loi:
            # Lỗi resume (vd thread_id không còn tồn tại trong
            # checkpointer, agent đã restart) KHÔNG được làm scheduler
            # chết - chỉ log và tiếp tục vòng quét sau.
            log.error("Lỗi khi tự động resume timeout cho %s: %s", muc.id_yeu_cau, loi)


async def chay_scheduler_nen(graph) -> None:
    """Vòng lặp vô hạn - gọi 1 lần lúc khởi động app, chạy nền mãi mãi
    (thường dùng asyncio.create_task(chay_scheduler_nen(agent)) trong
    sự kiện startup của FastAPI)."""
    log.info("Scheduler timeout HITL đã khởi động, quét mỗi %.1fs", KHOANG_QUET_GIAY)
    while True:
        try:
            await _xu_ly_1_vong_quet(graph)
        except Exception as loi:
            log.error("Lỗi không mong muốn trong vòng quét scheduler: %s", loi)
        await asyncio.sleep(KHOANG_QUET_GIAY)
