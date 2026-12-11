"""
src/agents/nodes/alert_hitl.py
================================
Node(s) Bước 4: CẢNH BÁO / HITL, nhận ket_qua_buoc3 (4 mức), quyết
định hành động theo đúng bảng BTC đã chốt:

  THAP        -> chỉ ghi log, không thông báo ai, không hành động gì.
  TRUNG_BINH  -> thông báo Kỹ thuật BQL xem xét, KHÔNG tự động kích gì (không gọi LLM).
  CAO         -> thông báo Kỹ thuật BQL; LLM (hoặc template) giải thích + đề xuất hành
                 động + hướng dẫn cư dân. Mọi hành động PHẢI chờ người duyệt (HITL).
  KHAN_CAP    -> thông báo khẩn (template, kèm hướng dẫn cố định) cho BQL và cư dân, rồi
                 TỰ ĐỘNG chạy ngay các hành động `auto` của loại sự cố (action_policy.py:
                 cháy/gas -> van gas khu + chuông khu; ngập -> chuông khu + van nước khu;
                 không nhận ra loại -> tất cả), bỏ qua HITL.
                 LLM chạy SAU CÙNG (timeout 5 giây) để không làm trễ phản ứng cứu mạng,
                 chỉ gửi bổ sung; hành động LLM đề xuất thêm luôn chờ HITL.

interrupt() nằm ở node riêng node_hitl_cho_duyet. Lý do: khi resume, LangGraph chạy lại
node chứa interrupt() từ đầu. Nếu để chung với phần gọi LLM thì LLM bị gọi lại (tốn tiền,
đầu ra khác -> hành động được duyệt khác hành động người duyệt đã xem), thông báo gửi trùng,
registry đăng ký trùng. Tách ra thì phần chạy lại chỉ còn vài dòng tất định.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime

from langgraph.types import interrupt

from src.agents.state import AgentState
from src.agents.tools.action_policy import auto_actions, can_auto, is_known
from src.agents.tools.hitl_registry import lay_hitl_registry
from src.agents.tools.llm_advisor import (
    TEN_MUC,
    TIMEOUT_EMERGENCY,
    TIMEOUT_HIGH,
    Advice,
    advise,
    incidents_of,
    llm_advice,
    mo_ta_ly_do,
    template_advice,
)
from src.agents.tools.notification_stub import gui_thong_bao
from src.models.schemas import HanhDong, KetQuaBuoc3, KetQuaBuoc4, MucNguyHiem, YeuCauHITL

log = logging.getLogger(__name__)

HAN_PHE_DUYET_GIAY = 60  # 1 phút (mô phỏng tua nhanh gấp 4 lần); timeout_scheduler.py resume khi hết hạn


def _tao_noi_dung_thong_bao(ket_qua_buoc3: KetQuaBuoc3) -> str:
    """Soạn nội dung thông báo dạng text đơn giản. Tách hàm riêng để
    dễ test nội dung mà không cần chạy cả node.

    Mức và lý do viết cho người đọc (llm_advisor.TEN_MUC, mo_ta_ly_do), vd "[Trung bình] … Lý do: khói
    51 ppm (giá trị: Trung bình).", không dùng mã ly_do_rule. Tổ hợp tương quan chỉ ghi khi có."""
    ly_do = "; ".join(mo_ta_ly_do(ket_qua_buoc3.ket_qua_buoc2.ket_qua_rule)) or "không có"
    noi_dung = f"[{TEN_MUC[ket_qua_buoc3.muc_cuoi]}] Căn hộ {ket_qua_buoc3.can_ho} lúc {ket_qua_buoc3.thoi_gian}. Lý do: {ly_do}."
    to_hop = ket_qua_buoc3.ket_qua_tuong_quan.to_hop_nguy_hiem_phat_hien
    return f"{noi_dung} Tổ hợp tương quan: {', '.join(to_hop)}." if to_hop else noi_dung


