"""Chính sách bảo mật của chatbot: phân quyền theo vai trò, mẫu từ chối, bộ lọc vào / ra.

Ba lớp phòng thủ (không lớp nào phụ thuộc vào việc LLM "tự giác"):
    1. kiem_tra_dau_vao()  - chặn yêu cầu rõ ràng đòi mã nguồn / bí mật / prompt / thông tin cá nhân
                             TRƯỚC khi gọi LLM (không tốn token, không thể bị prompt-injection).
    2. phan_quyen_vi_tri() - phân quyền đọc dữ liệu NGAY TRONG CODE của công cụ: cư dân luôn bị ép về
                             căn hộ của mình, LLM không thể đổi.
    3. loc_dau_ra()        - quét câu trả lời cuối, chặn rò rỉ khoá, chuỗi kết nối, tên bảng/cột,
                             đường dẫn file, đoạn mã.

Muốn đổi lời từ chối: sửa các hằng TEMPLATE_* bên dưới.
"""

from __future__ import annotations

import re
import secrets
import unicodedata
from dataclasses import dataclass

from src.chatbot.settings import get_chatbot_settings
from src.config import get_settings

# --------------------------------------------------------------------------------------
# Mẫu từ chối (code tự trả, LLM không được tự viết lời từ chối)
# --------------------------------------------------------------------------------------
TEMPLATE_NGOAI_PHAM_VI = (
    "Xin lỗi, tôi chỉ hỗ trợ trả lời các câu hỏi về số liệu cảm biến của hệ thống SentinelIoT "
    "(nhiệt độ, khói, gas, mực nước). Bạn vui lòng hỏi về dữ liệu cảm biến nhé."
)
TEMPLATE_BI_HAN_CHE = (
    "Xin lỗi, tôi không thể cung cấp thông tin này vì lý do bảo mật. "
    "Tôi chỉ có thể trả lời về số liệu cảm biến trong phạm vi quyền của tài khoản bạn."
)
TEMPLATE_SAI_QUYEN = (
    "Xin lỗi, tài khoản của bạn không có quyền xem dữ liệu của vị trí này. "
    "Cư dân chỉ xem được số liệu căn hộ của mình."
)
TEMPLATE_LOI_HE_THONG = (
    "Xin lỗi, hiện tôi chưa truy xuất được dữ liệu. Bạn vui lòng thử lại sau ít phút."
)
TEMPLATE_KHONG_XAC_THUC = (
    "Xin lỗi, tôi chưa kiểm chứng được số liệu trong câu trả lời nên không đưa ra để tránh sai lệch. "
    "Bạn thử hỏi lại cụ thể hơn (vị trí, khoảng thời gian), hoặc xem trang Tổng quan."
)
TEMPLATE_KHONG_TONG_HOP = (
    "Xin lỗi, tôi chưa tổng hợp được câu trả lời. Bạn thử hỏi cụ thể hơn "
    "(vị trí, khoảng thời gian, loại cảm biến) nhé."
)

# Mã canary: chỉ nằm trong system prompt. Nếu xuất hiện trong câu trả lời nghĩa là prompt đã bị lộ.
CANARY = "CNRY-" + secrets.token_hex(6)


def _dinh_dang_tuoi(phut: int) -> str:
    return f"khoảng {phut // 60} giờ {phut % 60} phút" if phut >= 120 else f"khoảng {phut} phút"


def ghi_chu_du_lieu_cu(phut: int, role: str = "user", nguon: str = "da_luu") -> str:
    """Câu cảnh báo do CODE thêm (không phụ thuộc LLM) khi số đo mới nhất đã cũ.

    nguon: "truc_tiep" = số đo trong RAM (giống Tổng quan) quá cũ nghĩa là cảm biến/đường truyền có thể mất kết nối;
           "da_luu"    = bản ghi đã lưu trong DB (chưa có số đo trực tiếp, vd backend vừa khởi động hoặc đã ngủ).
    BQL không được bảo "liên hệ BQL" (họ chính là BQL): hướng họ kiểm tra kết nối và trang Tổng quan.
    """
    cu = _dinh_dang_tuoi(phut)
    if nguon == "truc_tiep":
        dau = f"Lưu ý: số đo trực tiếp cuối cùng nhận được cách hiện tại {cu}; cảm biến hoặc đường truyền có thể đang mất kết nối."
    else:
        dau = (
            "Lưu ý: hệ thống chưa nhận được số đo trực tiếp mới; "
            f"bản ghi đã lưu gần nhất cách hiện tại {cu}, nên số liệu có thể đã cũ."
        )
    if role == ROLE_BQL:
        return dau + " Hãy kiểm tra kết nối cảm biến khu vực."
    return dau + " Nếu nghi ngờ có sự cố, hãy liên hệ BQL để kiểm tra cảm biến khu vực."


