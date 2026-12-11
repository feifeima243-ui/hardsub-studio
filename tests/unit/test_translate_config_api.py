"""S2：翻译服务配置接口 / DPAPI 落盘 / 引擎注入 / 模型列表。

重点验证安全边界：
- 接口永远不回明文 Key；
- 磁盘上只出现密文；
- /run 把云端 Key 放进**环境变量**而不是命令行。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hardsub.runtime import secrets, userconfig
from hardsub.server.app import create_app
from hardsub.server.jobs import JobManager


@pytest.fixture()
def cfg_dir(tmp_path: Path, monkeypatch) -> Path:
    # 隔离真实 %LOCALAPPDATA%，避免再次污染用户配置
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))
    monkeypatch.delenv("HSR_DATA_HOME", raising=False)
    return tmp_path


@pytest.fixture()
def client(tmp_path: Path, cfg_dir: Path, video: Path):
    captured: list = []

    def _binder(job):
        captured.append(job)
        return None

    mgr = JobManager(runs_root=tmp_path / "runs", argv_builder=lambda job: ["cmd", "/c", "exit", "0"], cwd=tmp_path)
    app = create_app(runs_root=tmp_path / "runs", probe=False, job_manager=mgr)
    yield TestClient(app), mgr, captured
    mgr.shutdown()


@pytest.fixture()
def video(tmp_path: Path) -> Path:
    p = tmp_path / "clip.mp4"
    p.write_bytes(b"\x00" * 32)
    return p


# --------------------------------------------------------------------------- 加密原语


def test_dpapi_roundtrip_and_mask() -> None:
    token = secrets.encrypt("sk-1234567890abcdef")
    assert token.startswith(("enc:v1:", "b64v1:"))
    assert "sk-1234567890abcdef" not in token, "密文里不能出现明文"
    assert secrets.decrypt(token) == "sk-1234567890abcdef"
    assert secrets.mask("sk-1234567890abcdef") == "sk-****cdef"


def test_decrypt_garbage_returns_empty() -> None:
    assert secrets.decrypt("enc:v1:not-base64!!!") == ""


# --------------------------------------------------------------------------- 配置接口


def test_config_never_returns_plaintext_key(client, cfg_dir: Path) -> None:
    http, _, _ = client
    r = http.post("/config/translate", json={
        "engine": "openai", "api_base": "https://api.example.com/v1",
        "model": "gpt-4o-mini", "api_key": "sk-supersecret-1234",
    })
    assert r.status_code == 200
    body = r.json()
    assert body["has_key"] is True
    assert body["api_key_masked"] == "sk-****1234"
    assert "supersecret" not in json.dumps(body)

    # 再次 GET 也不能带明文
    got = http.get("/config/translate").json()
    assert "supersecret" not in json.dumps(got)

    # 磁盘上只有密文
    raw = userconfig.settings_path().read_text(encoding="utf-8")
    assert "supersecret" not in raw
    assert "enc:v1:" in raw or "b64v1:" in raw


def test_empty_key_keeps_existing(client) -> None:
    http, _, _ = client
    http.post("/config/translate", json={"api_key": "sk-keepme-9999"})
    r = http.post("/config/translate", json={"engine": "ollama", "api_key": ""})
    assert r.json()["has_key"] is True
    assert r.json()["api_key_masked"].endswith("9999")


def test_clear_key(client) -> None:
    http, _, _ = client
    http.post("/config/translate", json={"api_key": "sk-temp-0000"})
    r = http.post("/config/translate", json={"api_key": "__clear__"})
    assert r.json()["has_key"] is False


def test_engine_validation(client) -> None:
    http, _, _ = client
    r = http.post("/config/translate", json={"engine": "nonsense"})
    assert r.json()["engine"] == "ollama", "非法引擎要回落到本地"


# --------------------------------------------------------------------------- /run 注入


def test_run_uses_cloud_key_via_env_not_argv(client, video: Path) -> None:
    http, mgr, _ = client
    http.post("/config/translate", json={
        "engine": "openai", "api_base": "https://api.example.com/v1",
        "model": "gpt-4o-mini", "api_key": "sk-envsecret-7777",
    })
    r = http.post("/run", json={"video_path": str(video)})
    assert r.status_code == 202
    job = next(iter(mgr.list()))
    argv = " ".join(job.argv if hasattr(job, "argv") else [])
    assert "sk-envsecret" not in argv, "Key 绝不能出现在命令行"
    assert job.env_extra.get("HSR_OPENAI_API_KEY") == "sk-envsecret-7777"
    assert any("translate.backend=openai_compat" == o for o in job.overrides)
    assert any(o.startswith("translate.openai_compat.model=") for o in job.overrides)


def test_run_uses_selected_local_model(client, video: Path) -> None:
    http, mgr, _ = client
    http.post("/config/translate", json={"engine": "ollama"})
    r = http.post("/run", json={"video_path": str(video), "ollama_model": "qwen2.5:7b-instruct"})
    assert r.status_code == 202
    job = next(iter(mgr.list()))
    assert "translate.backend=ollama" in job.overrides
    assert "translate.ollama.model=qwen2.5:7b-instruct" in job.overrides


# --------------------------------------------------------------------------- 模型列表


def test_ollama_models_ok(client, monkeypatch) -> None:
    http, _, _ = client
    monkeypatch.setattr(
        "hardsub.server.app._ollama_status",
        lambda timeout=1.5: {"ok": True, "models": ["qwen2.5:7b-instruct"], "error": ""},
    )
    body = http.get("/ollama/models").json()
    assert body["ok"] is True
    assert body["models"] == ["qwen2.5:7b-instruct"]


def test_ollama_models_down(client, monkeypatch) -> None:
    http, _, _ = client
    monkeypatch.setattr(
        "hardsub.server.app._ollama_status",
        lambda timeout=1.5: {"ok": False, "models": [], "error": "boom"},
    )
    body = http.get("/ollama/models").json()
    assert body["ok"] is False
    assert "重启" in body["error"]


# --------------------------------------------------------------------------- 统计接口


def test_stats_404_when_missing(client, tmp_path: Path) -> None:
    http, _, _ = client
    run = tmp_path / "runs" / "r1"
    run.mkdir(parents=True)
    assert http.get("/runs/r1/stats").status_code == 404


def test_stats_returns_payload(client, tmp_path: Path) -> None:
    http, _, _ = client
    stats = tmp_path / "runs" / "r1" / "stages" / "s70_translate" / "translate"
    stats.mkdir(parents=True)
    (stats / "translate_stats.json").write_text(
        json.dumps({"backend": "ollama", "usage": {"total_tokens": 10}}), encoding="utf-8"
    )
    body = http.get("/runs/r1/stats").json()
    assert body["usage"]["total_tokens"] == 10