def _format_guide(guide: list[str]) -> str:
    return "\n".join(f"- {g}" for g in guide)


def _ket_qua(kq3: KetQuaBuoc3, muc: MucNguyHiem, **them) -> dict:
    """Gói KetQuaBuoc4 thành dict cho state."""
    return {
        "ket_qua_buoc4": KetQuaBuoc4(
            can_ho=kq3.can_ho,
            thoi_gian=kq3.thoi_gian,
            muc_cuoi=muc,
            **them,
        ).model_dump()
    }


def _tao_yeu_cau(
    state: AgentState,
    kq3: KetQuaBuoc3,
    muc: MucNguyHiem,
    de_xuat: Iterable[tuple[str, str]],
    adv: Advice,
) -> YeuCauHITL:
    """Tạo YeuCauHITL (hành động trùng tên chỉ giữ lần đầu) và đăng ký vào registry đúng
    1 lần, ở node này - KHÔNG nằm trong node có interrupt()."""
    gop: dict[str, str] = {}
    for ten, ly_do in de_xuat:
        gop.setdefault(ten, ly_do)
    hanh_dong = [
        HanhDong(ten_hanh_dong=ten, can_ho=kq3.can_ho, tu_dong_thuc_thi=False, ly_do=ly_do)
        for ten, ly_do in gop.items()
    ]
    id_yeu_cau = f"hitl_{uuid.uuid4().hex[:12]}"
    yeu_cau = YeuCauHITL(
        id_yeu_cau=id_yeu_cau,
        can_ho=kq3.can_ho,
        muc_nguy_hiem=muc,
        hanh_dong_de_xuat=hanh_dong,
        thoi_diem_tao=datetime.now(UTC).isoformat(),
        han_phe_duyet_giay=HAN_PHE_DUYET_GIAY,
        giai_thich=adv.explanation,
        huong_dan_cu_dan=adv.guide,
        nguon_tu_van=adv.source,
    )
    thread_id = state.get("metadata", {}).get("thread_id", "unknown")
    lay_hitl_registry().dang_ky(id_yeu_cau, thread_id, kq3.can_ho, HAN_PHE_DUYET_GIAY)
    return yeu_cau


async def node_alert_hitl(state: AgentState) -> dict:
    """Node LangGraph Bước 4 - router nội bộ theo 4 mức. Node này KHÔNG gọi interrupt();
    nếu cần HITL thì ghi yeu_cau_hitl_moi vào state và graph chuyển sang
    node_hitl_cho_duyet."""
    ket_qua_buoc3 = KetQuaBuoc3(**state["ket_qua_buoc3"])
    muc = ket_qua_buoc3.muc_cuoi
    noi_dung = _tao_noi_dung_thong_bao(ket_qua_buoc3)

    if muc == MucNguyHiem.AN_TOAN:
        # Không có gì để làm - không ghi log, không thông báo, tránh
        # làm ngập log với hàng nghìn dòng "an toàn" vô ích.
        return _ket_qua(ket_qua_buoc3, muc)

    if muc == MucNguyHiem.THAP:
        log.info("[THẤP] %s", noi_dung)
        return _ket_qua(ket_qua_buoc3, muc)

    if muc == MucNguyHiem.TRUNG_BINH:
        gui_thong_bao("ky_thuat_bql", noi_dung, muc.name, ket_qua_buoc3.can_ho)
        return _ket_qua(ket_qua_buoc3, muc, thong_bao_da_gui=["ky_thuat_bql"])

    if muc == MucNguyHiem.CAO:
        return await _xu_ly_muc_cao(state, ket_qua_buoc3, noi_dung)

    if muc == MucNguyHiem.KHAN_CAP:
        return await _xu_ly_muc_khan_cap(state, ket_qua_buoc3, noi_dung)

    raise ValueError(f"Mức nguy hiểm không xác định: {muc}")  # phòng vệ, không nên xảy ra


