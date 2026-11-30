from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import uuid

import pytest
from click.testing import CliRunner

from gigai.cli import cli
from gigai_core.canonical import canonical_json_bytes, parse_json_bytes
from gigai.index import JournalIndexError, read_index, rebuild_index
from gigai.diagnostics import run_doctor
from gigai.lifecycle import create_offline, start_interview
from gigai.setup import build_config, run_setup
from gigai.target_binding import initialize_target
from gigai.workpad import resolve_workpad
import gigai.index as index_module


def _configured(tmp_path: Path) -> tuple[Path, Path]:
    home, target = tmp_path / "home", tmp_path / "target"
    target.mkdir()
    run_setup(
        build_config(
            home_root=home,
            workpad_root=tmp_path / "workpads",
            editor_argv=("/usr/bin/true",),
            open_with_target=False,
        )
    )
    initialize_target(
        home_root=home,
        requested_target=target,
        uuid_factory=lambda: uuid.UUID("12345678-1234-4234-9234-123456789abc"),
    )
    return home, target


def _uuids():
    values = iter(
        uuid.UUID(f"00000000-0000-4000-8000-{value:012x}") for value in range(1, 32)
    )
    return lambda: next(values)


def test_index_rebuild_is_disposable_deterministic_and_idempotent(
    tmp_path: Path,
) -> None:
    home, target = _configured(tmp_path)
    created = create_offline(
        home_root=home,
        requested_target=target,
        name="indexed-proof",
        open_editor=False,
        uuid_factory=_uuids(),
    )
    first = rebuild_index(
        workpad=created.workpad, project_id=created.project_id, gig_id=created.gig_id
    )
    initial_bytes = (created.workpad / "state.sqlite").read_bytes()
    second = read_index(
        workpad=created.workpad, project_id=created.project_id, gig_id=created.gig_id
    )
    assert second == first
    assert (created.workpad / "state.sqlite").read_bytes() == initial_bytes
    (created.workpad / "state.sqlite").unlink()
    rebuilt = read_index(
        workpad=created.workpad, project_id=created.project_id, gig_id=created.gig_id
    )
    assert rebuilt.as_dict() == first.as_dict()
    (created.workpad / "state.sqlite").write_bytes(b"not a SQLite database")
    with pytest.raises(JournalIndexError, match=r"malformed \(file is not a database\)"):
        read_index(
            workpad=created.workpad, project_id=created.project_id, gig_id=created.gig_id
        )