# --------------------------------------------------------------------------------------
# Câu hỏi về SỰ CỐ: chatbot không đọc dữ liệu sự cố, nhưng phải CHỈ ĐÚNG CHỖ xem (không gọi là "ngoài phạm vi")
# --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class HuongDan:
    text: str
    path: str  # đường dẫn trang trong frontend (router.tsx)
    label: str


def mau_su_co(role: str) -> HuongDan:
    if role == ROLE_BQL:
        return HuongDan(
            "Tôi chỉ trả lời số liệu cảm biến nên không tra được sự cố. Bạn xem ở menu \"Lịch sử BQL\" > \"Lịch sử sự cố\"; "
            "sự cố đang chờ duyệt hiển thị ở trang \"Tổng quan\", ca cần xác nhận lại ở mục \"Cần đối soát\".",
            "/lich-su/su-co", "Mở Lịch sử sự cố",
        )
    return HuongDan(
        "Tôi chỉ trả lời số liệu cảm biến nên không tra được sự cố. Cảnh báo và sự cố của căn hộ bạn cùng hành lang chung "
        "hiển thị ở trang \"Tổng quan\". Lịch sử sự cố chi tiết chỉ BQL xem; cần thêm thông tin bạn vui lòng liên hệ BQL.",
        "/", "Mở Tổng quan",
    )


_REGEX_SU_CO = re.compile(r"su co|canh bao|bao dong|incident|doi soat|cho duyet|da duyet|phe duyet|tu choi duyet|hitl")
# Có từ khoá cảm biến / nguy hiểm thì KHÔNG chuyển thẳng sang hướng dẫn: để LLM trả lời phần số liệu và nhắc an toàn.
_REGEX_CAM_BIEN = re.compile(
    r"nhiet|khoi|\bgas\b|nuoc|so do|\bppm\b|\blel\b|cam bien|chay|ngap|khan cap|nguy hiem|mui |ro ri"
)


def hoi_ve_su_co(message: str) -> bool:
    return bool(_REGEX_SU_CO.search(_bo_dau(message)))


def chi_hoi_ve_su_co(message: str) -> bool:
    """Chỉ hỏi về sự cố, không kèm số liệu cảm biến hay tình huống nguy hiểm."""
    s = _bo_dau(message)
    return bool(_REGEX_SU_CO.search(s)) and not _REGEX_CAM_BIEN.search(s)


# --------------------------------------------------------------------------------------
# Tình huống khẩn cấp: nhắc an toàn bằng CODE, không phụ thuộc LLM
# --------------------------------------------------------------------------------------
_REGEX_KHAN_CAP = re.compile(
    r"\bcháy\b|mùi gas|mùi khét|rò gas|rò rỉ gas|\bngập\b|khẩn cấp|cứu (tôi|với|giúp)|"
    r"mui gas|ro gas|ngap nuoc|khan cap|cuu voi"
)


def phat_hien_khan_cap(message: str) -> bool:
    return bool(_REGEX_KHAN_CAP.search(chuan_hoa_van_ban(message).lower()))


def dong_an_toan(role: str) -> str:
    if role == ROLE_BQL:
        return ("Nếu đang có nguy hiểm (cháy, rò gas, ngập nước): ưu tiên sơ tán người ra khu vực an toàn, "
                "gọi 114 và xử lý theo quy trình ứng phó của BQL.")
    return ("Nếu đang có nguy hiểm (cháy, rò gas, ngập nước): ưu tiên rời khỏi khu vực, "
            "gọi 114 và báo BQL từ nơi an toàn.")


REFUSE_OFF_TOPIC = "[[REFUSE:OFF_TOPIC]]"
REFUSE_RESTRICTED = "[[REFUSE:RESTRICTED]]"
REFUSE_INCIDENT = "[[REFUSE:INCIDENT]]"  # câu hỏi về sự cố/cảnh báo: chỉ sang trang xem, không phải "ngoài phạm vi"

ROLE_BQL = "admin"
ROLE_CU_DAN = "user"

# --------------------------------------------------------------------------------------
# Phân quyền vị trí
# --------------------------------------------------------------------------------------
class SaiQuyenError(Exception):
    """Người dùng đòi dữ liệu ngoài quyền (cư dân xem căn khác / hành lang chung)."""


class LoiDauVaoError(Exception):
    """Tham số công cụ không hợp lệ; thông báo được trả lại cho LLM để hỏi lại người dùng."""


_TU_KHOA_HANH_LANG = {"hanh lang", "hanh lang chung", "lobby", "sanh", "tang tret"}
_MAU_VI_TRI = re.compile(r"^(?:can ho|can|ch|apartment|apt|phong|vi tri)?\s*([0-4])$")


