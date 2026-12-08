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
- Không có API key: agent dùng chế độ offline, chỉ tính toán và tra cứu tài liệu cục bộ;
  câu trả lời ghi rõ `[Offline — không gọi LLM]`, không tự chạy tool rủi ro.
- Tra cứu đọc tài liệu Markdown trong `knowledge/`, không cần vector database.
  `mcp_knowledge_lookup` dùng cầu nối JSON-RPC cục bộ, không kết nối server MCP ngoài.
- Tư vấn Bước 4 ở mức Cao/Khẩn cấp gọi LLM khi có API key, không cần `INCIDENT_ANALYSIS_LLM`.
  Phân tích bằng chứng bằng LLM vẫn cần `INCIDENT_ANALYSIS_LLM=true` và API key.
  `/api/v1/status` cho biết chế độ `offline`/`configured` và trạng thái phân tích bằng chứng;
  `configured` chỉ nghĩa là có key, không chứng minh key/model/quota đã được kiểm tra với provider.
- Không có Supabase key: môi trường development lưu sự cố bằng SQLite local.
- Auth cần Supabase; đọc số đo lưu trên Supabase cần cấu hình `DB_*`.
- MQTT mặc định tắt; bật và cấu hình broker nếu cần nhận số đo trực tiếp.
- BQL quyết định duyệt hoặc từ chối hành động đề xuất. Hết thời gian chờ không được coi
  là đồng ý: sự cố vẫn chờ quyết định; worker chỉ đánh dấu quá hạn/nhắc BQL hoặc nâng ưu tiên.

## Học máy chỉ chạy chủ động

- Khởi động backend không nạp model `.joblib`; MQTT và graph mặc định chỉ chạy rule/correlation,
  không dự đoán bằng Isolation Forest. Luồng cảnh báo và xử lý sự cố vẫn hoạt động.
- BQL chạy học máy cho **một yêu cầu** bằng `POST /api/v1/telemetry/mqtt` với token BQL
  và `chay_hoc_may: true` ở cấp ngoài cùng của JSON (không đặt trong `payload`):

  ```json
  {
    "topic": "building/1/sensors",
    "chay_hoc_may": true,
    "tu_dong_tao_su_co": false,
    "payload": {
      "timestamp": "<thời gian hiện tại theo ISO 8601, có múi giờ>",
      "nhiet_do_C": 28.0,
      "khoi_ppm": 2.0,
      "gas_pct_lel": 1.0,
      "muc_nuoc_cm": 0.2
    }
  }
  ```

  Lần chạy chủ động đầu tiên nạp model vào RAM. Model được giữ để dùng lại, nhưng
  **không tự chạy** cho bản tin tiếp theo; thiếu cờ hoặc đặt `false` thì bỏ qua học máy.
  `tu_dong_tao_su_co: false` trong ví dụ để chỉ xem kết quả, không mở sự cố.
- `GET /api/v1/telemetry/models` chỉ xem model đã nạp, không kích hoạt nạp model.
  `POST /api/v1/telemetry/models/reload` chủ động nạp lại vào RAM, **không** bật dự đoán tự động.
- Huấn luyện vẫn là lệnh thủ công `python -m src.ml.train_isolation_forest`;
  backend không tự chạy huấn luyện.

## Kiểm tra

Chạy từ thư mục backend:

```bash
python -m pytest tests/ -v
```

Smoke test kiểm tra import đúng thư mục, đọc prompt, có đủ 5 file model và chạy lifespan/API
không tự nạp model, không cần dịch vụ ngoài. Đây không phải toàn bộ bộ kiểm thử của dự án gốc.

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
