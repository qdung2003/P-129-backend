"""Kiểm tra gói backend chạy độc lập, không cần khóa API hoặc dịch vụ ngoài."""

from pathlib import Path

from fastapi.testclient import TestClient

from src.agents.prompts import build_system_prompt
from src.config import ROOT_DIR, get_settings
from src.main import app

BACKEND_DIR = Path(__file__).resolve().parents[1]


def test_imports_and_prompts_are_standalone():
    import src

    assert Path(src.__file__).resolve().parent == BACKEND_DIR / "src"
    assert ROOT_DIR == BACKEND_DIR
    assert build_system_prompt().strip()
    assert "{{safeguards}}" not in build_system_prompt()


def test_bundled_models_exist():
    assert get_settings().model_dir == BACKEND_DIR / "models" / "isolation_forest"
    for vi_tri in range(5):
        assert (get_settings().model_dir / f"{vi_tri}.joblib").is_file()


def test_app_starts_without_external_services(monkeypatch, tmp_path):
    settings = get_settings()
    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "mqtt_enabled", False)
    monkeypatch.setattr(settings, "openai_api_key", "")
    monkeypatch.setattr(settings, "incident_analysis_llm", False)
    monkeypatch.setattr(settings, "force_local_incident_db", True)
    monkeypatch.setattr(settings, "local_incident_db", str(tmp_path / "incidents.sqlite3"))

    with TestClient(app) as client:
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"
        assert response.json()["env"] == "test"
        assert client.get("/openapi.json").status_code == 200
        assert client.get("/api/v1/status").status_code == 200

        from src.agents.nodes.detect_anomaly import lay_quan_ly_model

        assert set(lay_quan_ly_model()._models) == {str(i) for i in range(5)}
