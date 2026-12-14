"""
src/agents/nodes/detect_anomaly.py  (bản tích hợp AgentState của BTC)
======================================================================
Các node của Bước 2 (PHÁT HIỆN BẤT THƯỜNG), gồm 3 hàm node:
- node_rule_threshold         : gọi tool rule_threshold.py
- node_isolation_forest       : gọi tool isolation_forest.py
- node_fusion                 : hợp nhất kết quả 2 node trên

3 hàm này được lắp vào graph.py (xem phần build_graph(), nhánh
"entry -> sc04_rule_threshold / sc04_isolation_forest -> sc04_fusion")
và sensor_graph.py (rule -> isolation_forest -> fusion -> correlation).
Chú thích kiểu dùng SensorState: chỉ gồm các khóa node đọc/ghi, và
AgentState của graph.py cũng có đủ các khóa này.

KHÁC BIỆT so với bản độc lập (dùng TrangThaiBuoc2 riêng):
Bản này đọc/ghi theo AgentState (TypedDict CHUNG của toàn bộ agent
BTC, xem state.py), nên:
  - Đọc dữ liệu từ state["sensor_row"] (dict thô) thay vì state["row"]
    (object DuLieuCamBien) - vì AgentState khai sensor_row: dict.
  - Trả về dict thô (.model_dump()) thay vì trả thẳng object Pydantic
    - lý do: TypedDict của AgentState khai ket_qua_rule/ket_qua_buoc2
    là kiểu `dict` (không phải kiểu Pydantic model) để nhất quán với
    cách các node khác của BTC (act_node, assess_node...) đều trả
    dict thuần vào state, tránh lẫn 2 kiểu dữ liệu (object và dict)
    cùng 1 field khi debug/log state giữa các node.

NGUYÊN TẮC HỢP NHẤT (docs/detection_architecture.md mục 4.4):
- Mức cảnh báo CHỈ do rule (bảng T1/T2/T3 và ngưỡng tính mạng).
- Isolation Forest KHÔNG nâng hay hạ mức: chỉ cho biết độ lạ của số đo so với chính vị trí
  đó (bằng chứng cho BQL), kể cả khi vị trí chưa có hồ sơ.
"""

from __future__ import annotations

import asyncio
import logging

from src.agents.sensor_state import SensorState
from src.agents.tools.isolation_forest import QuanLyModel
from src.agents.tools.rule_threshold import BANG_T1, kiem_tra_rule, trung_binh_gan_nhat
from src.models.schemas import (
    DuLieuCamBien,
    KetQuaBuoc2,
    KetQuaIsolationForest,
    KetQuaRule,
    NguonQuyetDinh,
)

log = logging.getLogger(__name__)

# Singleton rỗng lúc khởi tạo; chỉ nạp model khi có yêu cầu chủ động.
_quan_ly_model: QuanLyModel | None = None


def lay_quan_ly_model() -> QuanLyModel:
    global _quan_ly_model
    if _quan_ly_model is None:
        _quan_ly_model = QuanLyModel()
    return _quan_ly_model


def tinh_do_la(row: DuLieuCamBien, *, chay_hoc_may: bool = False) -> KetQuaIsolationForest:
    """Mặc định không nạp/chạy model, kể cả khi model đã nằm trong RAM."""
    if not chay_hoc_may:
        return KetQuaIsolationForest(
            co_baseline=False,
            can_ho=row.can_ho,
            ghi_chu="Học máy đang tắt; chỉ chạy khi chủ động yêu cầu chay_hoc_may=true.",
        )
    if any(getattr(row, cot) is None for cot in BANG_T1):
        return KetQuaIsolationForest(
            co_baseline=False,
            can_ho=row.can_ho,
            ghi_chu="Bỏ qua học máy vì thiếu dữ liệu đầu dò; mức nguy hiểm vẫn do rule T1/T2/T3 quyết định.",
        )
    quan_ly = lay_quan_ly_model()
    if not quan_ly._models:
        quan_ly.nap_lai_tat_ca()
    return quan_ly.du_doan(row, trung_binh_gan_nhat(row.can_ho))