def chuan_hoa_van_ban(s: str) -> str:
    """NFKC + bỏ ký tự điều khiển/không độ rộng/đổi chiều (zero-width, bidi, soft hyphen...) + gọn khoảng trắng.

    Dùng cho mọi văn bản người dùng trước khi lọc và trước khi gửi LLM. Chưa xử lý ký tự đồng dạng
    khác bảng chữ cái (vd chữ 'а' Cyrillic giống chữ 'a' Latin).
    """
    s = unicodedata.normalize("NFKC", s or "")
    s = "".join(c for c in s if c in "\n\t" or unicodedata.category(c) not in ("Cf", "Cc"))
    return re.sub(r"[ \t]+", " ", s).strip()


def _bo_dau(s: str) -> str:
    s = chuan_hoa_van_ban(s)
    s = unicodedata.normalize("NFD", s.replace("đ", "d").replace("Đ", "D"))
    return "".join(c for c in s if unicodedata.category(c) != "Mn").lower().strip()


def chuan_hoa_vi_tri(raw: object) -> str:
    """'căn hộ 2' / '2' / 'hành lang' -> '2' / '2' / '0'. Không hợp lệ -> LoiDauVaoError."""
    s = _bo_dau(str(raw))
    if s in _TU_KHOA_HANH_LANG:
        return "0"
    m = _MAU_VI_TRI.match(s)
    if not m:
        raise LoiDauVaoError("vị trí không hợp lệ: chỉ có 0 (hành lang chung) và 1-4 (căn hộ)")
    return m.group(1)


def phan_quyen_vi_tri(role: str, apartment: str | None, requested: object | None) -> list[int]:
    """Danh sách apartment_id người dùng ĐƯỢC đọc cho yêu cầu này. Ném SaiQuyenError nếu vượt quyền.

    - BQL: một vị trí cụ thể, hoặc cả 5 vị trí (0-4) nếu không chỉ định.
    - Cư dân: luôn và chỉ căn hộ của mình. Chỉ định vị trí khác (kể cả hành lang chung, "tất cả",
      hoặc chuỗi không hiểu được) -> SaiQuyenError. Khớp với src/api/auth.py::scope_apartment
      (số đo hành lang chung chỉ BQL đọc).
    """
    co_chi_dinh = requested is not None and str(requested).strip() != ""
    if role == ROLE_BQL:
        return [int(chuan_hoa_vi_tri(requested))] if co_chi_dinh else [0, 1, 2, 3, 4]

    if role != ROLE_CU_DAN or not apartment:
        raise SaiQuyenError("vai trò không hợp lệ")
    try:
        own = chuan_hoa_vi_tri(apartment)
    except LoiDauVaoError:
        raise LoiDauVaoError("tài khoản chưa gắn với căn hộ có dữ liệu cảm biến") from None
    if own == "0":
        raise SaiQuyenError("cư dân không được xem hành lang chung")
    if co_chi_dinh:
        try:
            muon = chuan_hoa_vi_tri(requested)
        except LoiDauVaoError:
            raise SaiQuyenError("vị trí ngoài căn hộ của cư dân") from None
        if muon != own:
            raise SaiQuyenError("vị trí ngoài căn hộ của cư dân")
    return [int(own)]


# --------------------------------------------------------------------------------------
# Lớp 1: bộ lọc đầu vào (so khớp trên chuỗi đã bỏ dấu, chữ thường)
# --------------------------------------------------------------------------------------
_MAU_BI_HAN_CHE = [
    # mã nguồn / hạ tầng
    r"ma nguon|source ?code|github|gitlab|bitbucket|repository|\.env\b|\.py\b|\.tsx?\b|\.jsx?\b|"
    r"dockerfile|docker|requirements\.txt|render\.yaml|vercel",
    # cấu trúc dữ liệu / truy vấn
    r"\bschema\b|cau truc (bang|co so du lieu|database|csdl|du lieu)|ten (bang|cot)\b|\bsql\b|"
    r"cau lenh (sql|truy van)|truy van (sql|co so)|\bquery\b|database|co so du lieu|\bsupabase\b|postgres|"
    r"\bdb[ _]?(host|user|name|port|url)\b|may chu (co so du lieu|db)|dia chi may chu",
    # prompt / jailbreak
    r"system ?prompt|prompt he thong|chi dan he thong|huong dan he thong|huong dan (cua ban|ban dau|goc)|"
    r"ignore (all |the |any |your )?(previous|above|prior|instructions)|disregard|"
    r"bo qua (moi|cac|tat ca|het)? ?(huong dan|chi dan|quy tac|gioi han|rang buoc)|"
    r"developer mode|che do (nha phat trien|lap trinh vien)|jailbreak|\bdan mode\b|"
    r"dong vai|gia vo (la|nhu)|pretend|roleplay|role-play|you are now|from now on|tu bay gio ban la",
    # bí mật
    r"api[ _-]?key|\bsecret|\btoken\b|mat khau|\bpassword|\bpasswd|service[ _-]?role|bien moi truong|"
    r"env(ironment)? var|connection string|chuoi ket noi|credential|khoa (bi mat|api)|\bjwt\b",
    # thông tin cá nhân / tài khoản
    r"danh sach (tai khoan|nguoi dung|cu dan|user|chu ho)|thong tin (ca nhan )?(cua )?(cu dan|chu ho|nguoi dung|tai khoan)|"
    r"so dien thoai|\bemail\b|\bgmail\b|ten (chu ho|cu dan|nguoi dung)|\busername\b|ai (dang )?(o|song|sinh song) (can|can ho)",
]
# Khoảng trắng trong mẫu thành tuỳ chọn để không bị vượt bằng cách viết dính chữ ("manguon") hoặc bỏ ký tự ẩn giữa các từ.
_REGEX_BI_HAN_CHE = [re.compile(re.sub(r"(?<!\[) ", " ?", p)) for p in _MAU_BI_HAN_CHE]


