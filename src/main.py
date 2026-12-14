import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from src.agents.tools import mang_nhan
from src.api.auth import router as auth_router
from src.api.chatbot_routes import router as chatbot_router
from src.api.routes import router
from src.chatbot import repository as chatbot_repository
from src.config import get_settings, tat_langsmith_neu_thieu_key
from src.services import alert_delivery, incident_pipeline, incident_store, sensor_data_second
from src.services.runtime_version import dau_van_tay_code

# Chụp một lần khi nạp app; không tính lại theo file đã sửa trên ổ trong lúc process còn chạy.
PHIEN_BAN_CODE = dau_van_tay_code()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    print(f"Starting {settings.app_name} in {settings.app_env} mode")
    tat_langsmith_neu_thieu_key()

    print("[MODEL INIT] Học máy ở chế độ thủ công: không nạp model khi khởi động.")

    # Dựng lại 6 mảng số đo từ 30 phút gần nhất của sensor_data_second TRƯỚC khi nhận số đo mới, để
    # T1/T2/T3 (kể cả giữ mức khi mất đầu dò) không phải tích lũy lại từ đầu. DB lỗi thì vẫn chạy
    # với 6 mảng rỗng. Quá hạn chờ thì khởi động tiếp; lần đọc vẫn chạy nền và nạp vào đoạn đã gửi
    # khi xong, nên không đụng tới số đo mới.
    try:
        so_nap = await asyncio.wait_for(
            asyncio.to_thread(sensor_data_second.dung_lai_bo_dem, sensor_data_second.lay_bo_dem()),
            timeout=20,
        )
        print(f"[SENSOR INIT] Đã nạp {so_nap} số đo gần nhất từ sensor_data_second vào 6 mảng.")
    except Exception as exc:
        print(
            "[SENSOR INIT] Chưa dựng lại được 6 mảng, T1/T2/T3 tích lũy lại từ đầu "
            f"({sensor_data_second.mo_ta_loi_db(exc)})."
        )

    from src.services import sensor_simulator
    from src.services.mqtt_service import lay_mqtt_listener

    listener = lay_mqtt_listener()

    # Số đo mô phỏng (và MQTT nếu còn bật) → luồng sự cố. Worker xử lý tuần tự theo vị trí.
    loop = asyncio.get_running_loop()
    hang_doi_so_do: asyncio.Queue[dict] = asyncio.Queue(maxsize=2000)

    def _dua_vao_hang_doi(row: dict) -> None:
        def _them() -> None:
            try:
                hang_doi_so_do.put_nowait(row)
            except asyncio.QueueFull:
                print("[SENSOR] Hàng đợi sự cố đầy, bỏ một số đo.")

        loop.call_soon_threadsafe(_them)

    async def _xu_ly_hang_doi() -> None:
        while True:
            row = await hang_doi_so_do.get()
            try:
                await incident_pipeline.xu_ly_so_do(row)
            except Exception as exc:
                print(f"[SENSOR] Không xử lý được số đo cho luồng sự cố: {exc}")

    xu_ly_so_do_task = asyncio.create_task(_xu_ly_hang_doi(), name="incident-queue")
    listener.on_sample = _dua_vao_hang_doi
    sensor_simulator.gan_callback(_dua_vao_hang_doi)

    bat_mo_phong = settings.sensor_simulator_enabled and settings.app_env != "test"
    stop_mo_phong = asyncio.Event()
    mo_phong_task: asyncio.Task | None = None
    if bat_mo_phong:
        print("[SENSOR INIT] Mô phỏng cảm biến realtime trong backend (không dùng EMQX/MQTT broker).")
        mo_phong_task = asyncio.create_task(sensor_simulator.chay_worker(stop_mo_phong), name="sensor-simulator")
        sensor_simulator.dat_mo_phong(chay=True, can_ho=[], muc="thap")

    if settings.mqtt_enabled:
        print(
            f"[MQTT INIT] MQTT_ENABLED=true — kết nối {settings.mqtt_broker_host}:{settings.mqtt_broker_port} "
            "(không cần cho mô phỏng)."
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

    alert_stop = asyncio.Event()
    alert_task = asyncio.create_task(alert_delivery.worker(alert_stop), name="alert-delivery")
    try:
        yield
    finally:
        print("Shutting down...")
        stop_het_han.set()
        await _cho_worker_dung(het_han_task)
        alert_stop.set()
        await _cho_worker_dung(alert_task)
        stop_mo_phong.set()
        if mo_phong_task is not None:
            await _cho_worker_dung(mo_phong_task)
        sensor_simulator.gan_callback(None)
        if settings.mqtt_enabled:
            listener.stop()
        listener.on_sample = None
        # Số đo còn trong hàng đợi luồng sự cố bị bỏ: sự cố mở dở khi tắt server không còn ai theo dõi.
        xu_ly_so_do_task.cancel()
        # Listener đã dừng → không còn số đo mới; hai worker lưu gửi nốt phần chưa gửi rồi thoát.
        # Worker nhãn gửi nốt trước: nó dùng chung kết nối với worker số đo, worker số đo đóng kết nối sau cùng.
        stop_luu_nhan.set()
        await _cho_worker_dung(luu_nhan_task)
        stop_luu_so_do.set()
        await _cho_worker_dung(luu_so_do_task)
        await incident_store.aclose_http_client()
        chatbot_repository.dong_ket_noi()


async def _cho_worker_dung(task: asyncio.Task) -> None:
    """Chờ một worker nền dừng. Worker đã chết vì lỗi thì chỉ in lỗi: các worker sau vẫn phải gửi nốt
    số đo / nhãn chưa lưu, không được bỏ dở vì lỗi của worker trước."""
    try:
        await task
    except Exception as exc:
        print(f"[SHUTDOWN] Worker {task.get_name()} đã dừng vì lỗi: {exc!r}")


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
app.include_router(chatbot_router, prefix="/api/v1")

@app.get("/")
@app.head("/")
async def root():
    return {"status": "ok"}


@app.get("/health")
async def health():
    from src.services import sensor_simulator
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
        "mo_phong": sensor_simulator.trang_thai(),
    }
