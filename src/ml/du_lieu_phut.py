"""
src/ml/du_lieu_phut.py
=======================
Đọc số đo GỘP THEO PHÚT của từng vị trí cho học máy (docs/detection_architecture.md mục 4.4):
bảng sensor_data_minute, cộng phần chưa được gộp (bảng sensor_data_second, gộp ngay trong câu
truy vấn cho các phút chưa có trong bảng theo phút). Dùng chung cho huấn luyện
(train_isolation_forest.py) và kiểm tra sức khỏe cảm biến (suc_khoe_cam_bien.py).

Kết quả dạng rộng: mỗi dòng = 1 vị trí × 1 phút (giờ Việt Nam), với mỗi cảm biến 3 cột:
<cột> (trung bình), <cột>__dl (độ lệch chuẩn), <cột>__n (số số đo có giá trị của cảm biến đó).
Phút mà một cảm biến không có số đo nào (đầu dò hỏng cả phút): cột của cảm biến đó NaN, __n = 0,
các cảm biến khác vẫn giữ — sức khỏe cảm biến cần thấy đúng đầu dò nào mất số đo. Huấn luyện cần
đủ 4 cảm biến nên tự bỏ những phút này (train_isolation_forest.lam_sach).
"""

from __future__ import annotations

import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from src.agents.tools.isolation_forest import CAC_COT_CAM_BIEN
from src.config import get_settings
from src.services.sensor_data_second import COT_DB

COT_RA = ["vi_tri", "phut"] + [f"{c}{h}" for c in CAC_COT_CAM_BIEN for h in ("", "__dl", "__n")]

# Cùng thứ tự cột ở 2 nhánh của UNION ALL. Tên cột kết quả là tên schema (giữ chữ hoa trong nhiet_do_C).
_COT_PHUT = ",\n               ".join(
    f'm.{db}_avg::float8 AS "{cot}", m.{db}_std::float8 AS "{cot}__dl", m.{db}_samples::int AS "{cot}__n"'
    for db, cot in COT_DB.items()
)
_COT_GIAY = ",\n               ".join(
    f'avg(d.{db})::float8 AS "{cot}", stddev_samp(d.{db})::float8 AS "{cot}__dl", count(d.{db})::int AS "{cot}__n"'
    for db, cot in COT_DB.items()
)

_CAU_TRUY_VAN = text(f"""
    WITH phut_bang AS (
        SELECT m.apartment_id::text                                     AS vi_tri,
               m.date_created + make_interval(mins => m.minute_created) AS phut,
               {_COT_PHUT}
        FROM   sensor_data_minute AS m
        WHERE  m.date_created + make_interval(mins => m.minute_created)
               >= (now() AT TIME ZONE 'Asia/Ho_Chi_Minh') - CAST(:so_gio AS float8) * INTERVAL '1 hour'
    ),
    phut_giay AS (
        SELECT d.apartment_id::text                                               AS vi_tri,
               date_trunc('minute', d.created_at AT TIME ZONE 'Asia/Ho_Chi_Minh') AS phut,
               {_COT_GIAY}
        FROM   sensor_data_second AS d
        WHERE  d.created_at >= now() - CAST(:so_gio AS float8) * INTERVAL '1 hour'
        GROUP  BY 1, 2
    )
    SELECT * FROM phut_bang
    UNION ALL
    SELECT g.* FROM phut_giay AS g
    WHERE  NOT EXISTS (SELECT 1 FROM phut_bang AS b WHERE b.vi_tri = g.vi_tri AND b.phut = g.phut)
""")


def tao_engine() -> Engine:
    return create_engine(get_settings().sensor_database_url, pool_pre_ping=True, connect_args={"connect_timeout": 15})


def doc_phut(engine: Engine, so_gio: float) -> pd.DataFrame:
    """Số đo gộp theo phút trong so_gio giờ gần nhất, dạng rộng (xem đầu file)."""
    with engine.connect() as conn:
        df = pd.read_sql(_CAU_TRUY_VAN, conn, params={"so_gio": float(so_gio)})
    return chuan_hoa(df)


def chuan_hoa(df: pd.DataFrame) -> pd.DataFrame:
    """Sắp theo vị trí rồi thời gian; giữ phút thiếu một vài cảm biến (cột đó NaN)."""
    if df.empty:
        return pd.DataFrame(columns=COT_RA)
    df = df.dropna(subset=CAC_COT_CAM_BIEN, how="all").copy()
    df["vi_tri"] = df["vi_tri"].astype(str)
    df["phut"] = pd.to_datetime(df["phut"])
    return df.sort_values(["vi_tri", "phut"]).reset_index(drop=True)[COT_RA]
