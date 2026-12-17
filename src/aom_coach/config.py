"""Local settings stored in data/config.json."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

from .archive import default_archive_dir


def data_dir() -> Path:
    if env := os.environ.get('AOM_COACH_DATA_DIR'):
        return Path(env)
    return default_archive_dir().parent


@dataclass
class Config:
    profile_id: int | None = None   # aomstats / game profile id
    player_name: str | None = None  # in-game name, used to find "you" in any replay

    @classmethod
    def load(cls) -> 'Config':
        path = data_dir() / 'config.json'
        return cls(**json.loads(path.read_text())) if path.exists() else cls()

    def save(self) -> None:
        path = data_dir() / 'config.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2))
