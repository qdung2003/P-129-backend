"""Pydantic schemas — schema-first anti-hallucination (good practice #4, team 012).

Vì sao tồn tại: output LLM không validate = không biết lúc nào agent bịa.
Mọi output quan trọng (quyết định reasoning, câu trả lời cuối) PHẢI đi qua
một Pydantic schema ở đây; sai schema → exception tường minh, không có
silent fallback.
"""

from enum import IntEnum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator, model_validator

# Vị trí cảm biến (topic building/<vị trí>/sensors): "0" là hành lang chung, "1"-"4" là căn hộ.
VI_TRI_HANH_LANG = "0"


def ten_vi_tri(can_ho: str) -> str:
    """Tên vị trí để đặt giữa câu: "hành lang chung" hoặc "căn hộ 2" (khớp positionName ở frontend)."""
    return "hành lang chung" if can_ho == VI_TRI_HANH_LANG else f"căn hộ {can_ho}"


# ================================================================
# [SC-04] AI Agent Phát Hiện Bất Thường Cảm Biến IoT — Bước 2
# ================================================================


class MucNguyHiem(IntEnum):
    """4 mức nguy hiểm (thay cho 3 mức AN_TOAN/CANH_BAO/NGUY_HIEM cũ).

    Theo bảng T1/T2/T3 (rule_threshold.py, docs/detection_architecture.md mục 3-4):
    - AN_TOAN: không cảm biến nào bất thường.
    - THAP: một cảm biến ở dòng Thấp, hoặc Isolation Forest thấy lệch baseline.
      Chỉ ghi log, theo dõi.
    - TRUNG_BINH: một cảm biến ở dòng Trung bình. Thông báo cư dân và BQL.
    - CAO: một cảm biến ở dòng Cao. Đề xuất lệnh, PHẢI chờ BQL duyệt (HITL).
    - KHAN_CAP: một cảm biến ở dòng Khẩn cấp (T3 ít nhất 5 số đo). Thông báo khẩn.
      Graph SC-04 (alert_hitl.py) tự chạy ngay các hành động `auto` của
      loại sự cố (action_policy.py: van gas, chuông, van nước của khu); mọi lệnh khác
      (ngắt điện, chuông toàn tòa) vẫn chờ HITL.
    """

    AN_TOAN = 0
    THAP = 1
    TRUNG_BINH = 2
    CAO = 3
    KHAN_CAP = 4


class DuLieuCamBien(BaseModel):
    """1 bản tin cảm biến của một vị trí (4 cảm biến). Lưu xuống sensor_data_second thành 1 dòng
    (temp_c, smoke_ppm, gas_lel, water_cm — src/services/sensor_data_second.py)."""

    timestamp: str
    can_ho: str
    nhiet_do_C: float | None = None
    khoi_ppm: float | None = None
    gas_pct_lel: float | None = None
    muc_nuoc_cm: float | None = None


class KetQuaRule(BaseModel):
    """Kết quả nhánh A: bảng ngưỡng cố định T1/T2/T3 (rule_threshold.py)."""

    muc_rule: MucNguyHiem
    ly_do_rule: list[str] = Field(default_factory=list)
    chi_tiet_vuot_nguong: dict[str, float] = Field(default_factory=dict)  # giá trị cảm biến >= Thấp
    muc_tung_cam_bien: dict[str, int] = Field(default_factory=dict)  # cột -> map(T1 + T2/2)
    t2_tung_cam_bien: dict[str, float] = Field(default_factory=dict)  # cột -> tốc độ tăng /giây
    # Mức riêng từng đường, 0-4: threshold = T1 + T3 (giá trị), speed = T2 + T3 (tốc độ tăng).
    # muc_tung_cam_bien = map(T1 + T2/2); muc_rule = max mức rò nước, rò gas, cháy.
    muc_threshold_tung_cam_bien: dict[str, int] = Field(default_factory=dict)  # cột -> 0-4
    muc_speed_tung_cam_bien: dict[str, int] = Field(default_factory=dict)  # cột -> 0-4
    du_du_lieu_tung_cam_bien: dict[str, bool] = Field(default_factory=dict)
    # Cảm biến mất đầu dò (hoặc vừa có lại, chưa đủ T3 + 4 số đo): mức giữ theo số đo cuối đã biết,
    # tối đa noi_tiep_dot_canh_bao_toi_da_giay (rule_threshold.py).
    cam_bien_giu_muc: list[str] = Field(default_factory=list)


