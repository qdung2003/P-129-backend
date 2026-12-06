from typing import TypedDict


class SensorState(TypedDict, total=False):
    sensor_row: dict
    chay_hoc_may: bool  # Chỉ tính độ lạ khi yêu cầu này chủ động bật.
    ket_qua_rule: dict
    ket_qua_isolation_forest: dict
    ket_qua_buoc2: dict
    ket_qua_buoc3: dict
