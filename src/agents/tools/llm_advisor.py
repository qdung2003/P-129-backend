"""
src/agents/tools/llm_advisor.py
================================
Tư vấn cho Bước 4 ở mức CAO và KHAN_CAP. LLM chỉ làm 3 việc:
  1. Giải thích vì sao nguy hiểm (cho Kỹ thuật BQL / người duyệt HITL).
  2. Đề xuất hành động từ bảng action_policy.ACTIONS, đã lọc theo loại sự cố
     (chỉ là đề xuất, luôn chờ HITL).
  3. Hướng dẫn cư dân.

LLM KHÔNG ĐƯỢC:
  - Quyết định hành động tự động (việc này do alert_hitl + action_policy quyết).
  - Đặt tu_dong_thuc_thi=True.
  - Thấy mã căn hộ hay thời điểm (bảo mật vị trí): prompt dùng ký hiệu {CAN_HO}, code
    thay lại bằng mã thật SAU KHI đã kiểm tra đầu ra.

Bật khi có OPENAI_API_KEY, không phụ thuộc cờ INCIDENT_ANALYSIS_LLM dành cho phân tích
bằng chứng. Model là MODEL_CLASSIFY (mặc định gpt-6-luna) qua src/services/llm.py;
prompt ở prompts/llm_advisor.md. Thiếu key, timeout, API lỗi, JSON sai schema hoặc vi phạm
guardrail -> trả None / dùng template. Module này KHÔNG ném exception ra ngoài, để không
làm sập node cảnh báo.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from src.agents.prompts import load_prompt
from src.agents.tools.action_policy import (
    ACTIONS,
    FIRE,
    FLOOD,
    GAS,
    auto_actions,
    detect_incidents,
    proposable_actions,
)
from src.config import get_settings
from src.models.schemas import KetQuaBuoc3, KetQuaRule, MucNguyHiem

log = logging.getLogger(__name__)

# ----------------------------------------------------------------------
# Cấu hình
# ----------------------------------------------------------------------
PROMPT_FILE = "llm_advisor.md"
TIMEOUT_HIGH = 8.0  # mức CAO (giây)
TIMEOUT_EMERGENCY = 5.0  # mức KHAN_CAP (giây)

# Số khẩn cấp. Tính đến 03/12/2026: 113, 114, 115 vẫn hoạt động song song trong
# giai đoạn chuyển tiếp sang đầu số chung 113 (Quyết định 1166/QĐ-TTg ngày
# 29/6/2026); 112 là số tìm kiếm cứu nạn. Đổi tại đây nếu quy định thay đổi.
PHONES_ALLOWED = {"112", "113", "114", "115"}
PHONE_TEXT = "113 (hoặc 114 khi cháy)"


# ----------------------------------------------------------------------
# Kiểu dữ liệu
# ----------------------------------------------------------------------
@dataclass
class Advice:
    explanation: str
    guide: list[str]
    actions: list[tuple[str, str]] = field(default_factory=list)  # (tên hành động, lý do)
    source: Literal["llm", "template"] = "template"
    note: str = ""


class _LLMAction(BaseModel):
    ten_hanh_dong: str
    ly_do: str = Field(min_length=1, max_length=300)


class _LLMOut(BaseModel):
    """Schema BẮT BUỘC của đầu ra LLM; sai schema -> ValidationError -> template."""

    giai_thich: str = Field(min_length=1, max_length=1000)
    huong_dan_cu_dan: list[str] = Field(min_length=1)
    hanh_dong_de_xuat: list[_LLMAction] = Field(default_factory=list)


# ----------------------------------------------------------------------
# Loại sự cố của 1 kết quả Bước 3
# ----------------------------------------------------------------------
def incidents_of(kq3: KetQuaBuoc3) -> list[str]:
    """Loại sự cố suy từ các cảm biến đạt mức cao nhất của vị trí. Cảm biến ở mức thấp hơn không
    quyết định loại sự cố: gas Khẩn cấp kèm nước Thấp chỉ là sự cố gas, không tự đóng van nước.
    [] nếu không cảm biến nào từ mức Thấp trở lên."""
    muc_tung_cam_bien = kq3.ket_qua_buoc2.ket_qua_rule.muc_tung_cam_bien
    cao_nhat = max(muc_tung_cam_bien.values(), default=int(MucNguyHiem.AN_TOAN))
    if cao_nhat < MucNguyHiem.THAP:
        return []
    return detect_incidents([cot for cot, muc in muc_tung_cam_bien.items() if muc == cao_nhat])


# ----------------------------------------------------------------------
# Lý do theo bảng T1/T2/T3, viết cho người đọc (BQL, LLM)
# ----------------------------------------------------------------------
TEN_MUC: dict[int, str] = {0: "An toàn", 1: "Thấp", 2: "Trung bình", 3: "Cao", 4: "Khẩn cấp"}
_TEN_CAM_BIEN: dict[str, tuple[str, str]] = {
    "nhiet_do_C": ("nhiệt độ", "°C"),
    "khoi_ppm": ("khói", "ppm"),
    "gas_pct_lel": ("khí gas", "%LEL"),
    "muc_nuoc_cm": ("mực nước", "cm"),
}


def _so(gia_tri: float) -> str:
    return f"{round(gia_tri, 2):g}"


def mo_ta_ly_do(rule: KetQuaRule) -> list[str]:
    """Mỗi cảm biến từ mức Thấp trở lên một câu, mức cao trước, vd "khói 350 ppm (giá trị: Cao; tốc độ
    tăng: Khẩn cấp)". Giá trị là đường T1 + T3, tốc độ tăng là đường T2 + T3 (rule_threshold.py); cảm biến
    mất đầu dò ghi thêm "giữ mức cuối vì mất đầu dò"."""
    thu_tu = list(_TEN_CAM_BIEN)
    cac_cot = sorted(
        (cot for cot, muc in rule.muc_tung_cam_bien.items() if muc >= MucNguyHiem.THAP),
        key=lambda cot: (-rule.muc_tung_cam_bien[cot], thu_tu.index(cot) if cot in thu_tu else len(thu_tu)),
    )
    cau: list[str] = []
    for cot in cac_cot:
        ten, don_vi = _TEN_CAM_BIEN.get(cot, (cot, ""))
        gia_tri = rule.chi_tiet_vuot_nguong.get(cot)
        dau = f"{ten} {_so(gia_tri)} {don_vi}".rstrip() if gia_tri is not None else ten
        phan = [
            f"{duong}: {TEN_MUC[muc]}"
            for duong, muc in (
                ("giá trị", rule.muc_threshold_tung_cam_bien.get(cot, 0)),
                ("tốc độ tăng", rule.muc_speed_tung_cam_bien.get(cot, 0)),
            )
            if muc >= MucNguyHiem.THAP
        ] or [f"mức {TEN_MUC[rule.muc_tung_cam_bien[cot]]}"]
        if cot in rule.cam_bien_giu_muc:
            phan.append("giữ mức cuối vì mất đầu dò")
        cau.append(f"{dau} ({'; '.join(phan)})")
    return cau


def _catalog(level: MucNguyHiem, incidents: list[str]) -> frozenset[str]:
    """Hành động LLM được đề xuất. CAO: mọi hành động liên quan. KHAN_CAP: bỏ phần code
    đã tự chạy (phần còn lại vẫn chờ HITL). Mức khác: rỗng."""
    if level == MucNguyHiem.CAO:
        return proposable_actions(incidents)
    if level == MucNguyHiem.KHAN_CAP:
        return proposable_actions(incidents) - auto_actions(incidents)
    return frozenset()


# ----------------------------------------------------------------------
# TEMPLATE (fallback, không cần mạng, không cần LLM)
# ----------------------------------------------------------------------
_GUIDE = {
    FIRE: [
        "Rời khỏi căn hộ ngay bằng cầu thang bộ, KHÔNG dùng thang máy.",
        "Nếu có khói, cúi thấp và che mũi miệng bằng khăn ẩm.",
        f"Đóng cửa căn hộ sau khi ra ngoài, gọi {PHONE_TEXT} khi đã ở nơi an toàn.",
    ],
    GAS: [
        "KHÔNG bật/tắt công tắc điện, KHÔNG dùng lửa hoặc bật lửa.",
        "Nếu làm được ngay, mở cửa ra vào và cửa sổ để thông thoáng.",
        f"Rời khỏi căn hộ, gọi BQL hoặc {PHONE_TEXT} từ nơi an toàn bên ngoài.",
    ],
    FLOOD: [
        "Tránh xa ổ cắm và thiết bị điện đang cắm khi sàn ướt.",
        "Nâng đồ đạc, giấy tờ quan trọng lên cao nếu an toàn.",
        "Báo Kỹ thuật BQL, không tự ý đi vào khu vực ngập khi chưa ngắt điện.",
    ],
}
_GUIDE_GENERIC = [
    "Rời khỏi căn hộ theo lối thoát hiểm gần nhất, KHÔNG dùng thang máy.",
    "KHÔNG bật/tắt công tắc điện, KHÔNG dùng lửa.",
    f"Làm theo thông báo của BQL; gọi {PHONE_TEXT} nếu thấy khói, lửa hoặc ngửi thấy gas.",
]

# Hành động đề xuất mặc định khi LLM không dùng được: 1 hành động đặc trưng cho từng
# loại sự cố, đều nằm trong relevant của loại đó.
_DEFAULT_ACTION = {FIRE: "kich_chuong_khu", GAS: "dong_van_gas_khu", FLOOD: "dong_van_nuoc_khu"}
_DEFAULT_HIGH_REASON = "Mức Cao theo bảng T1/T2/T3 (ít nhất một cảm biến đạt dòng Cao theo giá trị hoặc tốc độ tăng)"


def default_actions(incidents: Iterable[str]) -> list[str]:
    """Hành động đặc trưng của từng loại sự cố; không nhận ra loại nào -> kích chuông khu."""
    return list(dict.fromkeys(_DEFAULT_ACTION[i] for i in incidents)) or ["kich_chuong_khu"]


def template_advice(kq3: KetQuaBuoc3, level: MucNguyHiem) -> Advice:
    """Tư vấn cố định, đồng bộ, KHÔNG BAO GIỜ lỗi."""
    return template_for(incidents_of(kq3), mo_ta_ly_do(kq3.ket_qua_buoc2.ket_qua_rule), level)


def template_for(incidents: Iterable[str], reasons: Iterable[str], level: MucNguyHiem) -> Advice:
    """Như template_advice nhưng nhận sẵn loại sự cố và lý do đã viết cho người đọc (mo_ta_ly_do)."""
    incidents = list(incidents)
    reasons = [r for r in reasons if r]
    explanation = f"Mức {TEN_MUC[level]}: {'; '.join(reasons)}." if reasons else f"Mức {TEN_MUC[level]}."

    guide: list[str] = []
    for inc in incidents:
        guide.extend(_GUIDE[inc])
    guide = guide or list(_GUIDE_GENERIC)

    actions: list[tuple[str, str]] = []
    if level == MucNguyHiem.CAO:
        actions = [(n, _DEFAULT_HIGH_REASON) for n in default_actions(incidents)]
    return Advice(explanation, guide, actions, source="template")


# ----------------------------------------------------------------------
# PROMPT
# ----------------------------------------------------------------------
def _prompt(
    kq3: KetQuaBuoc3, level: MucNguyHiem, da_tu_dong: Iterable[str], incidents: Iterable[str] | None = None
) -> tuple[str, str]:
    """incidents: loại sự cố gửi LLM; None = suy từ kq3 (incidents_of)."""
    rule = kq3.ket_qua_buoc2.ket_qua_rule
    incidents = incidents_of(kq3) if incidents is None else list(incidents)
    ctx = {
        "muc_nguy_hiem": level.name,
        # BẢO MẬT: không gửi mã căn hộ và thời điểm cho LLM bên ngoài
        "du_lieu_cam_bien": {
            k: v for k, v in kq3.ket_qua_buoc2.du_lieu_goc.items() if k not in ("can_ho", "timestamp")
        },
        "loai_su_co": incidents or ["chua_xac_dinh"],
        "ly_do": mo_ta_ly_do(rule),
        "vuot_nguong": rule.chi_tiet_vuot_nguong,
        "muc_tung_cam_bien": {cot: MucNguyHiem(m).name for cot, m in rule.muc_tung_cam_bien.items()},
        # Hai đường của bảng T1/T2/T3; muc_tung_cam_bien là mức cao hơn của hai đường.
        "muc_theo_gia_tri": {cot: MucNguyHiem(m).name for cot, m in rule.muc_threshold_tung_cam_bien.items()},
        "muc_theo_toc_do": {cot: MucNguyHiem(m).name for cot, m in rule.muc_speed_tung_cam_bien.items()},
        "cam_bien_giu_muc": rule.cam_bien_giu_muc,
        "toc_do_tang_moi_giay": rule.t2_tung_cam_bien,
        "da_tu_dong_thuc_thi": sorted(da_tu_dong),
        "danh_muc_hanh_dong": {n: ACTIONS[n].desc for n in sorted(_catalog(level, incidents))},
    }
    return load_prompt(PROMPT_FILE), json.dumps(ctx, ensure_ascii=False)


# ----------------------------------------------------------------------
# KIỂM TRA ĐẦU RA (guardrail bằng code, không tin LLM)
# ----------------------------------------------------------------------
_DANGEROUS_PHRASES = re.compile(
    r"thang máy|(?:bật|tắt|bật/tắt|bấm)\s+(?:công tắc(?: điện)?|điện|thiết bị điện)|"
    r"(?:bật|châm|đánh|dùng)\s+lửa"
)
# Chỉ chấp nhận phủ định gắn trực tiếp với hành động, không phải ở chỗ khác trong dòng.
_SAFE_PREFIX = re.compile(
    r"(?:^|[\s,;.!?:])(?:không|đừng|cấm|tránh)(?:\s+(?:được|nên))?"
    r"(?:\s+(?:sử dụng|dùng|đi|vào))?\s+$"
)
_MAX_LINE = 250


def _violations(out: _LLMOut) -> list[str]:
    """Danh sách vi phạm; rỗng = hợp lệ."""
    bad: list[str] = []
    texts = [out.giai_thich, *out.huong_dan_cu_dan, *(a.ly_do for a in out.hanh_dong_de_xuat)]
    for t in texts:
        low = t.lower()
        if not t.strip():
            bad.append("nội dung rỗng")
        if "http" in low or "www." in low or "@" in low:
            bad.append("chứa URL/email")
    for line in out.huong_dan_cu_dan:
        low = line.lower()
        if len(line) > _MAX_LINE:
            bad.append("dòng hướng dẫn quá dài")
        for num in re.findall(r"\d{3,}", line):
            if num not in PHONES_ALLOWED:
                bad.append(f"số lạ '{num}' trong hướng dẫn")
        for match in _DANGEROUS_PHRASES.finditer(low):
            if not _SAFE_PREFIX.search(low[: match.start()]):
                bad.append(f"cụm '{match.group()}' không có phủ định trực tiếp")
    return bad


# ----------------------------------------------------------------------
# GỌI LLM
# ----------------------------------------------------------------------
def _llm_dang_bat() -> bool:
    return bool(get_settings().openai_api_key)


async def _call_llm(system: str, user: str) -> str:
    """Gọi model classify ở chế độ JSON, trả chuỗi JSON. Tách riêng để test thay được."""
    from src.services.llm import get_llm

    llm = get_llm("classify").bind(response_format={"type": "json_object"})
    resp = await llm.ainvoke([("system", system), ("human", user)])
    return resp.content if isinstance(resp.content, str) else ""


def _fill_zone(adv: Advice, zone: str) -> Advice:
    def f(s: str) -> str:
        return s.replace("{CAN_HO}", zone)

    adv.explanation = f(adv.explanation)
    adv.guide = [f(g) for g in adv.guide]
    adv.actions = [(n, f(r)) for n, r in adv.actions]
    return adv


async def llm_advice(
    kq3: KetQuaBuoc3,
    level: MucNguyHiem,
    timeout_s: float,
    da_tu_dong: Iterable[str] = (),
    loai_su_co: Iterable[str] | None = None,
) -> Advice | None:
    """Gọi LLM. Trả Advice(source="llm") nếu mọi bước hợp lệ, ngược lại None.
    `da_tu_dong`: hành động code ĐÃ tự chạy (LLM chỉ được nói đã thực thi những hành
    động này). `loai_su_co`: mọi loại đã ghi của sự cố (incident_pipeline) — quyết định
    danh mục hành động LLM được đề xuất; None = suy từ kq3. Không ném exception (trừ
    CancelledError của asyncio)."""
    if not _llm_dang_bat():
        log.info("Thiếu OPENAI_API_KEY -> dùng template tư vấn")
        return None

    incidents = incidents_of(kq3) if loai_su_co is None else list(loai_su_co)
    try:
        system, user = _prompt(kq3, level, da_tu_dong, incidents)
        # wait_for = giới hạn TỔNG thời gian, gồm cả các lần thử lại của client
        raw = await asyncio.wait_for(_call_llm(system, user), timeout=timeout_s)
    except TimeoutError:
        log.warning("LLM quá %.1fs -> dùng template", timeout_s)
        return None
    except Exception as err:  # noqa: BLE001 - mọi lỗi API/prompt đều phải fallback
        log.error("LLM lỗi (%s) -> dùng template", type(err).__name__)
        return None

    try:
        out = _LLMOut.model_validate_json(raw)
    except ValidationError as err:
        log.warning("Đầu ra LLM sai schema -> dùng template: %s", err.errors()[:2])
        return None

    bad = _violations(out)
    if bad:
        log.warning("Đầu ra LLM vi phạm guardrail -> dùng template: %s", bad)
        return None

    allowed = _catalog(level, incidents)
    actions: list[tuple[str, str]] = []
    seen: set[str] = set()
    for act in out.hanh_dong_de_xuat:
        name = act.ten_hanh_dong.strip()
        if name not in allowed:
            log.warning("Loại hành động ngoài danh mục/không liên quan loại sự cố: %r", name)
            continue
        if name not in seen:  # không giới hạn số lượng, chỉ loại trùng
            seen.add(name)
            actions.append((name, act.ly_do.strip()))

    adv = Advice(
        explanation=out.giai_thich.strip(),
        guide=[g.strip() for g in out.huong_dan_cu_dan if g.strip()][:5],
        actions=actions,
        source="llm",
    )
    return _fill_zone(adv, kq3.can_ho)


async def advise(kq3: KetQuaBuoc3, level: MucNguyHiem, timeout_s: float) -> Advice:
    """LLM hoặc template; luôn trả Advice hợp lệ. Dùng cho mức CAO: nếu LLM
    không có hành động hợp lệ nào thì dùng hành động mặc định của template
    (yêu cầu HITL không được rỗng)."""
    base = template_advice(kq3, level)
    adv = await llm_advice(kq3, level, timeout_s)
    if adv is None:
        return base
    if level == MucNguyHiem.CAO and not adv.actions:
        adv.actions = base.actions
        adv.note = "LLM không có hành động hợp lệ -> dùng hành động mặc định"
    return adv
