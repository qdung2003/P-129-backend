"""Render a snapshot captured when the notification was queued."""
from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import urlsplit

PALETTE = {
    "trung_binh": ("Trung bình", "#915600", "#fff5db"),
    "cao": ("Cao", "#b53b10", "#ffefe7"),
    "khan_cap": ("Khẩn cấp", "#b21d29", "#ffebed"),
}
FIELDS = (
    ("nhiet_do_C", "Nhiệt độ", "°C"),
    ("khoi_ppm", "Khói", "ppm"),
    ("gas_pct_lel", "Gas", "%LEL"),
    ("muc_nuoc_cm", "Mực nước", "cm"),
)


def render(data, url=""):
    event = data["event"]
    overdue = event.startswith("overdue-")
    label, color, bg = PALETTE.get(event, ("Quá hạn duyệt", "#9e263d", "#fcebf0"))
    apt = data["apt"]
    location = "Hành lang chung" if apt == "0" else f"Căn hộ {apt}"
    when = datetime.fromtimestamp(data["stamp"], timezone(timedelta(hours=7))).strftime("%H:%M:%S · %d/%m/%Y")
    admin = data["role"] == "admin"
    audience = "Ban quản lý" if admin else "Cư dân"
    if overdue:
        lead = "Sự cố vẫn chờ quyết định khi hết hạn. Hãy kiểm tra trạng thái mới nhất trước khi xử lý."
    elif not admin:
        lead = "Hệ thống ghi nhận số đo bất thường tại căn hộ của bạn. Xem diễn biến cảm biến và thông báo từ ban quản lý."
    elif event == "trung_binh":
        lead = "Hãy kiểm tra diễn biến cảm biến tại vị trí này. Mức Trung bình chưa yêu cầu phê duyệt."
    else:
        lead = "Hãy đối chiếu bằng chứng và xem đề xuất xử lý trên bảng điều khiển."
    title = f"[SentinelIoT] {label} · {location}"
    details = [("Thời điểm nhắc (VN)" if overdue else "Thời điểm đo (VN)", when),
               ("Mã đợt", data["uid"][:12])]
    if admin and data.get("incident"):
        details.append(("Mã sự cố", f'#{data["incident"]}'))
    for key, name, unit in FIELDS:
        value = data.get("reading", {}).get(key)
        if value is not None:
            details.append((name, f"{value} {unit}"))
    rows = "".join(
        f'<tr><td style="padding:11px 0;border-bottom:1px solid #e1e8eb;color:#536775">{escape(k)}</td>'
        f'<td align="right" style="border-bottom:1px solid #e1e8eb"><b>{escape(v)}</b></td></tr>'
        for k, v in details
    )
    plain = [title, audience, lead, *(f"{k}: {v}" for k, v in details)]
    button = ""
    if url:
        link = urlsplit(url)
        if link.hostname and (link.scheme == "https" or
                              (link.scheme == "http" and link.hostname in ("localhost", "127.0.0.1"))):
            plain.append(url)
            button = f'<p style="margin:30px 0"><a href="{escape(url, quote=True)}" style="background:#09655f;color:white;padding:14px 20px;border-radius:10px;text-decoration:none;font-weight:bold">Mở bảng điều khiển →</a></p>'
    html = f"""<!doctype html><html lang="vi"><meta charset="utf-8">
<body style="background:#edf3f3;margin:0;padding:24px 10px;font:15px/1.55 Arial,sans-serif;color:#112d35">
<div style="max-width:580px;margin:auto;background:#fff;border-radius:18px;overflow:hidden">
<div style="padding:20px 24px;background:#075b56;color:#fff"><b style="font-size:21px">SentinelIoT</b>　·　{audience}</div>
<div style="padding:22px 24px;background:{bg};color:{color}"><b>{label.upper()}</b>
<h1 style="margin:4px 0;font-size:26px;color:#142e35">{escape(location)}</h1></div>
<div style="padding:8px 24px 22px"><p>{lead}</p>
<table role="presentation" width="100%" style="font-size:14px;border-collapse:collapse">{rows}</table>
{button}<small style="color:#536775">Thông báo tự động · Giờ Việt Nam (UTC+7)</small></div></div></body></html>"""
    return title, "\n".join(plain), html
