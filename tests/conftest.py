import sys
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from data.generate import generate
from ldl.inventory_api import create_app as inventory_app
from ldl.sources import Sources
from ldl.virtual import VirtualLayer


@pytest.fixture
def data_dir(tmp_path):
    return generate(tmp_path / "raw", seed=7, n_customers=200, n_orders=3000, n_products=50)


@pytest.fixture
def inv_client(data_dir):
    return TestClient(inventory_app(data_dir / "inventory.json"))


@pytest.fixture
def sources(data_dir, inv_client):
    return Sources(data_dir, inv_client)


@pytest.fixture
def layer(sources):
    return VirtualLayer(sources)
