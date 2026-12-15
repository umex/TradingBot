"""
The Dockerfile and the daemon have to agree on the address, the port and the
command. CI builds and runs the image; these catch a mismatch without Docker.
"""

import re
from pathlib import Path

import pytest

import cli
from engine.api import DEFAULT_HOST, DEFAULT_PORT

DOCKERFILE = (Path(__file__).parent.parent / "Dockerfile").read_text()


def instruction(name):
    """The arguments of the Dockerfile instruction `name`, which must appear once (continuation lines joined)."""
    joined = DOCKERFILE.replace("\\\n", " ")
    found = re.findall(rf"^{name}\s+(.+)$", joined, flags=re.MULTILINE)
    assert len(found) == 1, f"expected one {name} in the Dockerfile, found {found}"
    return found[0]


@pytest.fixture
def no_host_variable(monkeypatch):
    monkeypatch.delenv(cli.HOST_VARIABLE, raising=False)


def test_daemon_listens_on_loopback_by_default(no_host_variable):
    assert cli.parse_args(["daemon"]).host == DEFAULT_HOST


def test_the_image_makes_the_daemon_listen_on_every_address(no_host_variable, monkeypatch):
    # Without this, the daemon would listen on the container's own 127.0.0.1 and a published port would reach nothing
    value = re.search(rf"^ENV {cli.HOST_VARIABLE}=(\S+)$", DOCKERFILE, flags=re.MULTILINE).group(1)
    monkeypatch.setenv(cli.HOST_VARIABLE, value)

    assert cli.parse_args(["daemon"]).host == "0.0.0.0"


def test_host_flag_still_wins_over_the_variable(monkeypatch):
    monkeypatch.setenv(cli.HOST_VARIABLE, "0.0.0.0")

    assert cli.parse_args(["daemon", "--host", "127.0.0.1"]).host == "127.0.0.1"


def test_exposed_and_health_checked_port_is_the_daemon_default():
    assert instruction("EXPOSE") == str(DEFAULT_PORT)
    assert f"127.0.0.1:{DEFAULT_PORT}/v1/health" in instruction("HEALTHCHECK")


def test_the_image_runs_the_daemon_through_the_installed_command():
    assert instruction("ENTRYPOINT") == '["tradingbot"]'
    assert instruction("CMD") == '["daemon"]'
