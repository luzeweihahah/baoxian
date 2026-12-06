"""Evaluation adapters for source-checkout fixtures."""

from pathlib import Path

from ..models import ResourceMode


BACKEND = Path(__file__).resolve().parents[3]
FIXTURES = BACKEND / "tests" / "fixtures"
READ_MODES = (ResourceMode.FROZEN, ResourceMode.READONLY_SNAPSHOT)
