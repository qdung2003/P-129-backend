"""
src/agents/tools/hitl_registry.py
====================================
Sổ theo dõi (registry) các yêu cầu HITL đang chờ người (BQL/Kỹ thuật)
phê duyệt, dùng CHUNG bởi:
- node alert_hitl.py: đăng ký 1 yêu cầu mới khi gọi interrupt()
- scheduler timeout_scheduler.py: quét sổ này mỗi giây, tự động coi
  là "timeout" và đánh thức graph nếu quá han_giay mà chưa ai xử lý
- hàm resume_hitl() (gọi bởi người thật, qua API/CLI khi có): đánh
  dấu đã xử lý TRƯỚC KHI scheduler kịp coi là timeout

VÌ SAO CẦN REGISTRY RIÊNG (không chỉ dựa vào state trong checkpointer):
interrupt() của LangGraph dừng graph tại 1 thread_id cụ thể và CHỜ VÔ
THỜI HẠN - nó không tự biết "đã quá 5 phút chưa". Cần 1 nơi lưu TÁCH
RIÊNG khỏi graph (ở đây: in-memory dict, có thể thay bằng Redis/DB
nếu cần bền qua restart) để scheduler độc lập biết yêu cầu nào đang
chờ và đã chờ bao lâu, RỒI MỚI gọi lại vào đúng thread_id đó.

GIỚI HẠN QUAN TRỌNG (giống window_buffer.py): registry này là
in-memory, mất khi agent restart. Yêu cầu HITL đang chờ lúc restart sẽ
bị MẤT DẤU (graph đó vẫn "treo" chờ interrupt mãi mãi trong
checkpointer, nhưng registry không còn biết để tự timeout nó nữa).
Đây là giới hạn cần nhóm biết khi deploy thật - nếu cần bền qua
restart, phải đổi sang lưu registry ở DB/Redis, không nằm trong phạm
vi thiết kế của lượt này.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime


@dataclass
class MucHITLDangCho:
    id_yeu_cau: str
    thread_id: str
    can_ho: str
    thoi_diem_tao: datetime
    han_giay: int
    da_xu_ly: bool = False
    quyet_dinh: str | None = None  # "approve" | "reject" | "timeout" | None


@dataclass
class HitlRegistry:
    _so: dict[str, MucHITLDangCho] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def dang_ky(self, id_yeu_cau: str, thread_id: str, can_ho: str, han_giay: int) -> MucHITLDangCho:
        muc = MucHITLDangCho(
            id_yeu_cau=id_yeu_cau,
            thread_id=thread_id,
            can_ho=can_ho,
            thoi_diem_tao=datetime.now(UTC),
            han_giay=han_giay,
        )
        with self._lock:
            self._so[id_yeu_cau] = muc
        return muc

    def danh_dau_da_xu_ly(self, id_yeu_cau: str, quyet_dinh: str) -> bool:
        """Người thật (hoặc scheduler) gọi khi đã có quyết định.
        Trả về False nếu id không tồn tại HOẶC đã được xử lý trước đó
        (tránh race: cả người dùng VÀ scheduler cùng cố resume 1 yêu
        cầu tại thời điểm gần hết hạn)."""
        with self._lock:
            muc = self._so.get(id_yeu_cau)
            if muc is None or muc.da_xu_ly:
                return False
            muc.da_xu_ly = True
            muc.quyet_dinh = quyet_dinh
            return True

    def lay_cac_yeu_cau_qua_han(self) -> list[MucHITLDangCho]:
        """Dùng bởi scheduler: trả về các yêu cầu CHƯA xử lý và đã
        quá han_giay tính từ thoi_diem_tao (dùng đồng hồ thật
        datetime.now(), KHÔNG tua nhanh - đúng yêu cầu BTC)."""
        bay_gio = datetime.now(UTC)
        with self._lock:
            return [
                muc
                for muc in self._so.values()
                if not muc.da_xu_ly and (bay_gio - muc.thoi_diem_tao).total_seconds() >= muc.han_giay
            ]

    def lay(self, id_yeu_cau: str) -> MucHITLDangCho | None:
        with self._lock:
            return self._so.get(id_yeu_cau)

    def xoa_het(self) -> None:
        """Dùng trong test để reset registry giữa các test case."""
        with self._lock:
            self._so.clear()


_hitl_registry_toan_cuc = HitlRegistry()


def lay_hitl_registry() -> HitlRegistry:
    return _hitl_registry_toan_cuc
