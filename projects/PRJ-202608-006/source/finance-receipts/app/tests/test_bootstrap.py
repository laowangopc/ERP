from importlib.metadata import version
from pathlib import Path
import sys


def test_runtime_is_python_312_and_package_imports() -> None:
    assert sys.version_info[:2] == (3, 12)
    assert version("finance-receipts") == "0.1.0"


def test_runtime_data_is_git_ignored() -> None:
    text = Path(".gitignore").read_text(encoding="utf-8")
    for item in (".venv/", ".runtime/", "playwright-report/", "test-results/"):
        assert item in text
