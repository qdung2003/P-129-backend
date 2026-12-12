"""Kiểm tra gói backend chạy độc lập, không cần khóa API hoặc dịch vụ ngoài."""

from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from src.agents.prompts import build_system_prompt
from src.api import auth
from src.config import ROOT_DIR, get_settings
from src.main import app

BACKEND_DIR = Path(__file__).resolve().parents[1]


def test_imports_and_prompts_are_standalone():
    import src

    assert Path(src.__file__).resolve().parent == BACKEND_DIR / "src"
    assert ROOT_DIR == BACKEND_DIR
    assert build_system_prompt().strip()
    assert "{{safeguards}}" not in build_system_prompt()


def test_bundled_knowledge_returns_real_content():
    from src.agents.tools.knowledge import search_knowledge

    assert (BACKEND_DIR / "knowledge" / "an_toan.md").is_file()
    assert "!knowledge/*.md" in (BACKEND_DIR / ".dockerignore").read_text(encoding="utf-8")
    assert "[cite:an_toan:ro_gas]" in search_knowledge.invoke({"query": "rò gas"})


def test_bundled_models_exist():
    assert get_settings().model_dir == BACKEND_DIR / "models" / "isolation_forest"
    for vi_tri in range(5):
        assert (get_settings().model_dir / f"{vi_tri}.joblib").is_file()


def test_app_starts_without_external_services(monkeypatch, tmp_path):
    from src.agents.nodes import detect_anomaly
    from src.agents.tools import isolation_forest

    settings = get_settings()
    monkeypatch.setattr(isolation_forest, "settings", settings)
    # Dù có model thật trên ổ, khởi động và xem danh sách không được tự nạp.
    monkeypatch.setattr(settings, "model_dir", BACKEND_DIR / "models" / "isolation_forest")
    monkeypatch.setattr(detect_anomaly, "_quan_ly_model", None)

    def khong_duoc_nap(*args, **kwargs):
        raise AssertionError("Không được tự nạp model khi khởi động hoặc xem danh sách")

    monkeypatch.setattr(isolation_forest.joblib, "load", khong_duoc_nap)
    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "mqtt_enabled", False)
    monkeypatch.setattr(settings, "sensor_simulator_enabled", False)
    monkeypatch.setattr(settings, "openai_api_key", "")
    monkeypatch.setattr(settings, "incident_analysis_llm", False)
    monkeypatch.setattr(settings, "force_local_incident_db", True)
    monkeypatch.setattr(settings, "local_incident_db", str(tmp_path / "incidents.sqlite3"))

    # Xem danh sách model chỉ dành cho BQL: khóa ký giả chỉ ở tầng auth, không đụng Supabase lúc khởi động.
    khoa_ky = "smoke-test-key"
    monkeypatch.setattr(auth, "get_settings", lambda: SimpleNamespace(supabase_service_role_key=khoa_ky))
    token_bql = auth._encode_session("bql-smoke", auth.ROLE_BQL, "", khoa_ky)

    with TestClient(app) as client:
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"
        assert response.json()["env"] == "test"
        assert client.get("/openapi.json").status_code == 200
        assert client.get("/api/v1/status").status_code == 200

        from src.agents.nodes.detect_anomaly import lay_quan_ly_model

        assert detect_anomaly._quan_ly_model is None
        models = client.get("/api/v1/telemetry/models", headers={"Authorization": f"Bearer {token_bql}"})
        assert models.status_code == 200
        assert models.json()["che_do_hoc_may"] == "thu_cong"
        assert models.json()["so_luong_model"] == 0
        assert lay_quan_ly_model()._models == {}
