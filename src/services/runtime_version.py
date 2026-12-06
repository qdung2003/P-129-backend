"""Dấu vân tay mã Python để launcher nhận ra backend đang dùng phiên bản cũ."""

from hashlib import sha256
from pathlib import Path


def dau_van_tay_code() -> str:
    src = Path(__file__).resolve().parents[1]
    digest = sha256()
    for path in sorted(src.rglob("*.py")):
        digest.update(path.relative_to(src).as_posix().encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()[:16]
