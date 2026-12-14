"""Công cụ (function calling) mà LLM được phép gọi. Chỉ 4 công cụ, tất cả chỉ ĐỌC.

LLM KHÔNG viết SQL. Mỗi công cụ ánh xạ tới một hàm tham số hoá trong repository.py.
Danh tính người hỏi (vai trò, căn hộ) được ràng buộc vào ToolRunner khi tạo, lấy từ token đã kiểm
chữ ký - không phải tham số do LLM truyền - nên LLM không thể nâng quyền.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import date, datetime, timedelta
from typing import Any

from src.chatbot import audit, live
from src.chatbot import repository as repo
from src.chatbot.policy import LoiDauVaoError, SaiQuyenError, phan_quyen_vi_tri
from src.chatbot.repository import GIO_VN
from src.chatbot.settings import get_chatbot_settings

log = logging.getLogger("ai20k.chatbot")

_THAM_SO_VI_TRI = {
    "type": "string",
    "description": (
        "Vị trí: '0' = hành lang chung, '1'-'4' = căn hộ. Cư dân KHÔNG truyền tham số này. "
        "BQL bỏ trống để lấy cả 5 vị trí (chỉ dùng được với bucket='summary')."
    ),
}

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_latest_reading",
            "description": (
                "Số đo MỚI NHẤT cùng nguồn với Tổng quan (ưu tiên RAM, thiếu vị trí mới đọc bản lưu). "
                "Kèm thời điểm và nguon ('truc_tiep' | 'da_luu'). "
                "Vị trí quá cũ không trả giá trị cảm biến. "
                "Dùng cho câu hỏi 'hiện tại', 'bây giờ', 'mới nhất'."
            ),
            "parameters": {"type": "object", "properties": {"location": _THAM_SO_VI_TRI}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_recent_data",
            "description": (
                "Số đo chi tiết trong khoảng thời gian GẦN (từ 00:00 hôm qua đến nay), tối đa 72 giờ. "
                "bucket: 'summary' = min/max/trung bình + thời điểm cao nhất cả khoảng; 'minute'|'hour'|'day' = "
                "thống kê theo từng mốc; 'raw' = từng bản tin (tối đa vài trăm, mới nhất trước). "
                "start/end là giờ Việt Nam, dạng 'YYYY-MM-DD' hoặc 'YYYY-MM-DD HH:MM'. end bỏ trống = bây giờ; "
                "end chỉ có ngày thì tính đến hết ngày đó."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "location": _THAM_SO_VI_TRI,
                    "start": {"type": "string", "description": "Bắt đầu (bao gồm)."},
                    "end": {"type": "string", "description": "Kết thúc. Bỏ trống = bây giờ."},
                    "bucket": {"type": "string", "enum": sorted(repo.BUCKET_GIAY)},
                },
                "required": ["start", "bucket"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_history",
            "description": (
                "Lịch sử số đo tổng hợp theo phút cho các NGÀY ĐÃ QUA (không có hôm nay), tối đa 62 ngày. "
                "bucket: 'summary' = min/max/trung bình + thời điểm cao nhất cả khoảng; 'day' = từng ngày; "
                "'hour' = từng giờ. start_date/end_date dạng 'YYYY-MM-DD', gồm cả hai ngày."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "location": _THAM_SO_VI_TRI,
                    "start_date": {"type": "string"},
                    "end_date": {"type": "string"},
                    "bucket": {"type": "string", "enum": sorted(repo.BUCKET_PHUT)},
                },
                "required": ["start_date", "end_date", "bucket"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_data_coverage",
            "description": "Khoảng thời gian dữ liệu hiện có (từ - đến) của từng vị trí, ở cả dữ liệu chi tiết và dữ liệu tổng hợp.",
            "parameters": {"type": "object", "properties": {"location": _THAM_SO_VI_TRI}, "required": []},
        },
    },
]


# --------------------------------------------------------------------------------------
# Phân tích tham số thời gian
# --------------------------------------------------------------------------------------
def _parse(raw: Any, ten: str) -> tuple[datetime, bool]:
    """-> (thời điểm có múi giờ, chỉ_có_ngày). Không có múi giờ = giờ Việt Nam."""
    s = str(raw or "").strip()
    if not s:
        raise LoiDauVaoError(f"thiếu {ten}")
    chi_ngay = len(s) == 10
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        raise LoiDauVaoError(f"{ten} không đúng định dạng YYYY-MM-DD hoặc YYYY-MM-DD HH:MM") from None
    if d.tzinfo is None:
        d = d.replace(tzinfo=GIO_VN)
    return d, chi_ngay


def _ngay(raw: Any, ten: str) -> date:
    d, _ = _parse(raw, ten)
    return d.astimezone(GIO_VN).date()


def bay_gio() -> datetime:
    return datetime.now(GIO_VN)


def _json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str, separators=(",", ":"))


class ToolRunner:
    """Chạy công cụ thay mặt MỘT người dùng đã xác thực."""

    def __init__(self, role: str, apartment: str | None):
        self.role = role
        self.apartment = apartment
        self.tools_used: list[str] = []
        self.tool_calls_audit: list[dict[str, Any]] = []  # tên + tham số đã rút gọn, cho audit
        self.tool_outputs: list[str] = []  # JSON đã trả cho LLM: nguồn căn cứ để đối chiếu số liệu
        self.data_as_of: str | None = None  # bản ghi mới nhất mà công cụ đã trả (giờ VN)
        self.latest_as_of: str | None = None  # thời điểm cũ nhất của get_latest_reading / mốc live: không để căn mới che căn cũ
        self.latest_nguon: str = "da_luu"

    def _ids(self, args: dict[str, Any]) -> list[int]:
        return phan_quyen_vi_tri(self.role, self.apartment, args.get("location"))

    def _cap_nhat_latest(self, moment: str | None, nguon: str) -> None:
        if moment and (self.latest_as_of is None or moment < self.latest_as_of):
            self.latest_as_of, self.latest_nguon = moment, nguon

    def _ghi_nho_moi_nhat(self, moment: str | None) -> None:
        if moment and (self.data_as_of is None or moment > self.data_as_of):
            self.data_as_of = moment

    # ---- từng công cụ (đồng bộ; được chạy trong thread) ----
    def _latest(self, args: dict[str, Any]) -> dict[str, Any]:
        rows = live.doc_moi_nhat_dong_bo(self._ids(args))  # cùng nguồn và thứ tự ưu tiên với trang Tổng quan
        result = []
        now = bay_gio()
        max_age = timedelta(minutes=get_chatbot_settings().chatbot_stale_minutes)
        for row in rows:
            luc = row.get("ghi_nhan_luc")
            self._ghi_nho_moi_nhat(luc)
            self._cap_nhat_latest(luc, row.get("nguon", "da_luu"))
            if row.get("co_du_lieu"):
                try:
                    moment = datetime.strptime(luc or "", "%Y-%m-%d %H:%M:%S").replace(tzinfo=repo.GIO_VN)
                    fresh = timedelta(0) <= now - moment <= max_age
                except ValueError:
                    fresh = False
                if not fresh:
                    # Không để LLM (hay grounding) dùng số cũ như số hiện tại, kể cả chỉ một căn bị cũ.
                    row = {key: row[key] for key in ("vi_tri", "ten_vi_tri", "ghi_nhan_luc", "nguon") if key in row}
                    row.update(
                        co_du_lieu=False,
                        ghi_chu="Chưa có số đo đủ mới. Xem trang Tổng quan; không suy ra trạng thái hiện tại từ số đo cũ.",
                    )
            result.append(row)
        return {"ket_qua": result}

    def _recent(self, args: dict[str, Any]) -> dict[str, Any]:
        cfg = get_chatbot_settings()
        bucket = str(args.get("bucket") or "").strip().lower()
        if bucket not in repo.BUCKET_GIAY:
            raise LoiDauVaoError(f"bucket phải là một trong {sorted(repo.BUCKET_GIAY)}")
        ids = self._ids(args)
        if len(ids) > 1 and bucket != "summary":
            raise LoiDauVaoError("cần chỉ định một vị trí (0-4) khi bucket khác 'summary'")

        start, _ = _parse(args.get("start"), "start")
        if args.get("end"):
            end, chi_ngay = _parse(args["end"], "end")
            if chi_ngay:
                end += timedelta(days=1)
        else:
            end = bay_gio()
        if end <= start:
            raise LoiDauVaoError("end phải sau start")
        if end - start > timedelta(hours=cfg.chatbot_max_window_hours):
            raise LoiDauVaoError(
                f"khoảng thời gian tối đa {cfg.chatbot_max_window_hours} giờ; "
                "khoảng dài hơn hãy dùng get_history cho các ngày đã qua"
            )
        ket_qua = [
            repo.doc_khoang_giay(i, start, end, bucket, cfg.chatbot_row_limit) for i in ids
        ]
        if end >= bay_gio() - timedelta(minutes=2):
            # Khoảng hỏi kéo tới "bây giờ": mốc live/DB mới nhất (cùng nguồn Tổng quan), không nhầm RAM với bản lưu.
            for kq, r in zip(ket_qua, live.doc_moi_nhat_dong_bo(ids)):
                luu = r.get("ghi_nhan_luc")
                kq["da_luu_den"] = luu
                kq["nguon_moi_nhat"] = r.get("nguon", "da_luu")
                self._ghi_nho_moi_nhat(luu)
                self._cap_nhat_latest(luu, r.get("nguon", "da_luu"))
        return {
            "khoang": {"tu": start.astimezone(GIO_VN).strftime("%Y-%m-%d %H:%M"),
                       "den": end.astimezone(GIO_VN).strftime("%Y-%m-%d %H:%M")},
            "ket_qua": ket_qua,
        }

    def _history(self, args: dict[str, Any]) -> dict[str, Any]:
        cfg = get_chatbot_settings()
        bucket = str(args.get("bucket") or "").strip().lower()
        if bucket not in repo.BUCKET_PHUT:
            raise LoiDauVaoError(f"bucket phải là một trong {sorted(repo.BUCKET_PHUT)}")
        ids = self._ids(args)
        if len(ids) > 1 and bucket != "summary":
            raise LoiDauVaoError("cần chỉ định một vị trí (0-4) khi bucket khác 'summary'")
        d1, d2 = _ngay(args.get("start_date"), "start_date"), _ngay(args.get("end_date"), "end_date")
        if d2 < d1:
            raise LoiDauVaoError("end_date phải từ start_date trở đi")
        if (d2 - d1).days + 1 > cfg.chatbot_max_history_days:
            raise LoiDauVaoError(f"khoảng tối đa {cfg.chatbot_max_history_days} ngày")
        ket_qua = [repo.doc_khoang_phut(i, d1, d2, bucket, cfg.chatbot_row_limit) for i in ids]
        return {"khoang": {"tu_ngay": d1.isoformat(), "den_ngay": d2.isoformat()}, "ket_qua": ket_qua}

    def _coverage(self, args: dict[str, Any]) -> dict[str, Any]:
        ids = self._ids(args)
        rows = repo.doc_pham_vi(ids)
        truc_tiep = live.moi_nhat_truc_tiep(ids)
        for r in rows:
            r["so_do_truc_tiep_moi_nhat"] = truc_tiep.get(int(r["vi_tri"]))  # như Tổng quan; None = chưa nhận số đo trực tiếp
            self._ghi_nho_moi_nhat(r["du_lieu_theo_giay"]["den"])
            self._ghi_nho_moi_nhat(r["so_do_truc_tiep_moi_nhat"])
        return {"bay_gio": bay_gio().strftime("%Y-%m-%d %H:%M:%S"), "ket_qua": rows}

    _HAM = {
        "get_latest_reading": "_latest",
        "get_recent_data": "_recent",
        "get_history": "_history",
        "get_data_coverage": "_coverage",
    }

    async def run(self, name: str, args: dict[str, Any]) -> str:
        """Chạy một công cụ, trả JSON cho LLM.

        SaiQuyenError KHÔNG bị bắt ở đây: nó nổi lên cho service để trả mẫu từ chối cố định.
        LoiDauVaoError -> JSON {"loi": ...} để LLM hỏi lại người dùng. Lỗi DB -> JSON lỗi chung (không lộ chi tiết).
        """
        ham = self._HAM.get(name)
        if ham is None:
            return _json({"loi": "công cụ không tồn tại"})
        self.tools_used.append(name)
        self.tool_calls_audit.append({"tool": name, **audit.rut_gon_tham_so(args if isinstance(args, dict) else {})})
        try:
            ket_qua = await asyncio.to_thread(getattr(self, ham), args if isinstance(args, dict) else {})
        except SaiQuyenError:
            raise  # service trả mẫu từ chối cố định; tuyệt đối không để rơi vào except Exception bên dưới
        except LoiDauVaoError as exc:
            noi_dung = _json({"loi": str(exc)})
            self.tool_outputs.append(noi_dung)
            return noi_dung
        except (RuntimeError, ValueError) as exc:  # kiem_tra_sql chặn / bucket sai: lỗi lập trình, không nên xảy ra
            log.error("chatbot tool %s bị chặn: %s", name, exc)
            return _json({"loi": "không truy xuất được dữ liệu"})
        except Exception as exc:  # lỗi DB: log phía server, LLM chỉ nhận thông báo chung
            log.error("chatbot tool %s lỗi DB: %s", name, repo_mo_ta_loi(exc))
            return _json({"loi": "cơ sở dữ liệu tạm thời không truy xuất được"})
        noi_dung = _json(ket_qua)
        self.tool_outputs.append(noi_dung)
        return noi_dung


def repo_mo_ta_loi(exc: BaseException) -> str:
    dong = str(getattr(exc, "orig", exc)).splitlines()
    return f"{type(exc).__name__}: {dong[0][:200]}" if dong else type(exc).__name__