async def node_rule_threshold(state: SensorState) -> dict:
    """Node nhánh A. Tính toán O(1) thuần CPU, không I/O -> chạy đồng
    bộ trực tiếp, KHÔNG cần đẩy sang thread pool.

    state["sensor_row"] là dict thô (do entry_node hoặc nơi gọi graph
    ghi vào, dạng DuLieuCamBien.model_dump()) -> parse lại thành
    DuLieuCamBien để kiem_tra_rule() dùng đúng kiểu dữ liệu đã validate."""
    row = DuLieuCamBien(**state["sensor_row"])
    ket_qua = kiem_tra_rule(row)
    return {"ket_qua_rule": ket_qua.model_dump()}


async def node_isolation_forest(state: SensorState) -> dict:
    """Bỏ qua mặc định; chỉ đẩy tác vụ học máy chủ động sang thread pool."""
    row = DuLieuCamBien(**state["sensor_row"])
    if not state.get("chay_hoc_may", False):
        return {"ket_qua_isolation_forest": tinh_do_la(row).model_dump()}
    try:
        ket_qua = await asyncio.to_thread(tinh_do_la, row, chay_hoc_may=True)
        return {"ket_qua_isolation_forest": ket_qua.model_dump()}
    except Exception as loi:
        # Độ lạ lỗi KHÔNG được làm sập Bước 2: ghi nhận "chưa có hồ sơ", mức vẫn theo rule.
        log.error("Lỗi tính độ lạ cho số đo %s: %s", state.get("sensor_row"), loi)
        ket_qua_loi = KetQuaIsolationForest(
            co_baseline=False,
            can_ho=row.can_ho,
            ghi_chu=f"Lỗi khi tính độ lạ: {loi}",
        )
        return {"ket_qua_isolation_forest": ket_qua_loi.model_dump()}


def ket_qua_rule_tu_dict(d: dict):
    """Helper nhỏ: parse lại dict (do node_rule_threshold ghi vào
    state) thành object KetQuaRule để node_fusion dùng thuộc tính
    (.muc_rule) thay vì key dict, giữ code dễ đọc như bản gốc."""
    return KetQuaRule(**d)


def hop_nhat_buoc2(
    row: DuLieuCamBien,
    ket_qua_rule: KetQuaRule,
    ket_qua_if: KetQuaIsolationForest,
) -> KetQuaBuoc2:
    """Mức = mức rule; độ lạ đi kèm làm bằng chứng. Dùng chung cho graph và đường MQTT."""
    return KetQuaBuoc2(
        can_ho=row.can_ho,
        thoi_gian=row.timestamp,
        muc_cuoi=ket_qua_rule.muc_rule,
        nguon_quyet_dinh=NguonQuyetDinh.RULE,
        ket_qua_rule=ket_qua_rule,
        ket_qua_isolation_forest=ket_qua_if,
        du_lieu_goc=row.model_dump(),
    )


async def node_fusion(state: SensorState) -> dict:
    """Ghép kết quả rule và độ lạ (xem hop_nhat_buoc2)."""
    row = DuLieuCamBien(**state["sensor_row"])
    ket_qua_buoc2 = hop_nhat_buoc2(
        row,
        ket_qua_rule_tu_dict(state["ket_qua_rule"]),
        KetQuaIsolationForest(**state["ket_qua_isolation_forest"]),
    )
    log.info(
        "Vị trí %s | Mức: %s | Điểm độ lạ: %s (%s)",
        ket_qua_buoc2.can_ho,
        ket_qua_buoc2.muc_cuoi.name,
        ket_qua_buoc2.ket_qua_isolation_forest.diem_do_la,
        ket_qua_buoc2.ket_qua_isolation_forest.nhan_do_la,
    )
    return {"ket_qua_buoc2": ket_qua_buoc2.model_dump()}
