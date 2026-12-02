"""gigai-d2c.2 (0.4.1): the link ``gigai scout resume pdf`` prints for a headerless PDF is the RUNNING Scout's page.

The command used to start from ``http://127.0.0.1:8765`` (``run_supervisor.DEFAULT_PORT``) and only replace it
when it found this project's server running, so every other case printed a guessed 8765 link: no Scout at all,
or a Scout serving another project of this home on its own port. The operator-visible rule pinned here:

* this project's Scout runs (on any port) -> the link is on THAT server's address, in the text and in
  ``finish_url``; a Scout on the default port still gives the 8765 link;
* no Scout of this project runs -> no link anywhere: ``finish_url`` is null, ``scout_running`` false, and the
  text says to start Scout (``gigai scout run``) without a URL. A Scout of ANOTHER project is never "the" Scout
  for this command (``target_resolution``: a project registered elsewhere is never picked up implicitly), so it
  gives no link either.

The servers here are a stand-in: a live process with the server's command-line shape plus a ``/api/health``
stub on a free port, recorded in the run state the way ``gigai scout run`` records it. Nothing listens on 8765.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from http.server import HTTPServer
import json
from pathlib import Path
import subprocess
import sys
import threading

from click.testing import CliRunner
import pytest

from gigai.cli import cli
from gigai.scout import run_supervisor
from gigai.workpad import resolve_bound_project

from .test_resume_markdown_pdf import MARKDOWN
from .test_scout_run_supervisor import _free_port, _setup_and_init
from .test_scout_status_sandbox import _Health

FINISH = "Open in Scout to add your name and contact details and download"
START_HINT = "start Scout first: `gigai scout run`"


@contextmanager
def _scout_on(home: Path, target: Path, port: int) -> Iterator[run_supervisor.ScoutRunState]:
    """A Scout of ``target``'s project answering on ``port``, recorded in ``home``'s run state."""

    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(300)", "gigai.scout.find_jobs.present_api", "--port", str(port)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    bound = resolve_bound_project(home_root=home, requested_target=target)
    state = run_supervisor.ScoutRunState(
        project_id=bound.project_id, pid=process.pid, port=port, url=f"http://127.0.0.1:{port}",
        log_path=str(home / "logs" / "scout.log"), started_at="2026-12-01T00:00:00+00:00",
        gigai_version=run_supervisor._installed_gigai_version(),
    )
    run_supervisor._write_state(home, state)
    server = HTTPServer(("127.0.0.1", port), _Health)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        process.kill()
        process.wait(timeout=5)


def _pdf(tmp_path: Path, home: Path, *extra: str) -> tuple[dict, str]:
    """``(the --json payload, the plain text)`` of ``resume pdf --in`` for the same markdown and options."""

    source = tmp_path / "resume.md"
    source.write_text(MARKDOWN, encoding="utf-8")
    argv = ["scout", "resume", "pdf", "--in", str(source), "--out", str(tmp_path / "out" / "resume.pdf"), "--home", str(home), *extra]
    as_json = CliRunner().invoke(cli, [*argv, "--json"])
    assert as_json.exit_code == 0, as_json.output
    plain = CliRunner().invoke(cli, argv)
    assert plain.exit_code == 0, plain.output
    return json.loads(as_json.output.strip().splitlines()[-1]), plain.output


def _bind_home_scout(home: Path) -> Path:
    """``<home>/scout`` bound the way ``gigai init --target`` binds it: the folder every Scout command uses by default."""

    scout = home / "scout"
    scout.mkdir(parents=True)
    ran = CliRunner().invoke(cli, ["init", "--home", str(home), "--target", str(scout), "--username", "link-test", "--json"])
    assert ran.exit_code == 0, ran.output
    return scout


def _assert_no_link(payload: dict, text: str) -> None:
    assert payload["finish_url"] is None and payload["scout_running"] is False and payload["header"] is False
    assert "http://" not in text and "8765" not in text, "no guessed address when no Scout of this project runs"
    assert START_HINT in text and "without your name and contact details" in text


def test_a_scout_on_another_port_gets_the_link_on_that_port(tmp_path: Path) -> None:
    home, target = _setup_and_init(tmp_path)
    port = _free_port()
    assert port != run_supervisor.DEFAULT_PORT

    with _scout_on(home, target, port):
        payload, text = _pdf(tmp_path, home, "--target", str(target))

    assert payload["finish_url"] == f"http://127.0.0.1:{port}/#/pdf" and payload["scout_running"] is True
    assert f"{FINISH}: http://127.0.0.1:{port}/#/pdf" in text and "8765" not in text and START_HINT not in text


def test_the_default_scout_folder_on_another_port_gets_the_link_without_target(tmp_path: Path) -> None:
    home, _target = _setup_and_init(tmp_path)
    scout = _bind_home_scout(home)
    port = _free_port()

    with _scout_on(home, scout, port):
        payload, text = _pdf(tmp_path, home)

    assert payload["finish_url"] == f"http://127.0.0.1:{port}/#/pdf" and payload["scout_running"] is True
    assert f"{FINISH}: http://127.0.0.1:{port}/#/pdf" in text and "8765" not in text


def test_no_scout_running_prints_no_link(tmp_path: Path) -> None:
    home, target = _setup_and_init(tmp_path)

    _assert_no_link(*_pdf(tmp_path, home, "--target", str(target)))


def test_no_gigai_home_at_all_prints_no_link(tmp_path: Path) -> None:
    home = tmp_path / "home"

    _assert_no_link(*_pdf(tmp_path, home))
    assert not home.exists(), "rendering a file still creates no GigAI home"


def test_a_scout_of_another_project_is_not_this_commands_scout(tmp_path: Path) -> None:
    home, other = _setup_and_init(tmp_path)
    _bind_home_scout(home)
    port = _free_port()

    with _scout_on(home, other, port):
        payload, text = _pdf(tmp_path, home)

    _assert_no_link(payload, text)
    assert str(port) not in text


def test_a_scout_on_the_default_port_still_gets_the_8765_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Port 8765 is the operator's real Scout: nothing binds it here; status reports a server there.
    home, target = _setup_and_init(tmp_path)
    bound = resolve_bound_project(home_root=home, requested_target=target)
    default = f"http://127.0.0.1:{run_supervisor.DEFAULT_PORT}"
    monkeypatch.setattr(
        run_supervisor, "status",
        lambda **_kwargs: run_supervisor.ScoutStatus(state=run_supervisor.STATE_RUNNING, project_id=bound.project_id, url=default),
    )

    payload, text = _pdf(tmp_path, home, "--target", str(target))

    assert payload["finish_url"] == f"{default}/#/pdf" and payload["scout_running"] is True
    assert f"{FINISH}: {default}/#/pdf" in text and START_HINT not in text