class KetQuaIsolationForest(BaseModel):
    """Độ lạ của số đo so với chính vị trí đó (docs/detection_architecture.md mục 4.4).

    Chỉ là bằng chứng cho BQL, KHÔNG ảnh hưởng mức cảnh báo.
    - phan_tram_la: số đo (trung bình 60 giây) lạ hơn bao nhiêu % các phút đã học, xét cả
      4 cảm biến và giờ trong ngày (Isolation Forest).
    - phan_vi_cam_bien: cột -> giá trị hiện tại cao hơn bao nhiêu % số đo cùng giờ trong
      các ngày đã học (0 = thấp hơn mọi số đo, 100 = cao hơn mọi số đo).
    - diem_do_la: 0–100, max(phan_tram_la, lệch percentile từng kênh). None nếu chưa có hồ sơ.
    - nhan_do_la: binh_thuong | hoi_la | la | rat_la theo diem; không map sang muc_rule.
    """

    co_baseline: bool
    la_bat_thuong: bool | None = None  # phan_tram_la >= 99 (tổ hợp IF, không phải diem_do_la)
    anomaly_score: float | None = None
    phan_tram_la: float | None = None
    phan_vi_cam_bien: dict[str, float] = Field(default_factory=dict)
    diem_do_la: float | None = None
    nhan_do_la: str | None = None
    gio: int | None = None  # giờ Việt Nam của số đo
    so_ngay_ho_so: float | None = None
    can_ho: str = ""
    ghi_chu: str = ""


class NguonQuyetDinh(str):
    """Không dùng Enum để tránh lỗi serialize str-Enum lồng nhau trong
    LangGraph state; dùng hằng số chuỗi đơn giản."""

    RULE = "rule"  # mức chỉ do bảng T1/T2/T3 và ngưỡng tính mạng
    # [SC-04] Bước 3 - tương quan đa cảm biến theo xu hướng
    TUONG_QUAN_NANG_MUC = "tuong_quan_nang_muc"
    BUOC2_CHUA_DU_DU_LIEU_TUONG_QUAN = "buoc2_chua_du_du_lieu_tuong_quan"


class KetQuaBuoc2(BaseModel):
    """Kết quả cuối cùng của Bước 2: mức theo rule, kèm độ lạ (Isolation Forest),
    là đầu vào cho Bước 3."""

    can_ho: str
    thoi_gian: str
    muc_cuoi: MucNguyHiem
    nguon_quyet_dinh: str
    ket_qua_rule: KetQuaRule
    ket_qua_isolation_forest: KetQuaIsolationForest
    du_lieu_goc: dict[str, Any] = Field(default_factory=dict)


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=5000, description="Tin nhắn từ user")
    session_id: str = Field(
        default_factory=lambda: uuid4().hex,
        description="Thread ID cho checkpointer (HITL multi-turn). Bỏ trống → mỗi request một thread mới",
    )

    @field_validator("message")
    @classmethod
    def _message_not_blank(cls, value: str) -> str:
        # Chỉ có khoảng trắng → 422 ở tầng API, không tốn một lượt gọi LLM.
        if not value.strip():
            raise ValueError("message không được chỉ có khoảng trắng")
        return value


class ChatResponse(BaseModel):
    response: str = Field(..., description="Phản hồi từ agent")
    analysis: str = Field(default="", description="Phân tích nội bộ (tool trace tóm tắt)")
    session_id: str = Field(default="", description="Thread ID để gửi lại khi resume / chat tiếp")


