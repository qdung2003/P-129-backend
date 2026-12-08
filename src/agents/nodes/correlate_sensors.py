"""
src/agents/nodes/correlate_sensors.py
========================================
Node Bước 3 của sensor_graph: ghi số đo vào cửa sổ gần nhất (window_buffer) để làm bằng
chứng cho sự cố, rồi giữ nguyên mức của Bước 2.

Mức chỉ do bảng T1/T2/T3 ở Bước 2 (src/agents/tools/rule_threshold.py): mức vị trí là mức
cảm biến cao nhất, tốc độ tăng là đường T2 + T3. Luật "2 cảm biến Thấp trong 60 giây lên Cao"
đã bỏ ngày 04/12/2026 (docs/detection_architecture.md). Node này không đổi mức, nên đường MQTT
(chỉ chạy Bước 2) và đường HTTP (chạy cả graph) cho cùng một mức.
"""

from __future__ import annotations

import logging

from src.agents.sensor_state import SensorState
from src.agents.tools.window_buffer import lay_window_buffer
from src.models.schemas import DuLieuCamBien, KetQuaBuoc2, KetQuaBuoc3, KetQuaTuongQuan

log = logging.getLogger(__name__)


async def node_correlate_sensors(state: SensorState) -> dict:
    """Node LangGraph: đọc state['sensor_row'] + state['ket_qua_buoc2'], ghi mẫu vào
    window_buffer, trả state['ket_qua_buoc3'] với mức giữ nguyên của Bước 2."""
    row = DuLieuCamBien(**state["sensor_row"])
    ket_qua_buoc2 = KetQuaBuoc2(**state["ket_qua_buoc2"])

    # Mẫu kèm mức threshold (T1 + T3) và speed (T2 + T3) của từng cảm biến để làm nhãn bằng chứng.
    rule = ket_qua_buoc2.ket_qua_rule
    buffer = lay_window_buffer()
    buffer.them_mau(
        row.can_ho,
        {
            **row.model_dump(),
            "muc_threshold": dict(rule.muc_threshold_tung_cam_bien),
            "muc_speed": dict(rule.muc_speed_tung_cam_bien),
        },
    )

    ket_qua_buoc3 = KetQuaBuoc3(
        can_ho=row.can_ho,
        thoi_gian=row.timestamp,
        muc_cuoi=ket_qua_buoc2.muc_cuoi,
        nguon_quyet_dinh=ket_qua_buoc2.nguon_quyet_dinh,
        ket_qua_buoc2=ket_qua_buoc2,
        ket_qua_tuong_quan=KetQuaTuongQuan(du_du_lieu_de_phan_tich=True),
    )
    log.info(
        "Vị trí %s | Bước 3: mức=%s nguồn=%s", row.can_ho, ket_qua_buoc3.muc_cuoi.name, ket_qua_buoc3.nguon_quyet_dinh
    )
    return {"ket_qua_buoc3": ket_qua_buoc3.model_dump()}
