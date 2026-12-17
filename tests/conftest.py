"""Tests keep their data (cached reports, digests, aomstats) in tests/fixtures, never the user's live data/ directory.

Replays come from tests/fixtures/replays unless AOM_COACH_ARCHIVE points elsewhere, for example at your own replays to
run the parser checks against them.
"""
import os
from pathlib import Path

os.environ['AOM_COACH_DATA_DIR'] = str(Path(__file__).resolve().parent / 'fixtures')
