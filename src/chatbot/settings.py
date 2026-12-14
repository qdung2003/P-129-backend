"""Sensor queries require CHATBOT_DB_USER and CHATBOT_DB_PASSWORD."""


from __future__ import annotations

import os
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from src.config import ROOT_DIR


class ChatbotSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=os.getenv("AI20K_ENV_FILE", str(ROOT_DIR / ".env")) or None,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    chatbot_enabled: bool = True
    chatbot_live_enabled: bool = True  # False = quay về chỉ đọc sensor_data_second (không đồng bộ với Tổng quan)

    # Tài khoản DB riêng cho chatbot (bắt buộc khi truy vấn). Host/port/tên DB lấy từ DB_* sẵn có.
    chatbot_db_user: str = ""
    chatbot_db_password: str = ""

    chatbot_max_message_chars: int = Field(default=500, ge=50, le=2000)
    chatbot_max_history_turns: int = Field(default=6, ge=0, le=20)
    chatbot_rate_limit_per_minute: int = Field(default=12, ge=1, le=120)
    chatbot_max_tool_rounds: int = Field(default=4, ge=1, le=8)
    chatbot_max_concurrency: int = Field(default=4, ge=1, le=32)
    chatbot_overall_timeout_s: float = Field(default=60.0, ge=5.0, le=180.0)

    # v3: chống đốt chi phí, dữ liệu cũ, đối chiếu số liệu, audit
    chatbot_daily_limit_per_user: int = Field(default=200, ge=10, le=5000)  # theo ngày giờ Việt Nam
    chatbot_stale_minutes: int = Field(default=10, ge=5, le=1440)  # quá hạn: không đưa số đo cũ vào LLM
    chatbot_grounding_enabled: bool = True  # mọi con số trong câu trả lời phải có trong kết quả công cụ
    chatbot_check_db_privileges: bool = True  # cảnh báo (log) 1 lần nếu tài khoản DB có quyền dư
    chatbot_audit_file: str = ""  # đường dẫn .jsonl; để trống = chỉ ghi ra stdout

    # Giới hạn truy vấn DB
    chatbot_statement_timeout_ms: int = Field(default=5000, ge=500, le=30000)
    chatbot_row_limit: int = Field(default=200, ge=10, le=1000)
    chatbot_max_window_hours: int = Field(default=72, ge=1, le=168)  # bảng theo giây
    chatbot_max_history_days: int = Field(default=62, ge=1, le=366)  # bảng theo phút


@lru_cache
def get_chatbot_settings() -> ChatbotSettings:
    return ChatbotSettings()
