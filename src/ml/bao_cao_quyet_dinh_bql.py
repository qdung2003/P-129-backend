"""
src/ml/bao_cao_quyet_dinh_bql.py
=================================
Học từ quyết định của BQL (docs/detection_architecture.md mục 4.4): đọc lịch sử sự cố đã
duyệt hoặc từ chối, tính theo từng lý do phát hiện (dòng của bảng T1/T2/T3, ngưỡng tính mạng,
luật 2 cảm biến) tỉ lệ bị từ chối, vị trí và giờ hay bị từ chối, rồi ĐỀ XUẤT dòng nên xem lại.
Báo cáo chỉ để nhóm phát triển đọc; KHÔNG tự sửa bảng ngưỡng.

Cách chạy: python -m src.ml.bao_cao_quyet_dinh_bql [--limit 500] [--toi-thieu 3]
Kết quả: eval/results/bao_cao_quyet_dinh_bql.md
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.agents.tools.isolation_forest import CAC_COT_CAM_BIEN, TEN_CAM_BIEN, gio_vn

DUONG_DAN_BAO_CAO = Path("eval") / "results" / "bao_cao_quyet_dinh_bql.md"
TY_LE_TU_CHOI_DE_XUAT = 0.5


@dataclass
class TongHopLyDo:
    ly_do: str
    so_su_co: int = 0
    duyet: int = 0
    tu_choi: int = 0
    vi_tri_tu_choi: Counter = field(default_factory=Counter)
    gio_tu_choi: Counter = field(default_factory=Counter)
    ly_do_tu_choi: list[str] = field(default_factory=list)

    @property
    def ty_le_tu_choi(self) -> float:
        return self.tu_choi / self.so_su_co if self.so_su_co else 0.0


def mo_ta_ly_do(ly_do: str) -> str:
    """'khoi_ppm_t2_tang_nhanh' -> 'Khói, T2, dòng tang_nhanh'."""
    for cot in CAC_COT_CAM_BIEN:
        for bang in ("t1", "t2"):
            tien_to = f"{cot}_{bang}_"
            if ly_do.startswith(tien_to):
                return f"{TEN_CAM_BIEN[cot].capitalize()}, {bang.upper()}, dòng {ly_do[len(tien_to) :]}"
    return ly_do


def _gio_su_co(su_co: dict[str, Any]) -> int | None:
    for mau in su_co.get("bang_chung") or []:
        if mau.get("thoi_gian"):
            try:
                t = datetime.fromisoformat(str(mau["thoi_gian"]).replace("Z", "+00:00"))
            except ValueError:
                return None
            return int(gio_vn(t if t.tzinfo else t.replace(tzinfo=UTC)))
    return None


def tong_hop(cac_su_co: list[dict[str, Any]]) -> list[TongHopLyDo]:
    """Gom các sự cố ĐÃ có quyết định theo từng lý do phát hiện; một sự cố có nhiều lý do thì
    tính vào mỗi lý do. Sắp theo tỉ lệ từ chối giảm dần."""
    theo_ly_do: dict[str, TongHopLyDo] = {}
    for su_co in cac_su_co:
        quyet_dinh = su_co.get("quyet_dinh")
        if quyet_dinh not in ("approve", "reject"):
            continue
        chuoi = (su_co.get("phan_tich") or {}).get("ly_do_phat_hien") or ""
        cac_ly_do = sorted({p.strip() for p in chuoi.split(";") if p.strip()}) or ["khong_ro_ly_do"]
        gio = _gio_su_co(su_co)
        for ly_do in cac_ly_do:
            th = theo_ly_do.setdefault(ly_do, TongHopLyDo(ly_do))
            th.so_su_co += 1
            if quyet_dinh == "approve":
                th.duyet += 1
                continue
            th.tu_choi += 1
            th.vi_tri_tu_choi[str(su_co.get("can_ho"))] += 1
            if gio is not None:
                th.gio_tu_choi[gio] += 1
            if su_co.get("ly_do_quyet_dinh"):
                th.ly_do_tu_choi.append(str(su_co["ly_do_quyet_dinh"]))
    return sorted(theo_ly_do.values(), key=lambda t: (-t.ty_le_tu_choi, -t.so_su_co, t.ly_do))


def viet_bao_cao(tong: list[TongHopLyDo], so_su_co: int, so_da_quyet: int, toi_thieu: int) -> str:
    dong = [
        "# Học từ quyết định của BQL",
        "",
        f"> Sinh bởi `src/ml/bao_cao_quyet_dinh_bql.py` lúc {datetime.now(UTC):%Y-%m-%d %H:%M} UTC. "
        "Chỉ là đề xuất cho nhóm: không tự sửa bảng ngưỡng (docs/detection_architecture.md mục 4.4).",
        "",
        f"- Đọc {so_su_co} sự cố, {so_da_quyet} sự cố đã có quyết định.",
        "",
        "## Tỉ lệ bị từ chối theo lý do phát hiện",
        "",
        "| Lý do | Sự cố | Duyệt | Từ chối | Tỉ lệ từ chối | Vị trí hay bị từ chối | Giờ hay bị từ chối |",
        "|---|---:|---:|---:|---:|---|---|",
    ]
    for t in tong:
        vi_tri = ", ".join(f"{v} ({n})" for v, n in t.vi_tri_tu_choi.most_common(3)) or "—"
        gio = ", ".join(f"{g} giờ ({n})" for g, n in t.gio_tu_choi.most_common(3)) or "—"
        dong.append(
            f"| {mo_ta_ly_do(t.ly_do)} | {t.so_su_co} | {t.duyet} | {t.tu_choi} | "
            f"{t.ty_le_tu_choi:.0%} | {vi_tri} | {gio} |"
        )
    if not tong:
        dong.append("| (chưa có sự cố nào được quyết định) | 0 | 0 | 0 | — | — | — |")

    de_xuat = [t for t in tong if t.so_su_co >= toi_thieu and t.ty_le_tu_choi >= TY_LE_TU_CHOI_DE_XUAT]
    dong += ["", f"## Đề xuất xem lại (từ {toi_thieu} sự cố, bị từ chối từ {TY_LE_TU_CHOI_DE_XUAT:.0%})", ""]
    if not de_xuat:
        dong.append("Chưa có lý do nào đủ điều kiện.")
    for t in de_xuat:
        mau = "; ".join(f'"{x}"' for x in t.ly_do_tu_choi[:3])
        dong.append(
            f"- **{mo_ta_ly_do(t.ly_do)}**: bị từ chối {t.tu_choi}/{t.so_su_co} lần. "
            "Cân nhắc tăng thời gian chờ T3 hoặc nâng cận dưới của dòng này"
            + (f"; lý do BQL ghi: {mau}." if mau else ".")
        )
    return "\n".join(dong) + "\n"


async def chay(limit: int, toi_thieu: int) -> Path:
    from src.services import incident_store

    cac_su_co = await incident_store.list_history(limit=limit)
    tong = tong_hop(cac_su_co)
    so_da_quyet = sum(1 for s in cac_su_co if s.get("quyet_dinh") in ("approve", "reject"))
    DUONG_DAN_BAO_CAO.parent.mkdir(parents=True, exist_ok=True)
    DUONG_DAN_BAO_CAO.write_text(viet_bao_cao(tong, len(cac_su_co), so_da_quyet, toi_thieu), encoding="utf-8")
    return DUONG_DAN_BAO_CAO


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--limit", type=int, default=500, help="Số sự cố gần nhất để đọc (mặc định 500).")
    parser.add_argument("--toi-thieu", type=int, default=3, help="Số sự cố tối thiểu để đề xuất (mặc định 3).")
    args = parser.parse_args()
    print(f"Đã ghi báo cáo: {asyncio.run(chay(args.limit, args.toi_thieu))}")


if __name__ == "__main__":
    main()