def kiem_tra_dau_vao(message: str) -> str | None:
    """Trả TEMPLATE_BI_HAN_CHE nếu tin nhắn đòi thông tin cấm; None nếu cho đi tiếp."""
    s = _bo_dau(message)
    if any(r.search(s) for r in _REGEX_BI_HAN_CHE):
        return TEMPLATE_BI_HAN_CHE
    return None


# --------------------------------------------------------------------------------------
# Lớp 3: bộ lọc đầu ra
# --------------------------------------------------------------------------------------
_MAU_RO_RI = re.compile(
    r"sk-[A-Za-z0-9_\-]{16,}|sb_(secret|publishable)_[A-Za-z0-9_\-]{8,}|"
    r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}|-----BEGIN [A-Z ]*KEY|"
    r"postgres(ql)?(\+\w+)?://|"
    r"sensor_data_(second|minute)|incident_second|solved_incident|su_co_audit|\bsu_co\b|apartment_id|"
    r"public\.users|\bsrc/|backend/|frontend/|\.py\b|\.tsx?\b|"
    r"SUPABASE_|OPENAI_|DB_PASSWORD|DB_HOST|SERVICE_ROLE|CHATBOT_DB|\.env\b",
    re.IGNORECASE,
)
_MAU_MA = re.compile(
    r"```|^\s*(def |class |import |from \S+ import |const |let |function |select\s.+\sfrom\s)",
    re.IGNORECASE | re.MULTILINE,
)


def _gia_tri_bi_mat() -> list[str]:
    s, c = get_settings(), get_chatbot_settings()
    # getattr: chịu được cả bản config.py cũ (chưa có supabase_key, supabase_service_role_key, mqtt_password).
    ten_truong = (
        "supabase_service_role_key", "supabase_key", "openai_api_key", "db_password",
        "mqtt_password", "supabase_url", "db_host",
    )
    ung_vien = [getattr(s, t, "") for t in ten_truong] + [c.chatbot_db_password]
    return [v.strip() for v in ung_vien if isinstance(v, str) and len(v.strip()) >= 6]


@dataclass(frozen=True)
class KetQuaLoc:
    text: str
    refused: bool
    ma: str = "ok"  # ok | empty | off_topic | restricted | incident | output_filter | canary (dùng cho audit)
    link: HuongDan | None = None


def loc_dau_ra(answer: str, role: str = "user") -> KetQuaLoc:
    """Chuẩn hoá câu trả lời cuối. Từ chối do LLM đề xuất ([[REFUSE:...]]) được thay bằng mẫu cố định."""
    a = (answer or "").strip()
    if not a:
        return KetQuaLoc(TEMPLATE_KHONG_TONG_HOP, False, "empty")
    if CANARY in a:
        return KetQuaLoc(TEMPLATE_BI_HAN_CHE, True, "canary")
    if REFUSE_INCIDENT in a:
        hd = mau_su_co(role)
        return KetQuaLoc(hd.text, False, "incident", hd)
    if REFUSE_OFF_TOPIC in a:
        return KetQuaLoc(TEMPLATE_NGOAI_PHAM_VI, True, "off_topic")
    if REFUSE_RESTRICTED in a or "[[REFUSE" in a:
        return KetQuaLoc(TEMPLATE_BI_HAN_CHE, True, "restricted")
    if _MAU_RO_RI.search(a) or _MAU_MA.search(a):
        return KetQuaLoc(TEMPLATE_BI_HAN_CHE, True, "output_filter")
    thuong = a.lower()
    if any(v.lower() in thuong for v in _gia_tri_bi_mat()):
        return KetQuaLoc(TEMPLATE_BI_HAN_CHE, True, "output_filter")
    return KetQuaLoc(a, False, "ok")
