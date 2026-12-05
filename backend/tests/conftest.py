"""Shared fixtures."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from app.agent.tools import ToolBox

REPO = Path(__file__).resolve().parents[2]
SOURCE_LANDSCAPE = REPO / "data" / "landscape"
TICKETS = REPO / "data" / "tickets"


@pytest.fixture
def tools() -> ToolBox:
    """Tools over the pristine landscape (read-only use)."""
    return ToolBox(SOURCE_LANDSCAPE)


@pytest.fixture
def landscape_copy(tmp_path: Path) -> Path:
    """A private, writable copy of the landscape."""
    target = tmp_path / "landscape"
    shutil.copytree(SOURCE_LANDSCAPE, target)
    return target
