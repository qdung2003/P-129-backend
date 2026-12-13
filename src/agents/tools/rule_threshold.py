"""
src/agents/tools/rule_threshold.py
====================================
Tool nhánh A của Bước 2: phát hiện bất thường bằng bảng ngưỡng cố định T1, T2, T3
(docs/detection_architecture.md mục 3-4). Không dùng học máy.

Số đo lấy từ 6 mảng song song trong backend (sensor_data_second.BoDemSensorDataSecond); số đo
mới đã được thêm vào đó trước khi gọi kiem_tra_rule. Mỗi cảm biến, mỗi dòng bảng:

1. T1 + T3: lấy T3 + 4 số đo gần nhất, xếp theo giá trị, bỏ 2 số nhỏ nhất và 2 số lớn nhất
   (loại tối đa 2 số đo sai, vd cảm biến siêu âm nhảy sai, một số đo gas lỗi). Trung bình cộng
   T3 số còn lại >= cận dưới T1 của dòng → đạt dòng đó.
2. T2 + T3: cũng lấy T3 + 4 số đo gần nhất, bỏ 2 số nhỏ nhất và 2 số lớn nhất, lấy trung bình cộng T3
   số còn lại, TRỪ số tham chiếu → hiệu. Số tham chiếu là trung vị của 5 số đo quanh mốc cách T3 giây
   (_tham_chieu_t2): như phần trung bình, loại được tối đa 2 số đo sai. Trước đây tham chiếu là một số
   đo thô, nên một số đo sai thấp (vd nhiệt 0 °C giữa lúc 28 °C) làm hiệu vọt lên Khẩn cấp đúng T3
   giây sau. Với chuỗi tăng đơn điệu, trung vị đó đúng bằng số đo ở mốc cách T3 giây, nên đà tăng
   thật được phát hiện y như trước.
   Hiệu >= a × nhiễu đỉnh + b × tốc độ căn cứ → đạt dòng đó; a,b riêng từng cảm biến và mức
   (HE_SO_T2). Nhiễu đỉnh là hiệu lớn nhất của dòng đó khi chỉ có nhiễu (NHIEU_DINH_SPEED, đo bằng
   scripts/do_nhieu_dinh_speed.py). Với đà tăng đều r, hiệu chỉ bằng r × (T3 − 3) / 2, nhưng KHÔNG
   nhân hệ số này vào ngưỡng. Cột cận dưới của BANG_T2 là tốc độ căn cứ, b có đơn vị giây.

Mức của mỗi đường = dòng cao nhất đạt được (0 nếu không dòng nào đạt). Chưa đủ số đo liên tiếp
(hai số đo cách nhau quá khoang_cach_mau_toi_da_giay là mất liên tục) thì dòng đó chưa đạt.
Số đo 1 lần/giây nên N số đo ứng với N giây. Số gộp cảm biến s = T1 + T2/2; mức cảm biến =
map(s) ([0,1)=An toàn … ≥4=Khẩn cấp). Ba loại: rò nước = s nước, rò gas = s gas, cháy =
√(s nhiệt × s khói) (thiếu một đầu dò nhiệt/khói không giữ được mức: s còn lại + 2). Mức vị
trí = max mức ba loại.

Giữ mức khi mất đầu dò: đầu dò mất (bản tin không còn số đo của nó), hoặc vừa có lại nhưng đoạn
số đo mới chưa đủ T3 + 4 số đo của một dòng, thì dòng đó xét ở cuối đoạn liên tục trước (mức cuối
đã biết của cảm biến), miễn đoạn đó kết thúc trong noi_tiep_dot_canh_bao_toi_da_giay trước số đo
đang xét. Cảm biến đang giữ mức ghi trong KetQuaRule.cam_bien_giu_muc. Quá thời gian đó mà
vẫn chưa có số đo mới đủ thì dòng chưa đạt như thường.

Mỗi bảng T1, T2 có đúng 4 dòng ứng với 4 mức Thấp, Trung bình, Cao, Khẩn cấp (cận dưới tăng
dần, T3 giảm dần; dòng Khẩn cấp T3 ít nhất 5). Bảng khớp docs/detection_architecture.md mục
3.2-3.5. Thời gian lấy theo timestamp của số đo, không theo đồng hồ máy.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import fsum, sqrt
from threading import Lock

from src.agents.tools.mang_nhan import lay_bo_dem_nhan
from src.config import get_settings
from src.models.schemas import DuLieuCamBien, KetQuaRule, MucNguyHiem
from src.services.sensor_data_second import VI_TRI_HOP_LE, lay_bo_dem

THAP, TRUNG_BINH, CAO, KHAN_CAP = (
    MucNguyHiem.THAP,
    MucNguyHiem.TRUNG_BINH,
    MucNguyHiem.CAO,
    MucNguyHiem.KHAN_CAP,
)


@dataclass(frozen=True)
class Dong:
    """Một dòng bảng: cận dưới, T3 (giây phải duy trì), mức, phân loại."""

    nguong: float
    giay: float
    muc: MucNguyHiem
    phan_loai: str


KHAN_CAP_TOI_THIEU_GIAY = 5

# ---- T1 + T3: giá trị hiện tại (so sánh >=), xếp theo cận dưới tăng dần ----
BANG_T1: dict[str, tuple[Dong, ...]] = {
    "gas_pct_lel": (  # % LEL
        Dong(3, 60, THAP, "theo_doi"),
        Dong(5, 30, TRUNG_BINH, "canh_bao_bql_kiem_tra"),
        Dong(8, 10, CAO, "canh_bao_uu_tien"),
        Dong(10, 5, KHAN_CAP, "nguy_hiem_bao_dong"),
    ),
    "khoi_ppm": (  # ppm; ngưỡng theo PRD 6.3
        Dong(15, 60, THAP, "theo_doi"),  # nền 5 ppm + 6 lần độ lệch (PRD 6.2)
        Dong(50, 30, TRUNG_BINH, "bat_thuong"),  # canh_bao
        Dong(200, 10, CAO, "canh_bao_uu_tien"),  # nguy_hiem
        Dong(500, 5, KHAN_CAP, "canh_bao_khan_cap"),  # khan_cap
    ),
    "muc_nuoc_cm": (  # cm; sàn khô = 0
        Dong(0.3, 5 * 60, THAP, "theo_doi"),  # nước lau sàn, nước bắn khô trong vài phút
        Dong(1, 2 * 60, TRUNG_BINH, "thong_bao_bql"),  # 10 lít/m² nước đọng
        Dong(2, 60, CAO, "uu_tien_kiem_tra"),
        Dong(5, 10, KHAN_CAP, "canh_bao_khan"),  # ngang ổ cắm kéo dài, thiết bị đặt sàn
    ),
    "nhiet_do_C": (  # °C; cảm biến gắn trần
        Dong(45, 2 * 60, THAP, "theo_doi"),  # trên kỷ lục nóng VN 44.2 °C
        Dong(50, 30, TRUNG_BINH, "thong_bao_bql"),  # nhiệt độ môi trường tối đa của đầu báo A1
        Dong(54, 15, CAO, "uu_tien_kiem_tra"),  # 54-65 °C: dải tác động đầu báo nhiệt A1
        Dong(57, 5, KHAN_CAP, "canh_bao_khan"),  # 57 °C: đầu báo nhiệt cố định thông dụng
    ),
}

# ---- T2 + T3: tốc độ tăng (đơn vị/giây) ----
# Cột cận dưới = tốc độ thật làm căn cứ (rò, vỡ ống, cháy), xếp tăng dần.
# Ngưỡng hiệu T2 = a × NHIEU_DINH_SPEED + b × cận dưới, dùng T3 của bảng này.
BANG_T2: dict[str, tuple[Dong, ...]] = {
    "gas_pct_lel": (  # % LEL/giây
        Dong(0.01, 60, THAP, "tang_nhe"),
        Dong(0.02, 30, TRUNG_BINH, "tang_dang_chu_y"),
        Dong(0.05, 10, CAO, "tang_nhanh"),
        Dong(0.10, 5, KHAN_CAP, "tang_rat_nhanh"),
    ),
    "khoi_ppm": (  # ppm/giây
        Dong(0.05, 60, THAP, "tang_nhe"),
        Dong(0.10, 30, TRUNG_BINH, "tang_dang_chu_y"),
        Dong(0.25, 15, CAO, "tang_nhanh"),
        Dong(0.50, 10, KHAN_CAP, "tang_rat_nhanh"),  # 30 ppm/phút
    ),
    "muc_nuoc_cm": (  # cm/giây
        Dong(0.0015, 5 * 60, THAP, "theo_doi"),  # rò ~10 lít/phút loang 10 m²
        Dong(0.002, 2 * 60, TRUNG_BINH, "thong_bao_bql"),  # vỡ ống 15 mm (~17 lít/phút) loang 10 m² (0.0028)
        Dong(0.005, 60, CAO, "uu_tien_kiem_tra"),  # vỡ ống dồn vào <= 5 m²
        Dong(0.02, 30, KHAN_CAP, "canh_bao_khan"),  # nhanh hơn sức xả một ống: nước từ ngoài vào
    ),
    "nhiet_do_C": (  # °C/giây
        Dong(0.02, 3 * 60, THAP, "theo_doi"),
        Dong(0.055, 60, TRUNG_BINH, "thong_bao_bql"),  # 3.3 °C/phút: dao động tối đa nơi đặt đầu báo gia tăng
        Dong(0.10, 20, CAO, "uu_tien_kiem_tra"),
        Dong(0.14, 10, KHAN_CAP, "canh_bao_khan"),  # 8.3 °C/phút (15 °F/phút): đầu báo nhiệt gia tăng
    ),
}
CAC_COT = tuple(BANG_T1)
COT_NHIET, COT_KHOI, COT_GAS, COT_NUOC = "nhiet_do_C", "khoi_ppm", "gas_pct_lel", "muc_nuoc_cm"


def so_gop(t1: int, t2: int) -> float:
    """T1 + T2/2; T1/T2 ∈ {0..4}."""
    return int(t1) + int(t2) / 2.0


def map_muc_gop(s: float) -> int:
    """[0,1)=0, [1,2)=1, [2,3)=2, [3,4)=3, ≥4=4."""
    if s < 1:
        return 0
    if s < 2:
        return 1
    if s < 3:
        return 2
    if s < 4:
        return 3
    return 4


@dataclass(frozen=True)
class GopSuCo:
    so_gop_cam_bien: dict[str, float]
    muc_tung_cam_bien: dict[str, int]
    so_chay: float
    so_gas: float
    so_nuoc: float
    muc_chay: int
    muc_gas: int
    muc_nuoc: int
    muc_rule: int
    loai_su_co: tuple[str, ...]
    ly_do_loai: tuple[str, ...]


def gop_su_co(
    threshold: dict[str, int],
    speed: dict[str, int],
    *,
    thieu_nhiet: bool = False,
    thieu_khoi: bool = False,
) -> GopSuCo:
    """Gộp T1/T2 thành 3 điểm sự cố; muc_rule = max mức rò nước, rò gas, cháy."""
    s = {cot: so_gop(int(threshold.get(cot, 0) or 0), int(speed.get(cot, 0) or 0)) for cot in CAC_COT}
    muc_cb = {cot: map_muc_gop(s[cot]) for cot in CAC_COT}
    s_n, s_k = s[COT_NHIET], s[COT_KHOI]
    if thieu_nhiet and thieu_khoi:
        so_chay = 0.0
    elif thieu_nhiet:
        so_chay = s_k + 2
    elif thieu_khoi:
        so_chay = s_n + 2
    else:
        so_chay = sqrt(s_n * s_k)
    so_gas, so_nuoc = s[COT_GAS], s[COT_NUOC]
    muc_chay, muc_gas, muc_nuoc = map_muc_gop(so_chay), map_muc_gop(so_gas), map_muc_gop(so_nuoc)
    loai: list[str] = []
    ly_do: list[str] = []
    if muc_chay >= THAP:
        loai.append("fire")
        ly_do.append("chay")
    if muc_gas >= THAP:
        loai.append("gas")
        ly_do.append("ro_gas")
    if muc_nuoc >= THAP:
        loai.append("flood")
        ly_do.append("ro_nuoc")
    return GopSuCo(
        so_gop_cam_bien=s,
        muc_tung_cam_bien=muc_cb,
        so_chay=so_chay,
        so_gas=so_gas,
        so_nuoc=so_nuoc,
        muc_chay=muc_chay,
        muc_gas=muc_gas,
        muc_nuoc=muc_nuoc,
        muc_rule=max(muc_chay, muc_gas, muc_nuoc),
        loai_su_co=tuple(loai),
        ly_do_loai=tuple(ly_do),
    )


SO_BO_MOI_DAU = 2  # sau khi xếp theo giá trị: bỏ 2 số nhỏ nhất và 2 số lớn nhất
SO_DO_THAM_CHIEU_T2 = 2 * SO_BO_MOI_DAU + 1  # 5: trung vị loại được tối đa 2 số đo sai


def so_do_t1(giay: float) -> int:
    """Số đo xét cho một dòng T1: T3 + 4 (bỏ 4 số, còn T3)."""
    return int(giay) + 2 * SO_BO_MOI_DAU


def so_do_t2(giay: float) -> int:
    """Số đo xét cho một dòng T2: T3 + 4 (bỏ 4 số, còn T3), như T1."""
    return int(giay) + 2 * SO_BO_MOI_DAU


# Nhiễu đỉnh của hiệu T2 ở từng dòng của BANG_T2 (Thấp, Trung bình, Cao, Khẩn cấp), đơn vị đo: hiệu lớn
# nhất khi chỉ có nhiễu, đo trên dữ liệu mô phỏng 24 giờ × 4 căn (seed 7, nhiễu src/ml/nhieu_cam_bien.py),
# làm tròn lên 3 chữ số có nghĩa. Đo lại bằng `python -m scripts.do_nhieu_dinh_speed` khi đổi nhiễu cảm
# biến, T3 hoặc cách tính hiệu.
# Các giá trị dưới đây đo khi tham chiếu còn là một số đo thô (trước 08/12/2026). Trung vị 5 số dao động
# ít hơn một số thô nên nhiễu đỉnh thật dự kiến thấp hơn: ngưỡng hiện tại nghiêng về ít báo nhầm, chưa đo lại.
NHIEU_DINH_SPEED: dict[str, tuple[float, float, float, float]] = {
    "gas_pct_lel": (2.34, 2.37, 2.42, 2.56),
    "khoi_ppm": (1.50, 1.28, 1.01, 0.931),
    "muc_nuoc_cm": (0.474, 0.637, 0.440, 0.653),
    "nhiet_do_C": (0.135, 0.134, 0.132, 0.134),
}
# (a, b giây) theo Thấp / Trung bình / Cao / Khẩn cấp, từ eval/results/t2_final_locked.json.
# Chỉ 5/16 dòng đạt bộ thử mô phỏng; gas/nước còn bỏ sót. Lỗi mẫu 0 ở số tham chiếu đã hết báo nhầm nhờ
# trung vị (_tham_chieu_t2); bước nhảy thật vẫn được tính là tăng nhanh (vd nhiệt +1 °C giữ 8 giây).
HE_SO_T2: dict[str, tuple[tuple[float, float], ...]] = {
    "gas_pct_lel": ((1.0, 127.234401), (1.0, 63.397500), (1.0, 22.432480), (1.0, 9.366360)),
    "khoi_ppm": ((1.0, 8.835960), (1.0, 7.784370), (1.0, 4.023284), (1.0, 2.826216)),
    "muc_nuoc_cm": ((1.0, 93.028667), (1.0, 6.407501), (1.0, 87.294000), (1.0, 40.326800)),
    "nhiet_do_C": ((1.0, 78.156350), (1.0, 27.941691), (1.0, 7.242960), (1.0, 2.753558)),
}


def nguong_hieu_speed(cot: str) -> tuple[float, ...]:
    """Hiệu mỗi dòng T2 cần đạt: a × nhiễu đỉnh + b × tốc độ căn cứ, không nhân T3."""
    return tuple(
        a * nhieu_dinh + b * dong.nguong
        for dong, nhieu_dinh, (a, b) in zip(BANG_T2[cot], NHIEU_DINH_SPEED[cot], HE_SO_T2[cot], strict=True)
    )


ChuoiSoDo = list[tuple[datetime, float]]  # (thời điểm, giá trị) của một cảm biến, cũ trước mới sau


@dataclass
class _TrangThaiViTri:
    """Chỉ nhớ số đo gần nhất đã xét, để bỏ qua bản tin cũ hoặc trùng thời điểm."""

    mau_cuoi: datetime | None = None
    ket_qua_cuoi: KetQuaRule | None = None


_khoa = Lock()
_trang_thai: dict[str, _TrangThaiViTri] = {}


def xoa_trang_thai() -> None:
    """Xóa kết quả đã xét của mọi vị trí và 10 mảng nhãn (dùng trong test)."""
    with _khoa:
        _trang_thai.clear()
        lay_bo_dem_nhan().xoa_het()


def _doc_thoi_gian(timestamp: str) -> datetime:
    """Parse ISO 8601. Thiếu múi giờ thì coi là UTC, giống mqtt_ingest."""
    thoi_gian = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    if thoi_gian.tzinfo is None:
        thoi_gian = thoi_gian.replace(tzinfo=UTC)
    return thoi_gian


def _so_do_vi_tri(can_ho: str, den: datetime) -> list[tuple[datetime, dict[str, float | None]]]:
    """Số đo của vị trí trong 6 mảng song song; vị trí ngoài 0-4 không có trong đó → []."""
    vi_tri = VI_TRI_HOP_LE.get(str(can_ho))
    if vi_tri is None:
        return []
    return lay_bo_dem().so_do_vi_tri(vi_tri, den)


def _chuoi(so_do: list[tuple[datetime, dict[str, float | None]]], cot: str) -> ChuoiSoDo:
    """Chuỗi giá trị của một cảm biến; bỏ số đo có đầu dò đó hỏng (None)."""
    return [(t, gia_tri[cot]) for t, gia_tri in so_do if gia_tri[cot] is not None]


def _bo_hai_dau(gia_tri: list[float]) -> list[float]:
    """Xếp theo giá trị, bỏ SO_BO_MOI_DAU số nhỏ nhất và SO_BO_MOI_DAU số lớn nhất."""
    return sorted(gia_tri)[SO_BO_MOI_DAU : len(gia_tri) - SO_BO_MOI_DAU]


def _doan_cuoi(chuoi: ChuoiSoDo, so_luong: int) -> ChuoiSoDo | None:
    """Cửa sổ 1 mẫu/giây theo timestamp thực; nội suy khi nhịp gửi thay đổi.

    Không nội suy qua khoảng mất liên tục. Giữ phép lọc/ngưỡng hiệu chuẩn ở nhịp 1 Hz.
    None nếu chưa phủ đủ thời gian.
    """
    if so_luong < 1 or not chuoi:
        return None
    den = chuoi[-1][0]
    tu = den - timedelta(seconds=so_luong - 1)
    dau = bisect_right(chuoi, tu, key=lambda mau: mau[0]) - 1
    if dau < 0:
        return None
    doan = chuoi[dau:]
    khoang = get_settings().khoang_cach_mau_toi_da_giay
    if any((sau[0] - truoc[0]).total_seconds() > khoang for truoc, sau in zip(doan, doan[1:])):
        return None
    if len(doan) == so_luong and all((sau[0] - truoc[0]).total_seconds() == 1 for truoc, sau in zip(doan, doan[1:])):
        return doan
    ket_qua = []
    index = 0
    for offset in range(so_luong):
        t = tu + timedelta(seconds=offset)
        while index + 1 < len(doan) and doan[index + 1][0] <= t:
            index += 1
        truoc, gia_tri = doan[index]
        if truoc != t:
            sau, gia_tri_sau = doan[index + 1]
            ti_le = (t - truoc).total_seconds() / (sau - truoc).total_seconds()
            gia_tri += (gia_tri_sau - gia_tri) * ti_le
        ket_qua.append((t, gia_tri))
    return ket_qua


def _cac_doan(chuoi: ChuoiSoDo, t: datetime) -> list[ChuoiSoDo]:
    """Các chuỗi để xét, mới trước cũ sau: cả chuỗi (cuối = số đo mới nhất của cảm biến), rồi chuỗi
    cắt ở cuối từng đoạn liên tục trước đó. Chỉ lấy chuỗi có số đo cuối trong
    noi_tiep_dot_canh_bao_toi_da_giay trước t (giữ mức khi mất đầu dò); [] nếu không còn chuỗi nào."""
    settings = get_settings()
    khoang, giu = settings.khoang_cach_mau_toi_da_giay, settings.noi_tiep_dot_canh_bao_toi_da_giay
    cac_doan: list[ChuoiSoDo] = []
    cuoi = len(chuoi)
    while cuoi > 0 and (t - chuoi[cuoi - 1][0]).total_seconds() <= giu:
        cac_doan.append(chuoi[:cuoi])
        dau = cuoi - 1  # lùi về đầu đoạn liên tục chứa chuoi[cuoi - 1]
        while dau > 0 and (chuoi[dau][0] - chuoi[dau - 1][0]).total_seconds() <= khoang:
            dau -= 1
        cuoi = dau
    return cac_doan


def _cua_so(cac_doan: list[ChuoiSoDo], so_luong: int) -> tuple[ChuoiSoDo | None, bool]:
    """Cửa sổ `so_luong` số đo ở chuỗi mới nhất còn đủ số đo liên tiếp. bool = lấy ở đoạn trước
    (đoạn hiện tại chưa đủ: đầu dò vừa có lại sau khi mất)."""
    for i, chuoi in enumerate(cac_doan):
        doan = _doan_cuoi(chuoi, so_luong)
        if doan is not None:
            return doan, i > 0
    return None, False


def _dong_t1(chuoi: ChuoiSoDo, bang: tuple[Dong, ...]) -> Dong | None:
    """T1 + T3 trên một chuỗi (không giữ mức). Trả dòng cao nhất đạt."""
    return _dong_t1_giu_muc([chuoi], bang)[0]


def _dong_t2(chuoi: ChuoiSoDo, cot: str, bang: tuple[Dong, ...]) -> Dong | None:
    """T2 + T3 trên một chuỗi (không giữ mức). Trả dòng cao nhất đạt. Script hiệu chỉnh T2 gọi hàm này."""
    return _dong_t2_giu_muc([chuoi], cot, bang)[0]


def _dong_t1_giu_muc(cac_doan: list[ChuoiSoDo], bang: tuple[Dong, ...]) -> tuple[Dong | None, bool]:
    """T1 + T3: T3 + 4 số đo gần nhất, bỏ 2 nhỏ nhất và 2 lớn nhất, trung bình cộng T3 số còn
    lại >= cận dưới T1. Trả (dòng cao nhất đạt, dòng đó lấy ở đoạn trước)."""
    dat, tu_doan_truoc = None, False
    for dong in bang:
        doan, doan_truoc = _cua_so(cac_doan, so_do_t1(dong.giay))
        if doan is None:
            continue
        con_lai = _bo_hai_dau([v for _, v in doan])
        if fsum(con_lai) / len(con_lai) >= dong.nguong:
            dat, tu_doan_truoc = dong, doan_truoc
    return dat, tu_doan_truoc


def _tham_chieu_t2(gia_tri: list[float], n: int) -> float:
    """Số tham chiếu của T2: trung vị 5 số đo quanh mốc cách T3 = n giây trước số mới nhất (số đo thứ
    n + 1 tính từ cuối, cùng 2 số trước và 2 số sau nó). Cửa sổ T3 + 4 số đo luôn chứa đủ 5 số này."""
    giua = len(gia_tri) - (n + 1)
    return sorted(gia_tri[giua - SO_BO_MOI_DAU : giua + SO_BO_MOI_DAU + 1])[SO_BO_MOI_DAU]


def _dong_t2_giu_muc(cac_doan: list[ChuoiSoDo], cot: str, bang: tuple[Dong, ...]) -> tuple[Dong | None, bool]:
    """T2 + T3: lấy T3 + 4 số đo gần nhất, bỏ 2 số nhỏ nhất và 2 số lớn nhất, hiệu = trung bình cộng T3
    số còn lại trừ số tham chiếu (_tham_chieu_t2: trung vị 5 số quanh mốc cách T3 giây). Hiệu >= ngưỡng
    a × nhiễu đỉnh + b × tốc độ căn cứ thì đạt dòng. Trả (dòng cao nhất đạt, dòng đó lấy ở đoạn trước)."""
    dat, tu_doan_truoc = None, False
    for dong, nguong in zip(bang, nguong_hieu_speed(cot), strict=True):
        n = int(dong.giay)
        doan, doan_truoc = _cua_so(cac_doan, so_do_t2(dong.giay))
        if doan is None:
            continue
        gia_tri = [v for _, v in doan]
        con_lai = _bo_hai_dau(gia_tri)
        hieu = sum(con_lai) / len(con_lai) - _tham_chieu_t2(gia_tri, n)
        if hieu >= nguong:
            dat, tu_doan_truoc = dong, doan_truoc
    return dat, tu_doan_truoc


def toc_do_tang(so_do: list[tuple[datetime, dict[str, float | None]]], cot: str) -> float | None:
    """Độ dốc (đơn vị/giây, làm tròn 4 chữ số) của cua_so_t2_giay số đo cuối của cảm biến `cot`, như
    t2_tung_cam_bien. `so_do`: số đo của một vị trí trong 6 mảng (sensor_data_second.so_do_vi_tri).
    Chỉ để hiển thị / gửi AI tư vấn, không dùng xét mức. None nếu chưa đủ số đo liên tiếp."""
    toc_do = _do_doc(_chuoi(so_do, cot), int(get_settings().cua_so_t2_giay))
    return None if toc_do is None else round(toc_do, 4)


def _do_doc(chuoi: ChuoiSoDo, so_luong: int) -> float | None:
    """Độ dốc hồi quy tuyến tính (đơn vị/giây) của `so_luong` số đo cuối, theo timestamp; chỉ để
    hiển thị (t2_tung_cam_bien), không dùng xét mức. None nếu chưa đủ số đo liên tiếp."""
    doan = _doan_cuoi(chuoi, so_luong)
    if doan is None or so_luong < 2:
        return None
    t0 = doan[0][0]
    xs = [(t - t0).total_seconds() for t, _ in doan]
    x_tb = sum(xs) / so_luong
    y_tb = sum(v for _, v in doan) / so_luong
    mau = sum((x - x_tb) ** 2 for x in xs)
    if mau == 0:
        return None
    return sum((x - x_tb) * (v - y_tb) for x, (_, v) in zip(xs, doan, strict=True)) / mau


def _tinh(can_ho: str, t: datetime) -> KetQuaRule:
    so_do = _so_do_vi_tri(can_ho, t)
    settings = get_settings()
    cua_so_hien_thi = int(settings.cua_so_t2_giay)
    muc_threshold: dict[str, int] = {}
    muc_speed: dict[str, int] = {}
    du_du_lieu: dict[str, bool] = {}
    t2_cam_bien: dict[str, float] = {}
    ly_do: list[str] = []
    chi_tiet: dict[str, float] = {}
    cam_bien_giu_muc: list[str] = []
    thieu: dict[str, bool] = {}
    dong_theo_cot: dict[str, tuple] = {}
    chuoi_theo_cot: dict[str, ChuoiSoDo] = {}
    for cot in CAC_COT:
        chuoi = _chuoi(so_do, cot)
        chuoi_theo_cot[cot] = chuoi
        cac_doan = _cac_doan(chuoi, t)
        # Đầu dò đang mất: số đo cuối của cảm biến đã quá khoảng liên tục (vẫn trong thời gian giữ mức).
        mat_dau_do = bool(cac_doan) and (t - chuoi[-1][0]).total_seconds() > settings.khoang_cach_mau_toi_da_giay
        ngan_nhat = min(so_do_t1(BANG_T1[cot][-1].giay), so_do_t2(BANG_T2[cot][-1].giay))
        du_du_lieu[cot] = _cua_so(cac_doan, ngan_nhat)[0] is not None
        if cac_doan and not mat_dau_do:
            toc_do = _do_doc(chuoi, cua_so_hien_thi)  # độ dốc 60 giây, chỉ để hiển thị
            if toc_do is not None:
                t2_cam_bien[cot] = round(toc_do, 4)
        dong_t1, t1_doan_truoc = _dong_t1_giu_muc(cac_doan, BANG_T1[cot])
        dong_t2, t2_doan_truoc = _dong_t2_giu_muc(cac_doan, cot, BANG_T2[cot])
        dong_theo_cot[cot] = (dong_t1, t1_doan_truoc, dong_t2, t2_doan_truoc, mat_dau_do)
        muc_threshold[cot] = int(dong_t1.muc) if dong_t1 else int(MucNguyHiem.AN_TOAN)
        muc_speed[cot] = int(dong_t2.muc) if dong_t2 else int(MucNguyHiem.AN_TOAN)
        thieu[cot] = (not chuoi or mat_dau_do) and dong_t1 is None and dong_t2 is None
        if dong_t1:
            ly_do.append(f"{cot}_t1_{dong_t1.phan_loai}")
        if dong_t2:
            ly_do.append(f"{cot}_t2_{dong_t2.phan_loai}")

    gop = gop_su_co(
        muc_threshold,
        muc_speed,
        thieu_nhiet=thieu[COT_NHIET],
        thieu_khoi=thieu[COT_KHOI],
    )
    muc_cam_bien = gop.muc_tung_cam_bien
    ly_do.extend(gop.ly_do_loai)
    for cot in CAC_COT:
        dong_t1, t1_doan_truoc, dong_t2, t2_doan_truoc, mat_dau_do = dong_theo_cot[cot]
        so_do_moi_xac_nhan = any(
            dong is not None and not doan_truoc
            for dong, doan_truoc in ((dong_t1, t1_doan_truoc), (dong_t2, t2_doan_truoc))
        )
        if mat_dau_do or (muc_cam_bien[cot] >= THAP and not so_do_moi_xac_nhan):
            cam_bien_giu_muc.append(cot)
            if muc_cam_bien[cot] >= THAP:
                ly_do.append(f"{cot}_giu_muc_mat_dau_do")
        if muc_cam_bien[cot] >= THAP and chuoi_theo_cot[cot]:
            chi_tiet[cot] = chuoi_theo_cot[cot][-1][1]

    return KetQuaRule(
        muc_rule=MucNguyHiem(gop.muc_rule),
        ly_do_rule=ly_do,
        chi_tiet_vuot_nguong=chi_tiet,
        muc_tung_cam_bien=muc_cam_bien,
        t2_tung_cam_bien=t2_cam_bien,
        muc_threshold_tung_cam_bien=muc_threshold,
        muc_speed_tung_cam_bien=muc_speed,
        du_du_lieu_tung_cam_bien=du_du_lieu,
        cam_bien_giu_muc=cam_bien_giu_muc,
    )


def trung_binh_gan_nhat(can_ho: str) -> dict[str, float] | None:
    """Trung bình từng cảm biến trong cua_so_t2_giay (60 giây) gần nhất của vị trí, đọc từ 6 mảng.

    Dùng cho độ lạ (docs/detection_architecture.md mục 4.4): so với số đo gộp theo phút.
    None nếu số đo chưa phủ đủ t2_phu_toi_thieu_giay.
    """
    settings = get_settings()
    so_do = _so_do_vi_tri(can_ho, datetime.max.replace(tzinfo=UTC))
    if len(so_do) < 2:
        return None
    tu = so_do[-1][0] - timedelta(seconds=settings.cua_so_t2_giay)
    cua_so = [(t, gia_tri) for t, gia_tri in so_do if t >= tu]
    if (cua_so[-1][0] - cua_so[0][0]).total_seconds() < settings.t2_phu_toi_thieu_giay:
        return None
    trung_binh: dict[str, float] = {}
    for cot in CAC_COT:
        gia_tri = [g[cot] for _, g in cua_so if g[cot] is not None]
        if not gia_tri:
            return None
        trung_binh[cot] = sum(gia_tri) / len(gia_tri)
    return trung_binh


def kiem_tra_rule(row: DuLieuCamBien) -> KetQuaRule:
    """Xét 1 số đo của 1 vị trí theo T1/T2/T3, trả mức của vị trí.

    Số đo phải có sẵn trong 6 mảng song song (xu_ly_dong_cam_bien_realtime thêm trước khi gọi).
    Mẫu trùng thời điểm dùng cache; mẫu cũ (đến trễ) tính tới đúng timestamp đó, không dùng kết quả
    tương lai và không lùi cache mới nhất.
    Mọi bản tin (kể cả An toàn, kể cả đến trễ) có 1 phần tử trong 10 mảng nhãn (mang_nhan.py); cảm
    biến bản tin không có số đo thì nhãn None. Bản tin trùng thời điểm không thêm lần nữa.
    """
    t = _doc_thoi_gian(row.timestamp)
    cam_bien_loi = [cot for cot in CAC_COT if getattr(row, cot) is None]
    with _khoa:
        tt = _trang_thai.setdefault(row.can_ho, _TrangThaiViTri())
        if tt.mau_cuoi is not None:
            if t < tt.mau_cuoi:
                ket_qua = _tinh(row.can_ho, t)
                lay_bo_dem_nhan().them(row.can_ho, t, ket_qua, cam_bien_loi, bo_qua_neu_da_co=True)
                return ket_qua
            if t == tt.mau_cuoi and tt.ket_qua_cuoi is not None:
                return tt.ket_qua_cuoi
        tt.mau_cuoi = t
        tt.ket_qua_cuoi = _tinh(row.can_ho, t)
        lay_bo_dem_nhan().them(row.can_ho, t, tt.ket_qua_cuoi, cam_bien_loi)
        return tt.ket_qua_cuoi
