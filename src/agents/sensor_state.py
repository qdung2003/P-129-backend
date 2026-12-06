from typing import TypedDict


class SensorState(TypedDict, total=False):
    sensor_row: dict
    ket_qua_rule: dict
    ket_qua_isolation_forest: dict
    ket_qua_buoc2: dict
    ket_qua_buoc3: dict