class AgentDecision(BaseModel):
    """Output của node `reason` — LLM PHẢI trả đúng schema này.

    model_validator enforce nhất quán nội tại (action=tool thì phải có
    tool_name) — bắt lỗi schema ở chỗ sinh ra, không đợi chạy sai ở runtime.
    """

    thought: str = Field(..., min_length=1, description="Suy luận ngắn của agent ở vòng này")
    action: Literal["tool", "final"]
    tool_name: str | None = Field(default=None, description="Bắt buộc nếu action='tool'")
    tool_args: dict = Field(default_factory=dict, description="Tham số cho tool")
    enough_data: bool = Field(default=False, description="Self-assessment: đã đủ dữ kiện để trả lời chưa?")
    final_answer: str | None = Field(default=None, description="Bắt buộc nếu action='final'")

    @model_validator(mode="after")
    def _check_consistency(self) -> "AgentDecision":
        if self.action == "tool" and not self.tool_name:
            raise ValueError("action='tool' đòi hỏi tool_name không rỗng")
        if self.action == "final":
            if self.tool_name:
                raise ValueError("action='final' không được kèm tool_name")
            if not self.final_answer or not self.final_answer.strip():
                raise ValueError("action='final' đòi hỏi final_answer không rỗng")
        return self


class FinalAnswer(BaseModel):
    """Output của node `finalize` / `finalize_with_partial`."""

    answer: str = Field(..., min_length=1)
    confidence: float = Field(..., ge=0.0, le=1.0)
    used_tools: list[str] = Field(default_factory=list)


# ================================================================
# [SC-04] Bước 3 — Tương quan đa cảm biến theo cửa sổ thời gian
# ================================================================


class XuHuong(BaseModel):
    """Kết quả phân tích xu hướng 1 cảm biến trên cửa sổ 15 mẫu gần nhất.
    'dang_tang' dùng ngưỡng độ dốc riêng từng cảm biến (xem
    trend_analysis.py cũ, đã thay bằng T2), không phải chỉ > 0, để tránh
    nhiễu đo nhỏ bị coi là "xu hướng tăng"."""

    ten_cam_bien: str
    so_mau_dang_co: int  # có thể < 15 nếu căn hộ mới bắt đầu ghi dữ liệu
    do_doc: float | None = None  # đơn vị/phút, None nếu chưa đủ mẫu để tính
    dang_tang: bool = False
    gia_tri_dau_cua_so: float | None = None
    gia_tri_cuoi_cua_so: float | None = None


class KetQuaTuongQuan(BaseModel):
    """Kết quả nhánh tương quan đa cảm biến (Bước 3), hợp nhất với
    KetQuaBuoc2 để ra KetQuaBuoc3 cuối cùng."""

    du_du_lieu_de_phan_tich: bool  # False nếu < so_mau_toi_thieu mẫu trong buffer
    xu_huong_nhiet_do: XuHuong | None = None
    xu_huong_khoi: XuHuong | None = None
    xu_huong_gas: XuHuong | None = None
    xu_huong_muc_nuoc: XuHuong | None = None
    to_hop_nguy_hiem_phat_hien: list[str] = Field(default_factory=list)
    nang_muc: bool = False
    ly_do_nang_muc: str = ""


class KetQuaBuoc3(BaseModel):
    """Kết quả cuối cùng sau khi hợp nhất Bước 2 + tương quan xu hướng
    (Bước 3). Đây là đầu vào cho nhánh cảnh báo/HITL (Bước 4)."""

    can_ho: str
    thoi_gian: str
    muc_cuoi: MucNguyHiem
    nguon_quyet_dinh: str
    ket_qua_buoc2: KetQuaBuoc2
    ket_qua_tuong_quan: KetQuaTuongQuan


# ================================================================
# [SC-04] Bước 4 — Nhánh cảnh báo / HITL
# ================================================================


