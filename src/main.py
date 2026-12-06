import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from src.agents.tools import mang_nhan
from src.api.auth import router as auth_router
from src.api.routes import router
from src.config import get_settings, tat_langsmith_neu_thieu_key
from src.services import incident_pipeline, incident_store, sensor_data_second
from src.services.runtime_version import dau_van_tay_code

# Chụp một lần khi nạp app; không tính lại theo file đã sửa trên ổ trong lúc process còn chạy.
PHIEN_BAN_CODE = dau_van_tay_code()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    print(f"Starting {settings.app_name} in {settings.app_env} mode")
    tat_langsmith_neu_thieu_key()

    print("[MODEL INIT] Học máy ở chế độ thủ công: không nạp model khi khởi động.")

    # Khởi động MQTT Listener nếu bật
    from src.services.mqtt_service import lay_mqtt_listener

    listener = lay_mqtt_listener()

    # Số đo MQTT → luồng sự cố (tương quan, mở/gộp sự cố chờ BQL duyệt). Paho gọi từ thread riêng,
    # nên đẩy vào hàng đợi; một worker xử lý tuần tự để số đo của mỗi vị trí giữ đúng thứ tự.
    loop = asyncio.get_running_loop()
    hang_doi_so_do: asyncio.Queue[dict] = asyncio.Queue(maxsize=2000)

    def _dua_vao_hang_doi(row: dict) -> None:
        def _them() -> None:
            try:
                hang_doi_so_do.put_nowait(row)
            except asyncio.QueueFull:
                print("[MQTT] Hàng đợi sự cố đầy, bỏ một số đo.")

        loop.call_soon_threadsafe(_them)

    async def _xu_ly_hang_doi() -> None:
        while True:
            row = await hang_doi_so_do.get()
            try:
                await incident_pipeline.xu_ly_so_do(row)
            except Exception as exc:  # lỗi kho/phát hiện không được làm chết worker
                print(f"[MQTT] Không xử lý được số đo cho luồng sự cố: {exc}")

    xu_ly_so_do_task = asyncio.create_task(_xu_ly_hang_doi(), name="mqtt-incident-queue")
    listener.on_sample = _dua_vao_hang_doi

    if settings.mqtt_enabled:
        print(
            f"[MQTT INIT] Đang khởi động kết nối MQTT Broker {settings.mqtt_broker_host}:{settings.mqtt_broker_port}..."
        )
        listener.start()

    # Worker số đo: ở mỗi mốc tròn 20 phút, thêm khung vừa xong vào sensor_data_second, xóa khung trước đó khỏi 6 mảng.
    stop_luu_so_do = asyncio.Event()
    luu_so_do_task = asyncio.create_task(
        sensor_data_second.chay_worker_luu(stop_luu_so_do),
        name="sensor-data-second",
    )

    # Worker nhãn: ở mỗi mốc tròn 20 phút, thêm phần tử mới vào incident_second, xóa khỏi 10 mảng nhãn
    # các phần tử đã gửi cũ hơn một khung.
    stop_luu_nhan = asyncio.Event()
    luu_nhan_task = asyncio.create_task(mang_nhan.chay_worker(stop_luu_nhan), name="incident-second")

    # Worker hết hạn chỉ đánh dấu/nhắc BQL, không coi timeout là đồng ý hành động đề xuất.
    stop_het_han = asyncio.Event()
    het_han_task = asyncio.create_task(
        incident_pipeline.chay_worker_het_han(stop_het_han),
        name="incident-het-han",
    )

    try:
        yield
    finally:
        print("Shutting down...")
        stop_het_han.set()
        await het_han_task
        if settings.mqtt_enabled:
            listener.stop()
        listener.on_sample = None
        xu_ly_so_do_task.cancel()
        # Listener đã dừng → không còn số đo mới; worker chuyển nốt số đo còn lại rồi thoát.
        # Worker nhãn gửi nốt trước: nó dùng chung kết nối với worker số đo, worker số đo đóng kết nối sau cùng.
        stop_luu_nhan.set()
        await luu_nhan_task
        stop_luu_so_do.set()
        await luu_so_do_task
        await incident_store.aclose_http_client()


app = FastAPI(
    title="AI20K Agent",
    description="AI Agent built with LangGraph",
    version="1.0.0",
    lifespan=lifespan,
)

settings = get_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_origin_regex=settings.cors_origin_regex or None,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router, prefix="/api/v1")
app.include_router(auth_router, prefix="/api/v1")


@app.get("/health")
async def health():
    from src.services.mqtt_service import lay_mqtt_listener

    listener = lay_mqtt_listener()
    return {
        "status": "ok",
        "env": get_settings().app_env,
        "phien_ban_code": PHIEN_BAN_CODE,
        "mqtt": {
            "enabled": settings.mqtt_enabled,
            "connected": listener.is_connected(),
        },
    }
