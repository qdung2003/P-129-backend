"""Tóm tắt bằng chứng sự cố: bản local (luôn có) và bản LLM (tuỳ chọn, chỉ BQL thấy)."""

import json
import logging

from src.agents.prompts import load_prompt
from src.agents.tools.isolation_forest import do_la_cho_llm
from src.config import get_settings

logger = logging.getLogger(__name__)


def _lay_mau(state):
    """Số đo của các mẫu bằng chứng (mọi mẫu đều thuộc căn hộ của sự cố)."""
    return [
        {
            "thoi_gian": item.get("thoi_gian"),
            "nhiet_do": item.get("nhiet_do"),
            "khoi": item.get("khoi"),
            "gas": item.get("gas"),
            "nuoc": item.get("nuoc"),
        }
        for item in state.get("bang_chung", [])
    ]


# Câu giới hạn của mọi bản tóm tắt có số đo (bản LLM giữ câu của bản local). Không lưu DB: incident_store gán lại
# khi đọc sự cố có bằng chứng, nên đổi câu này là đổi cho cả sự cố cũ.
GIOI_HAN = "Bản tóm tắt chỉ mô tả số đo trong cửa sổ bằng chứng. Mức cảnh báo do bảng T1/T2/T3 xác định."

_CAM_BIEN = (("nhiet_do", "nhiệt", "°C"), ("khoi", "khói", "ppm"), ("gas", "gas", "%LEL"), ("nuoc", "nước", "cm"))


def _so(value: float) -> str:
    return f"{round(value, 2):g}"


def _mo_ta_cam_bien(samples: list[dict], key: str, name: str, unit: str) -> str:
    """Một cảm biến trên cả cửa sổ: "gas 1 → 8.5 %LEL (cao nhất 8.7)"; không đổi thì một giá trị."""
    values = [sample[key] for sample in samples if sample[key] is not None]
    if not values:
        return f"{name} thiếu dữ liệu"
    first, last, peak = values[0], values[-1], max(values)
    if len(values) < len(samples):
        name = f"{name} (thiếu {len(samples) - len(values)} số đo)"
    if first == last == peak:
        return f"{name} {_so(last)} {unit}"
    text = f"{name} {_so(first)} → {_so(last)} {unit}"
    return text if peak == last else f"{text} (cao nhất {_so(peak)})"


def phan_tich_bang_chung(state):
    """Tóm tắt local từ số đo, không gọi LLM: mỗi cảm biến giá trị đầu → cuối của cửa sổ bằng chứng."""
    samples = _lay_mau(state)
    result = {
        "nguon": "local",
        "so_mau": len(samples),
    }

    if not samples:
        result["nhan_dinh"] = "Sự cố chưa có số đo bằng chứng."
        return {"phan_tich": result}

    parts = [_mo_ta_cam_bien(samples, key, name, unit) for key, name, unit in _CAM_BIEN]
    so_mau = f"{len(samples)} số đo" if len(samples) > 1 else "1 số đo"
    result["nhan_dinh"] = f"{so_mau}: {', '.join(parts)}."
    result["gioi_han"] = GIOI_HAN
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
                            # Câu độ lạ so với chính vị trí (mục 4.4), đã bỏ mã vị trí và giờ;
                            # None nếu chưa có hồ sơ
                            "do_la": do_la_cho_llm(state.get("do_la")),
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
