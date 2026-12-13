import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    # Mọi field đều có mặc định: CI/test không có .env vẫn khởi tạo được Settings.
    # Thiếu cấu hình thật thì báo lỗi ở nơi dùng (vd. train_isolation_forest kiểm DB_*).
    model_config = SettingsConfigDict(
        # AI20K_ENV_FILE="" tắt đọc .env (CI eval dùng để không dính key thật).
        env_file=os.getenv("AI20K_ENV_FILE", str(ROOT_DIR / ".env")) or None,
        env_file_encoding="utf-8",
        extra="ignore",
    )
    # Thời hạn BQL duyệt một sự cố: 300 giây; INCIDENT_DEMO_MODE=true rút còn 75 giây để quay video.
    incident_demo_mode: bool = False
    # Đợt cảnh báo của một căn còn nối tiếp khi số đo không bình thường cách nhau tối đa chừng này giây.
    # Ngắt lâu hơn (hoặc sự cố đang chờ trong kho có bằng chứng cuối cũ hơn, lúc vừa khởi động) thì cảnh
    # báo mới mở sự cố mới, không gắn vào sự cố cũ (src/services/incident_pipeline.py).
    noi_tiep_dot_canh_bao_toi_da_giay: int = Field(default=600, ge=10)
    # Bật phân tích bằng chứng bằng LLM (cần OPENAI_API_KEY, chỉ BQL thấy).
    # Tư vấn Bước 4 của graph SC-04 (llm_advisor.py) không dùng cờ này.
    incident_analysis_llm: bool = False
    # latest_telemetry chỉ đọc số đo MQTT trong RAM, không đọc sensor_data_second trên Supabase.
    telemetry_mqtt_only: bool = False

    @property
    def incident_wait_seconds(self) -> int:
        return 75 if self.incident_demo_mode else 300

    # App
    app_name: str = "AI20K Agent"
    app_env: Literal["development", "production", "test"] = "development"
    app_port: int = Field(default=8000, ge=1, le=65535)
    app_host: str = "0.0.0.0"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    cors_origins: str = (
        "http://localhost:3000,http://localhost:5173,http://127.0.0.1:5173,"
        "https://p129-frontend.vercel.app,"
        "https://c5-app-t129.vercel.app"
    )
    # Preview Vercel: p129-frontend-<hash>.vercel.app / c5-app-t129-<hash>.vercel.app
    cors_origin_regex: str = (
        r"^https://(p129-frontend|c5-app-t129)(-[a-z0-9-]+)?\.vercel\.app$"
    )

    # LLM — cascade router: mỗi task type một model
    # (bài học cost-management: không đốt model mạnh cho việc classify).
    # Judge PHẢI khác model generator để tránh self-preference bias
    llm_provider: Literal["openai"] = "openai"
    openai_api_key: str = ""
    openai_max_tokens: int = Field(default=2048, ge=1, le=128000)
    openai_timeout_s: float = Field(default=30.0, ge=1.0, le=300.0)
    openai_max_retries: int = Field(default=2, ge=0, le=10)
    model_name: str = "gpt-4o"  # legacy alias cho model_generate
    model_classify: str = "gpt-6-luna"  # cheap: classify / route / quyết định tool / tư vấn Bước 4
    model_generate: str = "gpt-4o"  # strong: sinh câu trả lời cuối
    model_judge: str = "gpt-4o-mini"  # judge: khác model_generate mặc định
    llm_temperature: float = Field(default=0.7, ge=0.0, le=2.0)

    # Agent loop — escape hatch chống loop vô hạn
    agent_max_iterations: int = Field(default=8, ge=1, le=50)

    # IoT — phát hiện bất thường T1/T2/T3 (src/agents/tools/rule_threshold.py).
    # Bảng ngưỡng T1, T2 và thời gian T3 là bảng cố định trong rule_threshold.py
    # (docs/detection_architecture.md mục 3); ở đây chỉ các tham số dùng chung.
    # Tốc độ tăng hiển thị (t2_tung_cam_bien) và trung bình cho độ lạ tính trên cửa sổ này.
    cua_so_t2_giay: float = Field(default=60.0, gt=0, allow_inf_nan=False)
    # Trung bình cho độ lạ chỉ tính khi số đo phủ ít nhất chừng này giây.
    t2_phu_toi_thieu_giay: float = Field(default=30.0, gt=0, allow_inf_nan=False)
    # Hai số đo cách nhau quá chừng này giây thì coi như mất liên tục: đoạn T3 số đo chứa chỗ đứt
    # không được dùng cho T1/T2.
    khoang_cach_mau_toi_da_giay: float = Field(default=5.0, gt=0, allow_inf_nan=False)

    # Model theo căn hộ — đường dẫn mặc định thuộc worktree hiện tại.
    model_dir: Path = Path(__file__).resolve().parents[1] / "models" / "isolation_forest"

    # Database
    # database_url: str

    # Supabase - Sensor Database
    supabase_url: str = ""
    supabase_key: str = ""
    # Đăng nhập bằng username (src/api/auth.py) + ghi sự cố (src/services/incident_store.py)
    # — chỉ backend dùng, KHÔNG đặt vào VITE_*.
    supabase_service_role_key: str = ""
    # Development: FORCE_LOCAL_INCIDENT_DB=true (hoặc thiếu mọi khóa Supabase) → sự cố lưu SQLite local
    # (incident_store._local_path). Đăng nhập vẫn cần supabase_service_role_key (khóa ký token phiên,
    # api/auth.py), nên dùng qua giao diện thì bật FORCE_LOCAL_INCIDENT_DB và giữ key; thiếu key chỉ còn
    # dùng được trong test và script.
    local_incident_db: str = "data/incidents.sqlite3"
    force_local_incident_db: bool = False
    db_host: str = ""
    db_port: int = Field(default=5432, ge=1, le=65535)
    db_name: str = "postgres"
    db_user: str = "postgres"
    db_password: str = ""

    @property
    def sensor_database_url(self) -> str:
        """Connection URL (biến DB_*) cho các bảng cảm biến: sensor, sensor_data_second, sensor_data_minute."""
        sslmode = "prefer" if self.db_host in {"localhost", "127.0.0.1", "::1"} else "require"
        return (
            f"postgresql+psycopg2://{self.db_user}:{self.db_password}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}?sslmode={sslmode}"
        )

    # Học máy để hiểu dữ liệu (docs/detection_architecture.md mục 4.4): học trên số đo gộp theo
    # phút của so_ngay_ho_so ngày gần nhất; vị trí có ít hơn so_phut_toi_thieu_train phút thì bỏ qua.
    so_ngay_ho_so: int = Field(default=7, ge=1, le=62)
    so_phut_toi_thieu_train: int = Field(
        default=1440,
        ge=60,
        description="Dưới ngưỡng này (mặc định 1 ngày) chưa đủ mọi giờ trong ngày để có hồ sơ",
    )
    isolation_forest_n_estimators: int = 100
    isolation_forest_random_state: int = 123

    # Ngưỡng lọc dữ liệu lỗi sensor
    gioi_han_nhiet_do: tuple[float, float] = (0.0, 150.0)
    gioi_han_khoi: tuple[float, float] = (0.0, 1_000.0)
    # Gas và nước có nền sát 0 nên đầu dò đọc âm nhẹ khi lệch điểm 0 (nhiễu đo src/ml/nhieu_cam_bien.py:
    # gas σ 0.5 %LEL, nước σ 0.1 cm). Cho phép tới -10σ; âm hơn mới coi là lỗi phần cứng.
    gioi_han_gas: tuple[float, float] = (-5.0, 100.0)
    gioi_han_muc_nuoc: tuple[float, float] = (-1.0, 200.0)

    # Vector Store
    chroma_persist_dir: str = "./data/chroma"

    # Mô phỏng cảm biến realtime trong process backend (không cần MQTT/EMQX).
    # Tắt trong test (APP_ENV=test) hoặc SENSOR_SIMULATOR_ENABLED=false.
    sensor_simulator_enabled: bool = True

    # MQTT Broker — mặc định TẮT. Không dùng EMQX Cloud; số đo demo đi qua mô phỏng backend.
    mqtt_enabled: bool = False
    mqtt_broker_host: str = "localhost"
    mqtt_broker_port: int = Field(default=1883, ge=1, le=65535)
    mqtt_client_id: str = "sentineliot-backend"
    # Broker cloud (vd. EMQX Cloud, cổng 8883): cần TLS + tài khoản; broker local để trống/false
    mqtt_username: str = ""
    mqtt_password: str = ""
    mqtt_tls: bool = False
    # khớp topic building/<vị trí>/sensors: 0 = hành lang chung, 1-4 = căn hộ
    mqtt_topic_subscribe: str = "building/+/sensors"
    mqtt_topic_alert_prefix: str = "building"  # cảnh báo gửi tới building/<căn hộ>/alerts

    @property
    def cors_origin_list(self) -> list[str]:
        """Tách CORS_ORIGINS theo dấu phẩy, bỏ khoảng trắng và phần tử rỗng."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def supabase_admin_key(self) -> str:
        """Key dùng cho backend: ưu tiên service role, fallback SUPABASE_KEY."""
        return (self.supabase_service_role_key or self.supabase_key).strip()


@lru_cache
def get_settings() -> Settings:
    return Settings()


_BIEN_BAT_TRACING = (
    "LANGSMITH_TRACING_V2",
    "LANGCHAIN_TRACING_V2",
    "LANGSMITH_TRACING",
    "LANGCHAIN_TRACING",
)


def tat_langsmith_neu_thieu_key() -> bool:
    """Tắt LangSmith tracing khi bật tracing mà chưa có API key thật.

    .env chép từ .env.example có LANGCHAIN_TRACING_V2=true kèm key mẫu "your-...";
    LangSmith trả 403 cho mỗi lần gửi trace và in lỗi liên tục. Trả về True nếu đã tắt.
    """
    dang_bat = any(os.environ.get(ten, "").strip().lower() == "true" for ten in _BIEN_BAT_TRACING)
    if not dang_bat:
        return False
    key = (os.environ.get("LANGSMITH_API_KEY") or os.environ.get("LANGCHAIN_API_KEY") or "").strip()
    if key and not key.startswith("your-"):
        return False
    for ten in _BIEN_BAT_TRACING:
        os.environ[ten] = "false"
    try:  # langsmith cache giá trị biến môi trường đã đọc
        from langsmith import utils as ls_utils

        ls_utils.get_env_var.cache_clear()
    except ImportError:
        pass
    print("[LangSmith] Chưa có LANGSMITH_API_KEY/LANGCHAIN_API_KEY thật trong .env → tắt tracing.")
    return True
