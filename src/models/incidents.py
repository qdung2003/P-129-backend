"""Schema cho sự cố HITL — dùng chung giữa API và Supabase store."""

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints


class CanhBaoRequest(BaseModel):
    """Payload do lớp phát hiện (MQTT/simulator) gửi khi vượt ngưỡng."""

    can_ho: str = Field(..., min_length=1, max_length=32)
    thoi_gian: str = Field(..., min_length=1)
    nhiet_do: float | None = None
    khoi: float | None = None
    gas: float | None = None
    nuoc: float | None = None
    trang_thai: Literal["canh_bao"] = "canh_bao"
    ly_do: str = Field(default="Nhiệt độ và khói cùng vượt ngưỡng demo.", min_length=1)


class Evidence(BaseModel):
    can_ho: str
    thoi_gian: str
    nhiet_do: float | None = None
    khoi: float | None = None
    gas: float | None = None
    nuoc: float | None = None
    # Mức 0-4 của từng cảm biến theo bảng T1/T2/T3: _threshold = T1 + T3 (giá trị),
    # _speed = T2 + T3 (tốc độ tăng). None: mẫu không có nhãn (vd sự cố cũ, tạo thủ công).
    nhiet_do_threshold: int | None = None
    nhiet_do_speed: int | None = None
    khoi_threshold: int | None = None
    khoi_speed: int | None = None
    gas_threshold: int | None = None
    gas_speed: int | None = None
    nuoc_threshold: int | None = None
    nuoc_speed: int | None = None
    # None: mẫu thuộc cửa sổ bằng chứng, không được phân loại riêng từng mẫu.
    trang_thai: Literal["binh_thuong", "theo_doi", "canh_bao", "thieu_du_lieu"] | None = None
    ly_do: str | None = None


class Analysis(BaseModel):
    nguon: Literal["local", "llm", "local_du_phong"] = "local"
    so_mau: int = Field(default=1, ge=1)
    nhan_dinh: str
    gioi_han: str | None = None
    # Độ lạ so với chính vị trí (docs/detection_architecture.md mục 4.4); chỉ BQL thấy.
    do_la: str | None = None


MucSuCo = Literal["cao", "khan_cap"]


class IncidentResponse(BaseModel):
    su_kien_id: int
    can_ho: str
    bang_chung: list[Evidence]
    phan_tich: Analysis
    de_xuat: Literal["kich_chuong_mo_phong"] = "kich_chuong_mo_phong"
    trang_thai: Literal["cho_phe_duyet", "da_duyet", "tu_choi"]
    # Mức do bộ phát hiện xác định; không đổi vì BQL chậm phản hồi.
    muc_do: MucSuCo | None = None
    # Mức ưu tiên xử lý; mức Cao quá hạn được nâng lên Khẩn cấp nhưng KHÔNG tự thực thi.
    muc_uu_tien: MucSuCo | None = None
    han_duyet_luc: str | None = None
    qua_han_duyet: bool = False
    thong_bao_bql: str | None = None


class DecisionResponse(BaseModel):
    su_kien_id: int
    can_ho: str
    quyet_dinh: Literal["approve", "reject"]
    ly_do_quyet_dinh: str | None = None
    ket_qua_thuc_thi: Literal["da_thuc_thi", "bo_qua"] | None = None
    ly_do_thuc_thi: str | None = None
    bang_chung: list[Evidence] = Field(default_factory=list)


class IncidentHistoryItem(IncidentResponse):
    quyet_dinh: Literal["approve", "reject"] | None = None
    quyet_dinh_luc: str | None = None
    quyet_dinh_boi: str | None = None
    ly_do_quyet_dinh: str | None = None
    ket_qua_thuc_thi: Literal["da_thuc_thi", "bo_qua"] | None = None
    ly_do_thuc_thi: str | None = None


class RejectRequest(BaseModel):
    ly_do: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class IncidentListResponse(BaseModel):
    du_lieu: list[IncidentResponse]


class IncidentHistoryResponse(BaseModel):
    du_lieu: list[IncidentHistoryItem]
