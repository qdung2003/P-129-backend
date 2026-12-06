"""
src/agents/tools/window_buffer.py
====================================
Buffer in-memory giữ 15 mẫu gần nhất của mỗi can_ho, dùng cho Bước 3
(tương quan đa cảm biến theo xu hướng).

VÌ SAO IN-MEMORY (không query lại PostgreSQL/Supabase mỗi lần):
Bước 2 chạy real-time cho mỗi dòng dữ liệu cảm biến mới. Nếu Bước 3
phải SELECT lại 15 dòng gần nhất từ Supabase mỗi lần, sẽ cộng thêm độ
trễ mạng (round-trip tới Supabase) - vi phạm yêu cầu "độ trễ cực thấp
cho sự cố an toàn tính mạng" của SC-04. Agent tự giữ lại 15 mẫu gần
nhất ngay khi xử lý xong, không cần hỏi lại DB.

GIỚI HẠN QUAN TRỌNG CẦN NHÓM BIẾT: buffer này sống trong RAM của tiến
trình agent. Nếu agent restart (deploy lại, crash...), toàn bộ lịch sử
buffer MẤT - Bước 3 sẽ coi như "chưa đủ dữ liệu" cho đến khi đủ 15 mẫu
mới tích lũy lại (xem rule "du_du_lieu_de_phan_tich=False" trong
correlate_sensors.py). Đây là đánh đổi có chủ đích (ưu tiên độ trễ thấp
hơn độ bền), KHÔNG phải lỗi. Nếu nhóm cần buffer bền qua restart, cần
thay bằng Redis hoặc bảng phụ trong Postgres - không nằm trong phạm vi
thiết kế này.
"""

from __future__ import annotations

import threading
from collections import defaultdict, deque

SO_MAU_TOI_DA_TRONG_WINDOW = 15


class WindowBuffer:
    """Singleton giữ deque(maxlen=15) riêng cho mỗi can_ho.
    Thread-safe bằng 1 Lock chung - vì thao tác append/lấy snapshot
    đều rất nhanh (O(1) amortized), 1 lock chung không gây nghẽn đáng
    kể, đơn giản hơn lock riêng từng can_ho."""

    def __init__(self, so_mau_toi_da: int = SO_MAU_TOI_DA_TRONG_WINDOW) -> None:
        self.so_mau_toi_da = so_mau_toi_da
        self._buffers: dict[str, deque] = defaultdict(lambda: deque(maxlen=so_mau_toi_da))
        self._lock = threading.Lock()

    def them_mau(self, can_ho: str, mau: dict) -> None:
        """Thêm 1 mẫu mới vào cuối buffer của can_ho. Nếu buffer đã
        đầy 15 mẫu, mẫu cũ nhất tự động bị đẩy ra (hành vi của deque
        maxlen)."""
        with self._lock:
            self._buffers[can_ho].append(mau)

    def lay_snapshot(self, can_ho: str) -> list[dict]:
        """Trả về BẢN SAO danh sách các mẫu hiện có (cũ nhất trước,
        mới nhất sau cùng), KHÔNG trả về deque gốc - tránh race
        condition nếu node khác đang them_mau() đồng thời trong khi
        node phân tích xu hướng đang đọc."""
        with self._lock:
            return list(self._buffers.get(can_ho, []))

    def so_mau_hien_co(self, can_ho: str) -> int:
        with self._lock:
            return len(self._buffers.get(can_ho, []))

    def xoa_het(self) -> None:
        """Dùng trong test để reset buffer giữa các test case, tránh
        dữ liệu test case trước ảnh hưởng case sau."""
        with self._lock:
            self._buffers.clear()


# Singleton dùng chung cho toàn bộ agent - khởi tạo 1 lần khi module
# được import lần đầu, không tạo lại mỗi lần gọi node.
_window_buffer_toan_cuc = WindowBuffer()


def lay_window_buffer() -> WindowBuffer:
    return _window_buffer_toan_cuc
