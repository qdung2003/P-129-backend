"""Kiểm tra tài khoản DB của chatbot có đúng nguyên tắc "chỉ SELECT trên 2 bảng cảm biến" không.

Chạy từ thư mục backend (có .env):
    python scripts/chatbot_check_db.py
Mã thoát: 0 = đạt chuẩn, 1 = có quyền dư (cần chạy src/sql/chatbot_readonly.sql), 2 = không kết nối được.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.chatbot import repository  # noqa: E402
from src.chatbot.settings import get_chatbot_settings  # noqa: E402
from src.config import get_settings  # noqa: E402


def main() -> int:
    cfg, base = get_chatbot_settings(), get_settings()
    user_cau_hinh = cfg.chatbot_db_user or base.db_user
    print(f"Máy chủ DB : {base.db_host}:{base.db_port}/{base.db_name}")
    print(f"Tài khoản  : {user_cau_hinh}  ({'CHATBOT_DB_USER' if cfg.chatbot_db_user else 'DB_USER dùng chung - chưa đặt CHATBOT_DB_USER'})")
    try:
        kq = repository.kiem_tra_quyen()
    except Exception as exc:
        print(f"\n[LỖI] Không kết nối / truy vấn được: {repository_loi(exc)}")
        return 2

    print(f"\nĐăng nhập thật là : {kq['user']}")
    print(f"Superuser         : {'CÓ  <- quá quyền' if kq['la_superuser'] else 'không'}")
    print(f"Bỏ qua RLS        : {'CÓ  <- quá quyền' if kq['bypass_rls'] else 'không'}")
    print(f"Bảng đọc được     : {', '.join(kq['doc_duoc']) or '(không có)'}")
    print(f"Bảng GHI được     : {', '.join(kq['ghi_duoc']) or '(không có)'}")
    if kq["doc_thua"]:
        print(f"Đọc thừa (ngoài 2 bảng): {', '.join(kq['doc_thua'])}")
    if kq["thieu_bang"]:
        print(f"Thiếu quyền đọc 2 bảng : {', '.join(kq['thieu_bang'])}  <- chatbot sẽ không hỏi được dữ liệu")

    if kq["dat_chuan"]:
        print("\n[ĐẠT] Tài khoản chỉ có SELECT trên đúng 2 bảng sensor_data_second và sensor_data_minute.")
        return 0
    print("\n[CHƯA ĐẠT] Tài khoản có quyền dư. Quyền chỉ-đọc hiện chỉ được ép bằng code của chatbot.")
    print("Cách sửa: chạy backend/src/sql/chatbot_readonly.sql trên Supabase (SQL Editor), đặt mật khẩu cho chatbot_ro,")
    print("rồi thêm CHATBOT_DB_USER và CHATBOT_DB_PASSWORD vào .env và chạy lại script này.")
    return 1


def repository_loi(exc: BaseException) -> str:
    from src.chatbot.tools import repo_mo_ta_loi

    return repo_mo_ta_loi(exc)


if __name__ == "__main__":
    sys.exit(main())
