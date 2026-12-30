import pytest

import config


@pytest.fixture
def dotenv_path(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(config, "__file__", str(project / "config.py"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MASSIVE_API_KEY", raising=False)
    monkeypatch.delenv("POLYGON_API_KEY", raising=False)
    monkeypatch.delenv("STOCK_RUSH_ACCESS_KEY", raising=False)
    return project / ".env"


@pytest.mark.parametrize("name", ["MASSIVE_API_KEY", "POLYGON_API_KEY"])
def test_key_from_project_env_file(dotenv_path, name):
    dotenv_path.write_text(f'{name}="fixture-key"\n', encoding="utf-8-sig")

    settings = config.Settings()

    assert settings.massive_api_key == "fixture-key"
    assert "fixture-key" not in repr(settings)


def test_explicit_environment_overrides_env_file(dotenv_path, monkeypatch):
    dotenv_path.write_text("MASSIVE_API_KEY=file-key\n", encoding="utf-8")
    monkeypatch.setenv("POLYGON_API_KEY", "shell-key")

    assert config.Settings().massive_api_key == "shell-key"


def test_dashboard_access_key_is_independent_of_massive_key(dotenv_path, monkeypatch):
    dotenv_path.write_text("MASSIVE_API_KEY=provider-key\n", encoding="utf-8")
    assert config.load_dashboard_access_key() is None

    dotenv_path.write_text("STOCK_RUSH_ACCESS_KEY=dashboard-file-key\n", encoding="utf-8")
    assert config.load_dashboard_access_key() == "dashboard-file-key"

    monkeypatch.setenv("STOCK_RUSH_ACCESS_KEY", "dashboard-host-key")
    assert config.load_dashboard_access_key() == "dashboard-host-key"
