import asyncio
from datetime import datetime

from src.agents.sensor_graph import sensor_graph
from src.agents.tools.isolation_forest import mo_ta_do_la
from src.agents.tools.window_buffer import lay_window_buffer
from src.models.schemas import DuLieuCamBien, KetQuaBuoc3, MucNguyHiem

# Khóa của mẫu bằng chứng → cột DuLieuCamBien. Mỗi cảm biến có thêm 2 nhãn 0-4:
# <khóa>_threshold (T1 + T3) và <khóa>_speed (T2 + T3); None = mẫu không có nhãn.
_COT_BANG_CHUNG = {"nhiet_do": "nhiet_do_C", "khoi": "khoi_ppm", "gas": "gas_pct_lel", "nuoc": "muc_nuoc_cm"}


def _mau_bang_chung(can_ho: str, mau: dict) -> dict:
    threshold = mau.get("muc_threshold") or {}
    speed = mau.get("muc_speed") or {}
    bang_chung = {"can_ho": can_ho, "thoi_gian": mau["timestamp"]}
    for khoa, cot in _COT_BANG_CHUNG.items():
        bang_chung[khoa] = mau[cot]
    for khoa, cot in _COT_BANG_CHUNG.items():
        bang_chung[f"{khoa}_threshold"] = threshold.get(cot)
        bang_chung[f"{khoa}_speed"] = speed.get(cot)
    return bang_chung


class BoPhatHienCamBien:
    def __init__(self):
        self._moc_cuoi: dict[str, datetime] = {}

    def danh_gia(self, row: dict) -> dict:
        # Hàm này được gọi từ route đồng bộ, dưới khóa phát hiện.
        timestamp = datetime.fromisoformat(row["thoi_gian"].replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            raise ValueError("Số đo phải có múi giờ.")

        can_ho = row["can_ho"]
        moc_cuoi = self._moc_cuoi.get(can_ho)

        if moc_cuoi is not None and timestamp <= moc_cuoi:
            return {"trang_thai": ("bo_qua_cung_thoi_diem" if timestamp == moc_cuoi else "bo_qua_mau_cu")}

        sensor = DuLieuCamBien(
            timestamp=row["thoi_gian"],
            can_ho=can_ho,
            nhiet_do_C=row["nhiet_do"],
            khoi_ppm=row["khoi"],
            gas_pct_lel=row["gas"],
            muc_nuoc_cm=row["nuoc"],
        )

        result = asyncio.run(
            sensor_graph.ainvoke(
                {
                    "sensor_row": sensor.model_dump(mode="json"),
                }
            )
        )
        ket_qua = KetQuaBuoc3.model_validate(result["ket_qua_buoc3"])
        self._moc_cuoi[can_ho] = timestamp

        snapshot = lay_window_buffer().lay_snapshot(can_ho)
        bang_chung = [_mau_bang_chung(can_ho, mau) for mau in snapshot]

        muc = ket_qua.muc_cuoi
        ten_muc = {
            MucNguyHiem.AN_TOAN: "an_toan",
            MucNguyHiem.THAP: "thap",
            MucNguyHiem.TRUNG_BINH: "trung_binh",
            MucNguyHiem.CAO: "cao",
            MucNguyHiem.KHAN_CAP: "khan_cap",
        }[muc]

        ly_do = list(ket_qua.ket_qua_buoc2.ket_qua_rule.ly_do_rule)
        tuong_quan = ket_qua.ket_qua_tuong_quan
        if tuong_quan.ly_do_nang_muc:
            ly_do.append(tuong_quan.ly_do_nang_muc)

        return {
            "trang_thai": (
                "binh_thuong" if muc == MucNguyHiem.AN_TOAN else "canh_bao" if muc >= MucNguyHiem.CAO else "theo_doi"
            ),
            "muc_do": ten_muc,
            "ly_do": "; ".join(ly_do) or ket_qua.nguon_quyet_dinh,
            # Độ lạ so với chính vị trí: bằng chứng cho BQL, không ảnh hưởng mức (mục 4.4).
            "do_la": mo_ta_do_la(ket_qua.ket_qua_buoc2.ket_qua_isolation_forest),
            "bang_chung": bang_chung,
            "ket_qua_agent": ket_qua.model_dump(mode="json"),
        }
