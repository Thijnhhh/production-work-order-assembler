"""Shared pytest fixtures for Production Work Order Assembler tests."""

from __future__ import annotations

import os
import sys

import pytest

REPO_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)


@pytest.fixture(scope="session")
def sample_root() -> str:
    return os.path.join(REPO_ROOT, "sample_data")