class HanhDong(BaseModel):
    """1 hành động vật lý cụ thể agent đề xuất hoặc tự thực thi.
    ten_hanh_dong là 1 khoá của action_policy.ACTIONS. Tự thực thi không qua HITL chỉ
    khi action_policy.can_auto() cho phép (KHAN_CAP + hành động `auto` của loại sự cố) -
    được validate tường minh ở node, không dựa vào LLM tự quyết định hành động nào được
    phép tự động."""

    ten_hanh_dong: str  # vd "dong_van_gas_khu", "kich_chuong_khu", "ngat_dien_khu", ...
    can_ho: str
    tu_dong_thuc_thi: bool  # True = đã thực thi (tự chạy ở KHAN_CAP, hoặc BQL đã duyệt); False = đang chờ HITL
    ly_do: str


class YeuCauHITL(BaseModel):
    """1 yêu cầu đang chờ người (BQL/Kỹ thuật) phê duyệt hoặc từ chối."""

    id_yeu_cau: str
    can_ho: str
    muc_nguy_hiem: MucNguyHiem
    hanh_dong_de_xuat: list[HanhDong]
    thoi_diem_tao: str  # ISO 8601
    han_phe_duyet_giay: int  # alert_hitl.HAN_PHE_DUYET_GIAY (60 giây)
    da_xu_ly: bool = False
    nguoi_duyet: str | None = None  # None nếu chưa ai duyệt/từ chối
    quyet_dinh: str | None = None  # "approve" | "reject" | "timeout" | None
    # Tư vấn để người duyệt đọc trước khi quyết định (llm_advisor.py)
    giai_thich: str = ""
    huong_dan_cu_dan: list[str] = Field(default_factory=list)
    nguon_tu_van: str = ""  # "llm" | "template"


class KetQuaBuoc4(BaseModel):
    """Kết quả cuối cùng của Bước 4: những gì đã thông báo + những gì
    đã/đang chờ thực thi."""

    can_ho: str
    thoi_gian: str
    muc_cuoi: MucNguyHiem
    thong_bao_da_gui: list[str] = Field(default_factory=list)  # tên kênh đã gửi (stub: "log_file")
    hanh_dong_tu_dong: list[HanhDong] = Field(default_factory=list)
    yeu_cau_hitl_moi: YeuCauHITL | None = None  # None nếu mức này không cần HITL
    # Tư vấn cho dashboard / báo cáo sau sự cố (llm_advisor.py); rỗng ở mức dưới CAO
    giai_thich: str = ""
    huong_dan_cu_dan: list[str] = Field(default_factory=list)
    nguon_tu_van: str = ""  # "llm" | "template"


class AgentAnswer(BaseModel):
    """Output có cấu trúc của agent (pattern retrieve→synthesize→validate — src/agents/nodes/).

    - `verdict` là Literal → LLM không thể bịa giá trị ngoài tập cho phép.
    - `confidence` bị kẹp trong [0, 1] → không có confidence 1.5 hay -0.3.
    - `citation_ids` ràng buộc: nếu verdict khác "uncertain" thì PHẢI có citation
      (check ở nodes/validate_node.py).
    """

    verdict: Literal["supported", "partially_supported", "unsupported", "uncertain"] = Field(
        description="Mức độ chắc chắn của câu trả lời so với ngữ cảnh"
    )
    confidence: float = Field(ge=0.0, le=1.0, description="Độ tin cậy, kẹp trong [0, 1]")
    answer: str = Field(min_length=1, max_length=2000, description="Câu trả lời cho user")
    citation_ids: list[str] = Field(default_factory=list, description="ID các chunk đã dùng, dạng ['chunk_1', ...]")

    # Quy tắc conservative: khoanh vùng "uncertain" thay vì bịa "supported" (inspire team 012).
    def is_safe(self) -> bool:
        if self.verdict != "uncertain" and not self.citation_ids:
            return False
        if self.verdict == "supported" and self.confidence < 0.6:
            return False
        return True
