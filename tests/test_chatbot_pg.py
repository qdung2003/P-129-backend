"""Kiểm thử chatbot trên PostgreSQL THẬT (LLM vẫn là bản giả có kịch bản).

Chỉ chạy khi CHATBOT_TEST_PG=1 và DB_HOST/DB_USER/DB_PASSWORD/DB_NAME (và tuỳ chọn CHATBOT_DB_USER/
CHATBOT_DB_PASSWORD) trỏ tới một database THỬ NGHIỆM đã nạp schema + dữ liệu mẫu. Không bao giờ trỏ vào
database production. Ví dụ (PowerShell):
    $env:CHATBOT_TEST_PG="1"; $env:AI20K_ENV_FILE=""; $env:DB_HOST="localhost"; ...; pytest tests/test_chatbot_pg.py
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from sqlalchemy import text

pytestmark = pytest.mark.skipif(os.getenv("CHATBOT_TEST_PG") != "1", reason="cần CHATBOT_TEST_PG=1 và DB thử nghiệm")

from src.api.auth import CurrentUser  # noqa: E402
from src.chatbot import live, policy, repository, service  # noqa: E402
from src.models.schemas import DuLieuCamBien  # noqa: E402
from src.services import so_do_gan_nhat  # noqa: E402
from src.chatbot.settings import get_chatbot_settings  # noqa: E402
from src.config import get_settings  # noqa: E402

GIO_VN = repository.GIO_VN


class LlmKichBan:
    def __init__(self, *buoc):
        self.buoc = list(buoc)

    async def ainvoke(self, msgs):
        b = self.buoc.pop(0)
        return b(msgs) if callable(b) else b


def goi(name, args):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": "c1"}])


def lay_tool_json(msgs):
    return json.loads([m for m in msgs if isinstance(m, ToolMessage)][-1].content)


@pytest.fixture(autouse=True)
def cau_hinh(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "openai_api_key", "sk-test-not-real-0000000000")
    c = get_chatbot_settings()
    monkeypatch.setattr(c, "chatbot_check_db_privileges", False)
    monkeypatch.setattr(c, "chatbot_stale_minutes", 10**7)  # dữ liệu mẫu cố định ngày 10/12/2026: tắt cảnh báo dữ liệu cũ
    monkeypatch.setattr(c, "chatbot_audit_file", "")
    so_do_gan_nhat.xoa_het()
    repository.dong_ket_noi()
    yield
    so_do_gan_nhat.xoa_het()
    repository.dong_ket_noi()


async def chay(monkeypatch, user, hoi, *buoc):
    monkeypatch.setattr(service, "_tao_llm", lambda: LlmKichBan(*buoc))
    return await service.tra_loi(user, hoi, [])


BQL = CurrentUser(username="bql", role="admin", apartment=None)
CU_DAN_2 = CurrentUser(username="cd2", role="user", apartment="2")


@pytest.mark.asyncio
async def test_moi_nhat_cua_bql(monkeypatch):
    r = await chay(monkeypatch, BQL, "số đo mới nhất?", goi("get_latest_reading", {}),
                   lambda m: AIMessage(content=f"{len(lay_tool_json(m)['ket_qua'])} vị trí"))
    assert r.answer == "5 vị trí" and r.data_as_of == "2026-12-10 09:00:00"


@pytest.mark.asyncio
async def test_cu_dan_chi_thay_can_minh_tren_db_that(monkeypatch):
    r = await chay(monkeypatch, CU_DAN_2, "nhiệt độ?", goi("get_latest_reading", {}),
                   lambda m: AIMessage(content=",".join(x["vi_tri"] for x in lay_tool_json(m)["ket_qua"])))
    assert r.answer == "2"
    r = await chay(monkeypatch, CU_DAN_2, "căn 3?", goi("get_latest_reading", {"location": "3"}))
    assert r.answer == policy.TEMPLATE_SAI_QUYEN


@pytest.mark.asyncio
async def test_tong_hop_hien_tai_va_lich_su(monkeypatch):
    # đỉnh khói căn 2 ngày 09/12 = 180 ppm lúc 14:00 (dữ liệu mẫu)
    r = await chay(
        monkeypatch, CU_DAN_2, "khói cao nhất hôm qua?",
        goi("get_recent_data", {"start": "2026-12-09", "end": "2026-12-09", "bucket": "summary"}),
        lambda m: AIMessage(content=json.dumps(lay_tool_json(m)["ket_qua"][0]["khoi_ppm"])),
    )
    kq = json.loads(r.answer)
    assert kq["max"] == 180.0 and kq["luc_max"] == "2026-12-09 14:00:00"

    # đỉnh khói căn 1 trong lịch sử = 250 ppm lúc 13:07 ngày 20/11 (dữ liệu mẫu)
    cu_dan_1 = CurrentUser(username="cd1", role="user", apartment="1")
    r = await chay(
        monkeypatch, cu_dan_1, "khói cao nhất tháng 11?",
        goi("get_history", {"start_date": "2026-11-01", "end_date": "2026-11-30", "bucket": "summary"}),
        lambda m: AIMessage(content=json.dumps(lay_tool_json(m)["ket_qua"][0]["khoi_ppm"])),
    )
    kq = json.loads(r.answer)
    assert kq["max"] == 250.0 and kq["luc_max"] == "2026-11-20 13:07"


@pytest.mark.asyncio
async def test_gioi_han_khoang_thoi_gian(monkeypatch):
    r = await chay(monkeypatch, BQL, "x", goi("get_recent_data", {"location": "1", "start": "2026-11-01", "bucket": "hour"}),
                   lambda m: AIMessage(content=lay_tool_json(m)["loi"]))
    assert "72 giờ" in r.answer


def test_phien_that_su_chi_doc_va_chi_thay_2_bang():
    with pytest.raises(Exception, match="read-only"):
        with repository._phien_chi_doc() as c:
            c.execute(text("DELETE FROM sensor_data_second WHERE apartment_id = 99"))
    if get_settings().db_user != "postgres" or os.getenv("CHATBOT_DB_USER"):
        with pytest.raises(Exception, match="permission denied"):
            with repository._phien_chi_doc() as c:
                c.execute(text("SELECT * FROM public.users"))


def test_ket_qua_khong_lo_ten_cot():
    kq = repository.doc_khoang_giay(1, datetime(2026, 12, 9, tzinfo=GIO_VN), datetime(2026, 12, 10, tzinfo=GIO_VN), "summary", 50)
    s = json.dumps(kq, ensure_ascii=False)
    assert "temp_c" not in s and "apartment_id" not in s
    kq = repository.doc_khoang_phut(1, date(2026, 11, 1), date(2026, 11, 2), "day", 50)
    assert "smoke_ppm" not in json.dumps(kq)


def test_kiem_tra_quyen_tai_khoan_db():
    kq = repository.kiem_tra_quyen()
    if os.getenv("CHATBOT_DB_USER"):  # đã tạo chatbot_ro bằng chatbot_readonly.sql
        assert kq["dat_chuan"] is True
        assert sorted(kq["doc_duoc"]) == sorted(repository.ALLOWED_TABLES) and kq["ghi_duoc"] == []
    else:  # đang dùng tài khoản chủ (postgres): phải bị cảnh báo là quyền dư
        assert kq["dat_chuan"] is False and kq["doc_thua"] or kq["ghi_duoc"]


def test_dong_bo_voi_tong_quan_tren_db_that():
    # RAM trống (vd backend vừa khởi động): đọc bản ghi đã lưu trong DB thật, giống Tổng quan
    r = {x["vi_tri"]: x for x in live.doc_moi_nhat_dong_bo([1, 2])}
    assert r["1"]["nguon"] == "da_luu" and r["1"]["ghi_nhan_luc"] == "2026-12-10 09:00:00"
    # có số đo trực tiếp trong RAM: thắng bản ghi DB, và không phải đọc DB cho vị trí đó
    so_do_gan_nhat.them(DuLieuCamBien(timestamp="2026-12-10T05:30:00+00:00", can_ho="1",
                                      nhiet_do_C=28.0, khoi_ppm=3.0, gas_pct_lel=0.2, muc_nuoc_cm=0.0))
    r = {x["vi_tri"]: x for x in live.doc_moi_nhat_dong_bo([1, 2])}
    assert r["1"]["nguon"] == "truc_tiep" and r["1"]["nhiet_do_C"] == 28.0 and r["1"]["ghi_nhan_luc"] == "2026-12-10 12:30:00"
    assert r["2"]["nguon"] == "da_luu"  # vị trí chưa có trong RAM vẫn lấy từ DB


@pytest.mark.asyncio
async def test_cu_dan_thay_so_truc_tiep_cua_can_minh(monkeypatch):
    so_do_gan_nhat.them(DuLieuCamBien(timestamp="2026-12-10T05:30:00+00:00", can_ho="2",
                                      nhiet_do_C=28.0, khoi_ppm=3.0, gas_pct_lel=0.2, muc_nuoc_cm=0.0))
    r = await chay(monkeypatch, CU_DAN_2, "nhiệt độ bây giờ?", goi("get_latest_reading", {}),
                   lambda m: AIMessage(content=f"{lay_tool_json(m)['ket_qua'][0]['nhiet_do_C']}"))
    assert r.answer == "28.0" and r.data_as_of == "2026-12-10 12:30:00"
