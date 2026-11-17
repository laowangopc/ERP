from pathlib import Path

from alembic import command
from alembic.config import Config


APP_ROOT = Path(__file__).resolve().parents[3]


def upgrade_database(data_root: Path) -> None:
    root = Path(data_root)
    if not root.is_absolute():
        raise ValueError("data root must be absolute")
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)

    config = Config(str(APP_ROOT / "alembic.ini"))
    config.attributes["data_root"] = root
    command.upgrade(config, "head")
