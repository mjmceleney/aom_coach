"""Copy replays out of the game's rotating Record Game0-9 slots into a permanent archive."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
from datetime import datetime
from pathlib import Path

from .container import ReplayFormatError, read_mythrec
from .snapshot import read_setup

_HASH_IN_NAME = re.compile(r'_([0-9a-f]{10})\.mythrec$')


def default_source_dirs() -> list[Path]:
    """The game's replay folders (one per Steam/Xbox profile)."""
    base = Path.home() / 'Games' / 'Age of Mythology Retold'
    return sorted(p for p in base.glob('*/replays') if p.is_dir())


def repo_root() -> Path | None:
    """Repository root when running from a source checkout, or None for installed packages."""
    root = Path(__file__).resolve().parents[2]
    return root if (root / 'pyproject.toml').exists() else None


def default_archive_dir() -> Path:
    if env := os.environ.get('AOM_COACH_ARCHIVE'):
        return Path(env)
    if env := os.environ.get('AOM_COACH_DATA_DIR'):
        return Path(env) / 'replays'
    if root := repo_root():
        return root / 'data' / 'replays'
    return Path.home() / '.aom-coach' / 'replays'


def _file_hash(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()[:10]


def _slug(s: str) -> str:
    return re.sub(r'[^A-Za-z0-9]+', '-', s).strip('-').lower() or 'unknown'


def archive_replays(sources: list[Path] | None = None, dest: Path | None = None,
                    include_ai: bool = False) -> list[Path]:
    """Copy any not-yet-archived replays; returns the newly created files.

    Games where every opponent and ally is an AI are skipped unless include_ai is set.
    """
    sources = sources if sources is not None else default_source_dirs()
    dest = dest or default_archive_dir()
    dest.mkdir(parents=True, exist_ok=True)
    known = {m.group(1) for f in dest.glob('*.mythrec') if (m := _HASH_IN_NAME.search(f.name))}
    created = []
    for src_dir in sources:
        for f in sorted(src_dir.glob('*.mythrec')):
            if f.stat().st_size < 1024:  # placeholder for a game being recorded
                continue
            h = _file_hash(f)
            if h in known:
                continue
            try:
                setup = read_setup(read_mythrec(f).snapshot)
            except (ReplayFormatError, ValueError):
                continue
            others = [p for p in setup.players if p.id != 0 and not p.is_recorder]
            if not include_ai and others and not any(p.is_human for p in others):
                known.add(h)
                continue
            played = datetime.fromtimestamp(f.stat().st_mtime)
            n_players = sum(1 for p in setup.players if p.id != 0)
            name = f'{played:%Y-%m-%d_%H%M}_{_slug(setup.map_name)}_{n_players}p_{h}.mythrec'
            target = dest / name
            shutil.copy2(f, target)
            known.add(h)
            created.append(target)
    return created