async def _xu_ly_muc_cao(state: AgentState, kq3: KetQuaBuoc3, noi_dung: str) -> dict:
    """CAO: thông báo Kỹ thuật BQL NGAY (template), rồi LLM (timeout 8 giây, lỗi ->
    template) soạn giải thích + đề xuất + hướng dẫn. Mọi hành động chỉ là ĐỀ XUẤT
    (tu_dong_thuc_thi=False), chờ node_hitl_cho_duyet."""
    gui_thong_bao("ky_thuat_bql", noi_dung, "CAO", kq3.can_ho)

    adv = await advise(kq3, MucNguyHiem.CAO, TIMEOUT_HIGH)
    yeu_cau = _tao_yeu_cau(state, kq3, MucNguyHiem.CAO, adv.actions, adv)

    if adv.source == "llm":
        # Bảng mức không quy định gửi cư dân ở mức CAO nên chỉ gửi bổ sung cho BQL;
        # BQL xem hướng dẫn đề xuất rồi tự quyết.
        gui_thong_bao(
            "ky_thuat_bql",
            f"[BỔ SUNG] Giải thích: {adv.explanation}\nHướng dẫn cư dân đề xuất:\n{_format_guide(adv.guide)}",
            "CAO",
            kq3.can_ho,
        )
    return _ket_qua(
        kq3,
        MucNguyHiem.CAO,
        thong_bao_da_gui=["ky_thuat_bql"],
        yeu_cau_hitl_moi=yeu_cau,
        giai_thich=adv.explanation,
        huong_dan_cu_dan=adv.guide,
        nguon_tu_van=adv.source,
    )


async def _xu_ly_muc_khan_cap(state: AgentState, kq3: KetQuaBuoc3, noi_dung: str) -> dict:
    """KHAN_CAP - THỨ TỰ CỐ ĐỊNH để LLM không bao giờ làm trễ phản ứng cứu mạng:
      (1) thông báo template (kèm hướng dẫn cố định cho cư dân);
      (2) tự chạy hành động `auto` của loại sự cố, bỏ qua HITL;
      (3) SAU ĐÓ mới gọi LLM (timeout 5 giây), chỉ để gửi bổ sung; hành động LLM đề xuất
          thêm -> chờ HITL.
    Quyết định tự chạy hoàn toàn do code (action_policy.can_auto), không phụ thuộc LLM."""
    base = template_advice(kq3, MucNguyHiem.KHAN_CAP)
    gui_thong_bao("bql_toan_toa_nha", noi_dung, "KHAN_CAP", kq3.can_ho)
    gui_thong_bao(
        "cu_dan_can_ho",
        f"{noi_dung}\nHướng dẫn:\n{_format_guide(base.guide)}",
        "KHAN_CAP",
        kq3.can_ho,
    )
    da_thong_bao = ["bql_toan_toa_nha", "cu_dan_can_ho"]

    incidents = incidents_of(kq3)
    if not incidents:
        log.error("KHAN_CAP căn hộ %s: không nhận ra loại sự cố -> chạy mọi hành động auto", kq3.can_ho)
    da_tu_dong: list[HanhDong] = []
    for ten in sorted(auto_actions(incidents)):
        # can_auto() kiểm tra lại LẦN NỮA ngay tại điểm thực thi (không chỉ tin vào
        # việc code đang ở nhánh KHAN_CAP) - phòng vệ 2 lớp.
        if can_auto(ten, kq3.muc_cuoi, incidents):
            da_tu_dong.append(
                HanhDong(
                    ten_hanh_dong=ten,
                    can_ho=kq3.can_ho,
                    tu_dong_thuc_thi=True,
                    ly_do=f"Mức Khẩn cấp, loại sự cố {incidents or 'chưa xác định'}"
                    " - action_policy cho phép bỏ qua HITL",
                )
            )
            log.warning(
                "[KHẨN_CẤP MÔ PHỎNG] Hành động=%s, căn hộ=%s, loại sự cố=%s",
                ten,
                kq3.can_ho,
                incidents,
            )

    # (3) LLM sau cùng - tắt/lỗi/timeout -> None, KHÔNG ảnh hưởng (1) và (2)
    adv_llm = await llm_advice(
        kq3,
        MucNguyHiem.KHAN_CAP,
        TIMEOUT_EMERGENCY,
        da_tu_dong=[h.ten_hanh_dong for h in da_tu_dong],
    )
    adv = base
    de_xuat: list[tuple[str, str]] = [
        (
            "kich_chuong_toan_khu_mo_phong",
            "Sự cố Khẩn cấp: đề xuất bật chuông toàn khu, chờ BQL phê duyệt.",
        )
    ]
    if adv_llm is not None:
        adv = adv_llm
        gui_thong_bao(
            "cu_dan_can_ho",
            f"[BỔ SUNG] Hướng dẫn chi tiết:\n{_format_guide(adv.guide)}",
            "KHAN_CAP",
            kq3.can_ho,
        )
        gui_thong_bao(
            "bql_toan_toa_nha",
            f"[BỔ SUNG] Giải thích: {adv.explanation}",
            "KHAN_CAP",
            kq3.can_ho,
        )
        da_chay = {hd.ten_hanh_dong for hd in da_tu_dong}
        de_xuat.extend(
            (ten, ly_do)
            for ten, ly_do in adv.actions
            if is_known(ten) and ten not in da_chay
        )

    yeu_cau = _tao_yeu_cau(state, kq3, MucNguyHiem.KHAN_CAP, de_xuat, adv) if de_xuat else None
    return _ket_qua(
        kq3,
        MucNguyHiem.KHAN_CAP,
        thong_bao_da_gui=da_thong_bao,
        hanh_dong_tu_dong=da_tu_dong,
        yeu_cau_hitl_moi=yeu_cau,
        giai_thich=adv.explanation,
        huong_dan_cu_dan=adv.guide,
        nguon_tu_van=adv.source,
    )


