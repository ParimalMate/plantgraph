"""The command line: safe defaults, and the commands really work together."""

import sys

import pytest

from plantgraph import __main__ as cli
from tests.helpers import bulk, one

pytestmark = pytest.mark.integration


@pytest.fixture
def run(db_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", db_url)

    def command(*args):
        monkeypatch.setattr(sys, "argv", ["plantgraph", *map(str, args)])
        cli.main()

    return command


@pytest.mark.parametrize("answer", ["", "no", "y"])
def test_reset_keeps_the_data_unless_the_answer_is_yes(
    run, db_url, conn, small_data, config, monkeypatch, answer, capsys
):
    bulk(db_url, small_data[0], config)
    monkeypatch.setattr("builtins.input", lambda prompt: answer)
    with pytest.raises(SystemExit, match="Nothing was deleted"):
        run("reset-db")
    assert "WARNING" in capsys.readouterr().out
    assert one(conn, "SELECT count(*) FROM model.assets") == 103


def test_reset_without_a_terminal_deletes_nothing(run, conn, monkeypatch):
    conn.execute("INSERT INTO ops.run_log (command) VALUES ('something')")

    def no_terminal(prompt):
        raise EOFError

    monkeypatch.setattr("builtins.input", no_terminal)
    with pytest.raises(SystemExit):
        run("reset-db")
    assert one(conn, "SELECT count(*) FROM ops.run_log") == 1


def test_reset_after_yes_gives_an_empty_working_database(
    run, db_url, conn, small_data, config, monkeypatch
):
    bulk(db_url, small_data[0], config)
    monkeypatch.setattr("builtins.input", lambda prompt: "yes")
    run("reset-db")
    assert one(conn, "SELECT count(*) FROM model.assets") == 0
    bulk(db_url, small_data[0], config)
    assert one(conn, "SELECT count(*) FROM model.assets") == 103


def test_files_build_review_and_status_work_together(run, conn, small_data, capsys):
    run("files", small_data[0], "--readings")
    run("build")
    run("review", "list")
    listing = capsys.readouterr().out
    review_id = one(conn, "SELECT min(review_id) FROM ops.match_review")
    assert f"#{review_id} " in listing

    run("review", "approve", review_id)
    run("build")
    assert one(conn, "SELECT count(*) FROM model.relationships WHERE method = 'review'") == 1
    run("status")
    assert "linked, review" in capsys.readouterr().out


def test_review_problems_end_with_a_message_not_a_traceback(run):
    with pytest.raises(SystemExit, match="needs a review id"):
        run("review", "approve")
    with pytest.raises(SystemExit, match="does not exist"):
        run("review", "reject", 12345)


def test_missing_database_url_is_explained(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(sys, "argv", ["plantgraph", "status"])
    with pytest.raises(SystemExit, match="DATABASE_URL is not set"):
        cli.main()
