"""Tóm tắt bằng chứng sự cố: bản local (luôn có) và bản LLM (tuỳ chọn, chỉ BQL thấy)."""

import json
import logging

from src.agents.prompts import load_prompt
from src.config import get_settings

logger = logging.getLogger(__name__)


def _lay_mau(state):
    """Chỉ lấy bằng chứng thuộc căn hộ của sự cố."""
    return [
        {
            "thoi_gian": item.get("thoi_gian"),
            "nhiet_do": item.get("nhiet_do"),
            "khoi": item.get("khoi"),
            "gas": item.get("gas"),
            "nuoc": item.get("nuoc"),
        }
        for item in state.get("bang_chung", [])
        if item.get("can_ho") == state["can_ho"]
    ]


def phan_tich_bang_chung(state):
    """Tóm tắt local từ số đo, không gọi LLM."""
    samples = _lay_mau(state)
    result = {
        "nguon": "local",
        "so_mau": len(samples),
    }

    if not samples:
        result["nhan_dinh"] = "Chưa có số đo khớp căn hộ của sự cố."
        return {"phan_tich": result}

    descriptions = []
    for sample in samples:
        timestamp = sample["thoi_gian"] or "chưa có thời điểm"
        heat = sample["nhiet_do"]
        smoke = sample["khoi"]
        heat_text = "thiếu dữ liệu" if heat is None else f"{heat:g} °C"
        smoke_text = "thiếu dữ liệu" if smoke is None else f"{smoke:g} ppm"
        gas = sample["gas"]
        water = sample["nuoc"]
        gas_text = "thiếu dữ liệu" if gas is None else f"{gas:g} %LEL"
        water_text = "thiếu dữ liệu" if water is None else f"{water:g} cm"

        descriptions.append(
            f"Tại {timestamp}: nhiệt {heat_text}, khói {smoke_text}, gas {gas_text}, nước {water_text}."
        )

    result["nhan_dinh"] = " ".join(descriptions)
    result["gioi_han"] = (
        "Các mẫu bằng chứng chưa đủ để kết luận xu hướng tăng liên tục. Mức cảnh báo do bộ phát hiện xác định."
    )
    return {"phan_tich": result}


def phan_tich_bang_chung_llm(state):
    """Bản LLM khi bật INCIDENT_ANALYSIS_LLM; lỗi hoặc tắt thì trả bản local.

    Đồng bộ (gọi LLM chặn) — người gọi chạy trong thread, không trong event loop.
    """
    result = phan_tich_bang_chung(state)["phan_tich"]
    samples = _lay_mau(state)

    if not get_settings().incident_analysis_llm or not samples:
        return {"phan_tich": result}

    try:
        from src.services.llm import get_llm

        # Giới hạn đầu vào; không gửi mã căn hộ hoặc thời điểm.
        readings = [
            {
                "nhiet_do_C": sample["nhiet_do"],
                "khoi_ppm": sample["khoi"],
                "gas_pct_lel": sample["gas"],
                "muc_nuoc_cm": sample["nuoc"],
            }
            for sample in samples[-15:]
        ]

        response = get_llm("classify").invoke(
            [
                ("system", load_prompt("incident_evidence.md")),
                (
                    "human",
                    json.dumps(
                        {
                            "muc_do_phat_hien": state.get("muc_do"),
                            "so_do": readings,
                            # Câu độ lạ so với chính vị trí (mục 4.4), None nếu chưa có hồ sơ
                            "do_la": state.get("do_la"),
                        },
                        ensure_ascii=False,
                        allow_nan=False,
                    ),
                ),
            ]
        )

        content = response.content
        if not isinstance(content, str) or not content.strip():
            raise ValueError("LLM không trả về văn bản.")

        result.update(
            nguon="llm",
            nhan_dinh=content.strip(),
        )

    except Exception as exc:
        logger.warning(
            "Phân tích LLM dùng dự phòng: %s",
            type(exc).__name__,
        )
        result["nguon"] = "local_du_phong"

    return {"phan_tich": result}
