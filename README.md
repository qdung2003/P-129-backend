# SentinelIoT Backend

Backend FastAPI độc lập để đưa lên repo `qdung2003/P-129-backend` và deploy trên Render.
Thư mục này là nơi duy nhất chứa mã nguồn backend của dự án. Các công cụ demo,
kiểm thử đầy đủ và eval dùng chung mã nguồn tại đây.

## Cấu trúc

```text
src/                       API, agent, services, ML và SQL
prompts/                   Prompt được backend đọc khi chạy
models/isolation_forest/   5 model cho các vị trí 0–4
requirements.txt           Dependencies Python
Dockerfile                 Image Python 3.12, hỗ trợ PORT của Render
render.yaml                Render Blueprint
.env.example               Cấu hình mẫu, không chứa khóa thật
tests/                     Smoke test chạy độc lập
```

## Chạy local

Chạy lệnh từ thư mục này (không phải thư mục cha):

```bash
python -m venv .venv
```

Kích hoạt môi trường: Windows PowerShell dùng `.venv\Scripts\Activate.ps1`;
Linux/macOS dùng `source .venv/bin/activate`.

```bash
pip install -r requirements.txt
```

Sao chép `.env.example` thành `.env`, sau đó:

```bash
uvicorn src.main:app --reload
```

- Health: http://localhost:8000/health
- Swagger: http://localhost:8000/docs
- Không có API key: agent dùng chế độ offline.
- Không có Supabase key: môi trường development lưu sự cố bằng SQLite local.
- Auth cần Supabase; đọc số đo lưu trên Supabase cần cấu hình `DB_*`.
- MQTT mặc định tắt; bật và cấu hình broker nếu cần nhận số đo trực tiếp.

## Kiểm tra

Chạy từ thư mục backend:

```bash
python -m pytest tests/ -v
```

Smoke test kiểm tra import đúng thư mục, đọc prompt, nạp đủ 5 model và chạy lifespan/API
không cần dịch vụ ngoài. Đây không phải toàn bộ bộ kiểm thử của dự án gốc.

## Đưa sang repo riêng

Đặt **nội dung bên trong thư mục này** ở gốc repo `P-129-backend`, để `Dockerfile`,
`render.yaml`, `requirements.txt` và `src/` nằm ngay ở gốc repo.

Không đưa `.env`, `.venv/`, cache, logs hoặc dữ liệu SQLite lên GitHub.
Giữ `.gitignore` và `.dockerignore` trong repo mới. Không cần sao chép thư mục `.git`
của dự án gốc. Khi dùng cấu trúc này, Root Directory trên Render để trống.

## Deploy Render

1. **New → Blueprint** → chọn repo backend → Render đọc `render.yaml` → Apply.
   Hoặc **New → Web Service**, chọn runtime **Docker**, Dockerfile Path `./Dockerfile`,
   Health Check Path `/health`.
2. Nhập cấu hình ở **Environment**:
   - `CORS_ORIGINS`: origin frontend Vercel, gồm `https://`, không có dấu `/` cuối.
   - `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`: Auth và lưu sự cố.
   - `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`: Session pooler Supabase cho số đo.
     `DB_NAME` mặc định `postgres`.
   - `OPENAI_API_KEY`: nếu dùng tính năng LLM.
   - `CORS_ORIGIN_REGEX`: tùy chọn cho Vercel preview.
   - `MQTT_*`: tùy chọn nếu dùng broker cloud; không dùng `localhost` cho broker ở máy cá nhân.
3. Kiểm tra `https://<service>.onrender.com/health` và `/docs`.

Nếu deploy trực tiếp từ repo cha mà không tách repo, Web Service phải đặt
**Root Directory = `backend`**, Dockerfile Path `./Dockerfile`, Docker Build Context `.`.

Database Supabase phải có schema phù hợp trước khi sử dụng; các file SQL nằm trong `src/sql/`.
Không đặt service-role key hay mật khẩu database trong frontend hoặc file được commit.

## Kết nối frontend Vercel

Đặt biến môi trường Vercel:

```dotenv
VITE_API_URL=https://<service>.onrender.com/api/v1
```

Redeploy frontend sau khi đổi biến. Backend phải có `CORS_ORIGINS` khớp domain frontend.
