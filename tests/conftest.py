"""Shared test setup: a real Postgres in Docker, and a small generated data set."""

import json
import os
import subprocess
import uuid

import pytest

from plantgraph.config import load_config
from plantgraph.db import connect, create_schema


def _use_current_docker_context() -> None:
    """Docker Desktop, Colima and others keep their socket in different places."""
    if "DOCKER_HOST" in os.environ:
        return
    result = subprocess.run(["docker", "context", "inspect"], capture_output=True, text=True)
    if result.returncode == 0:
        os.environ["DOCKER_HOST"] = json.loads(result.stdout)[0]["Endpoints"]["docker"]["Host"]
        os.environ.setdefault("TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE", "/var/run/docker.sock")


@pytest.fixture(scope="session")
def postgres_server():
    """One Postgres per test process, with our schema in a template database."""
    _use_current_docker_context()
    from testcontainers.community.postgres import PostgresContainer

    container = PostgresContainer("postgres:16.16", driver=None)
    # Test data may be lost in a power cut, so these make tests faster.
    container.with_command("postgres -c fsync=off -c full_page_writes=off -c timezone=UTC")
    with container:
        url = container.get_connection_url()
        with connect(url) as conn:
            conn.execute("CREATE DATABASE template_plantgraph")
        with connect(url.rsplit("/", 1)[0] + "/template_plantgraph") as conn:
            create_schema(conn)
        yield url


@pytest.fixture
def db_url(postgres_server):
    """A fresh, empty PlantGraph database for one test."""
    name = f"test_{uuid.uuid4().hex[:12]}"
    with connect(postgres_server) as conn:
        conn.execute(f"CREATE DATABASE {name} TEMPLATE template_plantgraph")
    yield postgres_server.rsplit("/", 1)[0] + f"/{name}"
    with connect(postgres_server) as conn:
        conn.execute(f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture
def conn(db_url):
    with connect(db_url) as connection:
        yield connection


@pytest.fixture
def config():
    return load_config()


@pytest.fixture(scope="session")
def small_data(tmp_path_factory):
    """The small profile, seed 42: (data folder, ground truth folder)."""
    from generator.build import generate

    root = tmp_path_factory.mktemp("small")
    generate("small", 42, root / "data", root / "truth")
    return root / "data" / "small-42", root / "truth" / "small-42"