async def node_hitl_cho_duyet(state: AgentState) -> dict:
    """Node chỉ làm 1 việc: DỪNG graph chờ người duyệt (interrupt) rồi ghi nhận kết quả.
    Khi resume, node chạy lại từ đầu nhưng chỉ có vài dòng tất định.

    interrupt() trả yeu_cau.model_dump() ra cho người gọi (API/CLI) xem và CHỜ
    Command(resume=...) - xem timeout_scheduler.py để biết ai gọi resume khi hết hạn mà
    không ai duyệt thủ công."""
    ket_qua = KetQuaBuoc4(**state["ket_qua_buoc4"])
    yeu_cau = ket_qua.yeu_cau_hitl_moi
    if yeu_cau is None or yeu_cau.da_xu_ly:
        return {}

    quyet_dinh = interrupt(yeu_cau.model_dump())

    da_duyet: list[HanhDong] = []
    if quyet_dinh == "approve":
        for hd in yeu_cau.hanh_dong_de_xuat:
            if not is_known(hd.ten_hanh_dong):  # phòng vệ lớp cuối
                log.error("Bỏ qua hành động ngoài bảng chính sách: %r", hd.ten_hanh_dong)
                continue
            hd.tu_dong_thuc_thi = True  # chỉ đổi cờ ghi nhận, hành động thật nằm ngoài phạm vi mô phỏng
            da_duyet.append(hd)

    yeu_cau.da_xu_ly = True
    yeu_cau.quyet_dinh = quyet_dinh if isinstance(quyet_dinh, str) else "reject"
    ket_qua.hanh_dong_tu_dong = ket_qua.hanh_dong_tu_dong + da_duyet
    ket_qua.yeu_cau_hitl_moi = yeu_cau
    return {"ket_qua_buoc4": ket_qua.model_dump()}