def test_index_repair_temp_stays_inside_allowed_scratch_surface(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, target = _configured(tmp_path)
    created = create_offline(
        home_root=home,
        requested_target=target,
        name="index-repair-race-proof",
        open_editor=False,
        uuid_factory=_uuids(),
    )
    rebuild_index(
        workpad=created.workpad, project_id=created.project_id, gig_id=created.gig_id
    )
    (created.workpad / "state.sqlite").unlink()
    original_replace = index_module.os.replace

    def replace_with_validation(
        source: str | bytes | Path, destination: str | bytes | Path
    ) -> None:
        source_path = Path(source)
        assert source_path.parent == created.workpad / "scratch"
        resolved = resolve_workpad(
            home_root=home,
            requested_target=target,
            gig_id=created.gig_id,
            allow_semantic_state=True,
        )
        assert resolved.path == created.workpad
        original_replace(source, destination)

    monkeypatch.setattr(index_module.os, "replace", replace_with_validation)
    repaired = read_index(
        workpad=created.workpad, project_id=created.project_id, gig_id=created.gig_id
    )
    assert repaired.project_id == created.project_id
    # 0110-044: the journal's entries are kept there for the head; no temporary file is left next to them.
    assert [path.name for path in (created.workpad / "scratch").iterdir()] == [index_module.ENTRIES_FILENAME]
    assert not (created.workpad / ".state.sqlite.tmp").exists()


def test_index_repair_preserves_g22_interview_trace(
    tmp_path: Path,
) -> None:
    home, target = _configured(tmp_path)
    reference = tmp_path / "reference.txt"
    reference.write_text("UAT reference\n", encoding="utf-8")
    started = start_interview(
        home_root=home,
        requested_target=target,
        name="trace-preservation-proof",
        request="Inspect the interview trace.",
        reference_paths=(reference,),
        uuid_factory=_uuids(),
    )
    index_path = started.workpad / "state.sqlite"

    def trace_rows() -> list[tuple[object, ...]]:
        with sqlite3.connect(index_path) as connection:
            return connection.execute(
                "SELECT session_id, sequence, event, state, payload_sha256, occurred_at "
                "FROM interview_events ORDER BY session_id, sequence"
            ).fetchall()

    before = trace_rows()
    assert before
    read_index(
        workpad=started.workpad,
        project_id=started.project_id,
        gig_id=started.gig_id,
    )
    assert trace_rows() == before

    with sqlite3.connect(index_path) as connection:
        connection.execute("UPDATE projection SET payload = ?", (b"tampered",))
        connection.commit()
    read_index(
        workpad=started.workpad,
        project_id=started.project_id,
        gig_id=started.gig_id,
    )
    assert trace_rows() == before


def test_index_never_conceals_authoritative_workpad_divergence(tmp_path: Path) -> None:
    home, target = _configured(tmp_path)
    created = create_offline(
        home_root=home,
        requested_target=target,
        name="divergent-proof",
        open_editor=False,
        uuid_factory=_uuids(),
    )
    rebuild_index(
        workpad=created.workpad, project_id=created.project_id, gig_id=created.gig_id
    )
    (created.workpad / "gig.md").write_text("tampered\n", encoding="utf-8")
    with pytest.raises(JournalIndexError, match="divergence"):
        read_index(
            workpad=created.workpad,
            project_id=created.project_id,
            gig_id=created.gig_id,
        )


def test_semantic_index_tampering_is_reconciled_before_reads_and_doctor(
    tmp_path: Path,
) -> None:
    home, target = _configured(tmp_path)
    created = create_offline(
        home_root=home,
        requested_target=target,
        name="semantic-tamper-proof",
        open_editor=False,
        uuid_factory=_uuids(),
    )
    expected = rebuild_index(
        workpad=created.workpad, project_id=created.project_id, gig_id=created.gig_id
    )
    index_path = created.workpad / "state.sqlite"

    def tamper_index() -> None:
        connection = sqlite3.connect(index_path)
        try:
            payload = parse_json_bytes(
                connection.execute("SELECT payload FROM projection").fetchone()[0]
            )
            assert isinstance(payload, dict)
            payload["entries"] = []
            proposal = payload["proposal"]
            assert isinstance(proposal, dict)
            proposal["status"] = "approved"
            connection.execute(
                "UPDATE projection SET payload = ?", (canonical_json_bytes(payload),)
            )
            connection.commit()
        finally:
            connection.close()

    tamper_index()
    repaired = read_index(
        workpad=created.workpad, project_id=created.project_id, gig_id=created.gig_id
    )
    assert repaired.as_dict() == expected.as_dict()
    tamper_index()
    report = run_doctor(home)
    checks = {check.id: check for check in report.checks}
    assert checks["journal.index"].status == "PASS"

    runner = CliRunner()
    history = runner.invoke(
        cli,
        [
            "history",
            created.gig_id,
            "--target",
            str(target),
            "--home",
            str(home),
            "--json",
        ],
    )
    status = runner.invoke(
        cli,
        [
            "status",
            created.gig_id,
            "--target",
            str(target),
            "--home",
            str(home),
            "--json",
        ],
    )
    assert history.exit_code == 0, history.output
    assert status.exit_code == 0, status.output
    assert json.loads(history.output) == list(expected.entries)
    assert json.loads(status.output)["proposal_status"] == "proposed"

    connection = sqlite3.connect(index_path)
    try:
        repaired_payload = parse_json_bytes(
            connection.execute("SELECT payload FROM projection").fetchone()[0]
        )
    finally:
        connection.close()
    assert repaired_payload == expected.as_dict()


def test_offline_doctor_reports_authoritative_journal_and_index_health(
    tmp_path: Path,
) -> None:
    home, target = _configured(tmp_path)
    create_offline(
        home_root=home,
        requested_target=target,
        name="doctor-index-proof",
        open_editor=False,
        uuid_factory=_uuids(),
    )
    report = run_doctor(home)
    checks = {check.id: check for check in report.checks}
    assert checks["journal.index"].status == "PASS"
    assert checks["journal.index"].evidence_safe_to_share == ("managed_workpads=1",)


def test_read_commands_return_stable_json_without_a_target_delta(
    tmp_path: Path,
) -> None:
    home, target = _configured(tmp_path)
    created = create_offline(
        home_root=home,
        requested_target=target,
        name="read-surface-proof",
        open_editor=False,
        uuid_factory=_uuids(),
    )
    before = tuple(
        sorted(path.relative_to(target).as_posix() for path in target.rglob("*"))
    )
    runner = CliRunner()
    common = (created.gig_id, "--target", str(target), "--home", str(home), "--json")
    results = {
        command: runner.invoke(cli, [command, *common])
        for command in ("proposals", "status", "show", "history", "plan")
    }
    gigs = runner.invoke(
        cli,
        ["workpad", "list", "--target", str(target), "--home", str(home), "--json"],
    )
    failures = {
        name: result.output
        for name, result in {**results, "gigs": gigs}.items()
        if result.exit_code != 0
    }
    assert not failures, failures
    payloads = {name: json.loads(result.output) for name, result in results.items()}
    assert payloads["status"]["gig_id"] == created.gig_id
    assert payloads["status"]["proposal_status"] == "proposed"
    assert payloads["plan"]["authority"] == "proposed"
    assert payloads["history"][0]["sequence"] == 1
    assert payloads["proposals"]["proposal_id"] == created.proposal_id
    assert payloads["show"]["gig_id"] == created.gig_id
    gigs_payload = json.loads(gigs.output)
    assert gigs_payload["scope"]["kind"] == "project"
    assert gigs_payload["scope"]["project_id"] == created.project_id
    assert gigs_payload["entries"] == [
        {
            "gig_id": created.gig_id,
            "project_id": created.project_id,
            "title": "read-surface-proof",
            "status": "Proposed",
            "version": "Proposed",
        }
    ]
    assert gigs_payload["diagnostics"] == []
    after = tuple(
        sorted(path.relative_to(target).as_posix() for path in target.rglob("*"))
    )
    assert after == before
