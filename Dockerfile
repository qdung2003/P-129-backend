# ---- Stage 1: Build ----
# Python 3.12 theo CLAUDE.md (CI dùng cùng bản).
FROM python:3.12-slim AS builder

WORKDIR /app

# Cài vào venv riêng ở /opt/venv (KHÔNG dùng `pip --user` → /root/.local):
# /root có quyền 700 nên appuser ở stage 2 không đọc được → thiếu uvicorn.
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Stage 2: Production ----
FROM python:3.12-slim

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1

# Security: run as non-root user
RUN useradd -m appuser

# Copy application code
COPY . .

# Create data directory with correct ownership
RUN mkdir -p /app/data && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1

# Render/Railway inject PORT; fallback 8000 cho Docker Compose local
CMD ["sh", "-c", "uvicorn src.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
