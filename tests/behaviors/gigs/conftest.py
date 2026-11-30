"""Every gigs test mounts or runs gigs; none may write the operator's real `~/.gigai` (a gig's folder lands under
`$GIGAI_HOME`, else `~/.gigai`). Subprocess helpers set their own HOME/GIGAI_HOME on top of this.

In-process tests see core's command names as every `gigai ...` run does: importing gigai.cli mounts on its root."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _scratch_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
    monkeypatch.delenv("GIGAI_HOME", raising=False)


@pytest.fixture(autouse=True)
def _core_names(monkeypatch: pytest.MonkeyPatch) -> None:
    """Core's names known (`gig new` and `gig install` refuse them); a test that mounts a bare group overwrites them,
    and they come back after it."""

    import gigai.cli  # noqa: F401 - mounts the installed gigs on core's root, recording core's names
    from gigai.gigs import loader

    monkeypatch.setattr(loader, "_core_commands", loader._core_commands)
