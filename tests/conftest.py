from pathlib import Path

import pytest

from shop_agent.database import init_db
from shop_agent.scenarios import load_scenarios


@pytest.fixture(scope="session")
def db_path(tmp_path_factory):
    path = tmp_path_factory.mktemp("db") / "shop.db"
    init_db(path, seed=42)
    return path


@pytest.fixture(scope="session")
def scenarios():
    return {s.id: s for s in load_scenarios(Path("evaluation/scenarios.yaml"))}
