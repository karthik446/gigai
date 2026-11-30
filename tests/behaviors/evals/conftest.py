from __future__ import annotations

import sys

import pytest


@pytest.fixture(autouse=True)
def _block_numpy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every eval test runs with numpy unimportable.

    `sys.modules["numpy"] = None` makes any `import numpy` raise ImportError whether or
    not numpy is installed; monkeypatch restores the previous entry after the test.
    """

    monkeypatch.setitem(sys.modules, "numpy", None)
