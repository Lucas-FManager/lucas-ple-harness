"""Repository invariant and submission configuration tests."""

from __future__ import annotations

from pathlib import Path

import yaml

from serve import healthcheck, load_submission_config

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_required_submission_files_exist() -> None:
    for rel in ("LICENSE", "README.md", "submission.yaml", "requirements.txt", "taskbridge.py", "serve.py", "harness.py"):
        assert (REPO_ROOT / rel).exists(), f"Missing required path: {rel}"


def test_no_fake_artifacts_directory() -> None:
    artifacts_dir = REPO_ROOT / "artifacts"
    assert not artifacts_dir.exists(), "Fair play: artifacts/ must be absent until generated via eval/run.py"


def test_submission_yaml_schema() -> None:
    cfg = load_submission_config(REPO_ROOT / "submission.yaml")
    allowed = {"name", "model_api", "model_base_url", "install", "serve", "env"}
    assert set(cfg.keys()).issubset(allowed)
    assert isinstance(cfg.get("name"), str) and 2 <= len(cfg["name"]) <= 39
    assert cfg.get("model_api") == "google-cloud/claude-opus-5-5"
    assert "{src}/serve.py" in cfg.get("serve", "")
    for k, v in (cfg.get("env") or {}).items():
        assert isinstance(k, str) and isinstance(v, str)
    raw = yaml.safe_load((REPO_ROOT / "submission.yaml").read_text(encoding="utf-8"))
    assert raw == cfg


def test_license_is_apache_2() -> None:
    text = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in text
    assert "Version 2.0" in text


def test_healthcheck_reports_ok() -> None:
    status = healthcheck()
    assert status["status"] == "ok"
    assert status["model_api"] == "google-cloud/claude-opus-5-5"
