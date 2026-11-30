"""What the host (`gigai.cli`) hands the gig layer: its home root and the `eval` verbs, and the refusal when the host is absent."""

from __future__ import annotations

from click.testing import CliRunner

from gigai import cli as host
from gigai.evals.verbs import eval_verbs
from gigai.gigs.cli import gig_group
from gigai.gigs.loader import LazyGig
from gigai.setup import default_home_root


def test_the_host_mounts_every_gig_with_its_home_root_and_the_eval_verbs():
    gigs = [command for command in host.cli.commands.values() if isinstance(command, LazyGig)]

    assert {command.name for command in gigs} >= {"scout"}
    for command in gigs:
        assert command._home_root is default_home_root
        assert command._eval_verbs is eval_verbs


def test_gig_check_on_a_group_the_host_did_not_mount_says_so_and_does_not_crash(tmp_path):
    result = CliRunner().invoke(gig_group, ["check", str(tmp_path)], prog_name="gigai gig")

    assert result.exit_code == 2
    assert "runs under the gigai CLI" in result.output
    assert "KeyError" not in result.output
