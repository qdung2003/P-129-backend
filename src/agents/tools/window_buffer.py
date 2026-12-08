"""
src/agents/tools/window_buffer.py
====================================
Buffer in-memory giữ SO_MAU_TOI_DA_TRONG_WINDOW mẫu gần nhất của mỗi can_ho, kèm nhãn T1/T2 của
từng mẫu (correlate_sensors.py ghi vào). Đây là bằng chứng của sự cố (sensor_detection.py,
incident_pipeline.py): BQL xem lại các số đo đã làm sự cố lên mức.

Cỡ cửa sổ: đủ T3 + 4 số đo của dòng Cao và Khẩn cấp dài nhất trong BANG_T1/BANG_T2 (nước Cao:
60 + 4 = 64), tức đủ mọi số đo mà rule đã xét khi mở hoặc nâng mức sự cố ở nhịp 1 số đo/giây.
Dòng Thấp, Trung bình (tới 300 + 4 số đo) không mở sự cố nên không cần giữ.

VÌ SAO IN-MEMORY (không query lại PostgreSQL/Supabase mỗi lần): mỗi số đo đi qua sensor_graph ngay
khi tới; SELECT lại từ Supabase mỗi lần sẽ cộng thêm độ trễ mạng cho đường cảnh báo an toàn.

GIỚI HẠN: buffer sống trong RAM của tiến trình. Restart (deploy lại, crash...) thì mất, sự cố mở
ngay sau đó có ít mẫu bằng chứng hơn cho tới khi tích lũy lại. Cần bền qua restart thì thay bằng
Redis hoặc bảng phụ trong Postgres.
"""

from __future__ import annotations

import threading
from collections import defaultdict, deque

SO_MAU_TOI_DA_TRONG_WINDOW = 64


class WindowBuffer:
    """Singleton giữ deque(maxlen=SO_MAU_TOI_DA_TRONG_WINDOW) riêng cho mỗi can_ho.
    Thread-safe bằng 1 Lock chung - vì thao tác append/lấy snapshot
    đều rất nhanh (O(1) amortized), 1 lock chung không gây nghẽn đáng
    kể, đơn giản hơn lock riêng từng can_ho."""

    def __init__(self, so_mau_toi_da: int = SO_MAU_TOI_DA_TRONG_WINDOW) -> None:
        self.so_mau_toi_da = so_mau_toi_da
        self._buffers: dict[str, deque] = defaultdict(lambda: deque(maxlen=so_mau_toi_da))
        self._lock = threading.Lock()

    def them_mau(self, can_ho: str, mau: dict) -> None:
        """Thêm 1 mẫu mới vào cuối buffer của can_ho. Buffer đầy thì mẫu cũ nhất tự bị đẩy ra
        (hành vi của deque maxlen)."""
        with self._lock:
            self._buffers[can_ho].append(mau)

    def lay_snapshot(self, can_ho: str) -> list[dict]:
        """Trả về BẢN SAO danh sách các mẫu hiện có (cũ nhất trước,
        mới nhất sau cùng), KHÔNG trả về deque gốc - tránh race
        condition nếu node khác đang them_mau() đồng thời."""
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
