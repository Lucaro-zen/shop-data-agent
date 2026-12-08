from pathlib import Path
import re

import yaml


ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker" / "docker-compose.yml"


def test_compose_has_separate_services_healthchecks_and_volumes():
    config = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    assert {"postgres", "db-init", "langfuse-lite", "gradio", "cli"} <= set(config["services"])
    assert config["services"]["db-init"]["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert config["services"]["gradio"]["depends_on"]["db-init"]["condition"] == "service_completed_successfully"
    assert "--force" not in config["services"]["db-init"]["command"]
    assert config["services"]["postgres"]["healthcheck"]
    assert config["services"]["langfuse-lite"]["healthcheck"]
    assert config["services"]["gradio"]["healthcheck"]
    assert config["services"]["cli"]["profiles"] == ["tools"]
    assert {"postgres_data", "langfuse_data", "agent_artifacts", "evaluation_reports"} <= set(config["volumes"])


def test_compose_exposes_only_gradio_to_lan_by_default():
    config = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    postgres_port = config["services"]["postgres"]["ports"][0]
    langfuse_port = config["services"]["langfuse-lite"]["ports"][0]
    gradio_port = config["services"]["gradio"]["ports"][0]
    assert postgres_port.startswith("127.0.0.1:")
    assert langfuse_port.startswith("127.0.0.1:")
    assert "GRADIO_BIND_ADDRESS:-0.0.0.0" in gradio_port
    assert "GRADIO_PASSWORD:?" in config["services"]["gradio"]["environment"]["GRADIO_PASSWORD"]


def test_runtime_and_dependency_versions_are_pinned():
    python_image = (
        "python:3.12.12-slim-bookworm@sha256:"
        "593bd06efe90efa80dc4eee3948be7c0fde4134606dd40d8dd8dbcade98e669c"
    )
    postgres_image = (
        "postgres:16.11-alpine3.22@sha256:"
        "4ddcf75a487ff3793dcb8bd5e085304c4b03b99cd7f5fc93f7961ba19e25af08"
    )
    app = (ROOT / "docker" / "Dockerfile.app").read_text(encoding="utf-8")
    langfuse = (ROOT / "docker" / "Dockerfile.langfuse").read_text(encoding="utf-8")
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")

    assert app.startswith(f"FROM {python_image}\n")
    assert langfuse.startswith(f"FROM {python_image}\n")
    assert compose["services"]["postgres"]["image"] == postgres_image
    assert "USER app" in app
    assert "USER langfuse" in langfuse
    assert "--no-deps -r requirements.lock" in app
    assert "--no-deps -r requirements-langfuse-lite.lock" in langfuse
    assert 'requires = ["setuptools==80.9.0"]' in pyproject
    assert (ROOT / ".python-version").read_text(encoding="utf-8").strip() == "3.12.12"

    assert ci.count("actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683") == 2
    assert "actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065" in ci
    assert "python-version: '3.12.12'" in ci
    assert "runs-on: ubuntu-latest" not in ci
    assert ci.count("runs-on: ubuntu-26.04") == 2
    assert "--no-deps -r requirements.lock" in ci

    for relative in ["requirements.lock", "docker/requirements-langfuse-lite.lock"]:
        lines = (ROOT / relative).read_text(encoding="utf-8").splitlines()
        packages = [line.strip() for line in lines if line.strip() and not line.startswith("#")]
        assert packages, relative
        for package in packages:
            assert re.fullmatch(r"[A-Za-z0-9_.-]+==[^\s]+", package), (relative, package)
