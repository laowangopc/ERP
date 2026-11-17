import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "e2e"))
from support import Workbench

@pytest.fixture
def wb(tmp_path):
    instance = Workbench(tmp_path)
    yield instance
    instance.client.close()
    instance.engine.dispose()
