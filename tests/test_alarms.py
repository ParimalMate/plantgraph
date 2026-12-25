"""Alarms over a real MQTT broker: none lost, none twice."""

import json
from pathlib import Path

import pytest

from plantgraph.__main__ import main
from plantgraph.build import build_model
from plantgraph.db import start_run
from plantgraph.extract_alarms import AlarmReceiver, message_key, store_messages
from sources.alarm_publisher import publish
from tests.helpers import one

CONF = Path(__file__).parent.parent / "docker" / "mosquitto.conf"


def alarm(number, **changes):
    record = {
        "event_id": f"ALM-{number}",
        "ts": "2026-11-01T10:00:00Z",
        "tag": "PT-92531",
        "area": "23",
        "severity": "HIGH",
        "message": "Pressure high",
    }
    return json.dumps({**record, **changes})


# --- Without a broker ---


def test_event_id_identifies_an_alarm():
    assert message_key(alarm(1)) == "ALM-1"
    assert message_key(alarm(1)) == message_key(alarm(1, message="other text"))


@pytest.mark.parametrize("payload", ["not json", "[1, 2]", '"text"', "{}", '{"event_id": ""}', ""])
def test_alarm_without_an_id_is_identified_by_its_text(payload):
    assert message_key(payload).startswith("hash:")
    assert message_key(payload) == message_key(payload)
    assert message_key(payload) != message_key(payload + " ")


@pytest.mark.integration
def test_unreadable_alarms_are_quarantined_and_the_rest_loads(db_url, conn, config):
    bad = [
        "not json at all",
        "[1, 2, 3]",
        alarm(2, ts="yesterday-ish"),
        alarm(3, tag=" "),
        alarm(4, severity=None),
        json.dumps({"ts": "2026-11-01T10:00:00Z", "tag": "PT-1", "severity": "LOW"}),
    ]
    for _ in range(2):
        with start_run(db_url, "test") as run:
            store_messages(run.conn, run.run_id, [("plant/alarms", p) for p in [alarm(1), *bad]])
            build_model(run, config)
        assert [r["event_id"] for r in conn.execute("SELECT event_id FROM model.events")] == [
            "ALM-1"
        ]
        rows = conn.execute("SELECT * FROM ops.quarantine").fetchall()
        assert len(rows) == len(bad)
        assert {r["check_name"] for r in rows} == {"invalid_format"}
        assert {r["record"]["payload"] for r in rows} == set(bad), "kept as received"


# --- With a broker ---


@pytest.fixture(scope="module")
def broker():
    from tests.conftest import _use_current_docker_context

    _use_current_docker_context()
    from testcontainers.core.container import DockerContainer
    from testcontainers.core.wait_strategies import LogMessageWaitStrategy

    container = (
        DockerContainer("eclipse-mosquitto:2")
        .with_exposed_ports(1883)
        .with_volume_mapping(str(CONF), "/mosquitto/config/mosquitto.conf", "ro")
        .waiting_for(LogMessageWaitStrategy("running"))
    )
    with container:
        yield container.get_container_host_ip(), int(container.get_exposed_port(1883))


@pytest.fixture
def mqtt_settings(config, request):
    """Each test is a different client, so the broker keeps their queues apart."""
    topic_client = f"test-{abs(hash(request.node.name))}"
    return {**config["mqtt"], "client_id": topic_client, "batch_seconds": 0.2}


def receive(db_url, settings, broker):
    with start_run(db_url, "alarms") as run:
        return AlarmReceiver(run, settings, *broker).receive(idle_seconds=1)


@pytest.mark.integration
def test_alarms_sent_while_we_were_away_are_delivered(db_url, conn, mqtt_settings, broker):
    receive(db_url, mqtt_settings, broker)  # the broker now knows us
    publish(*broker, [alarm(n) for n in range(30)])
    assert receive(db_url, mqtt_settings, broker) == {"received": 30, "new": 30}
    assert receive(db_url, mqtt_settings, broker) == {"received": 0, "new": 0}, "all confirmed"


@pytest.mark.integration
def test_message_delivered_twice_is_stored_once(db_url, conn, mqtt_settings, broker):
    receive(db_url, mqtt_settings, broker)
    publish(*broker, [alarm(n) for n in range(20)], repeat_every=4)
    assert receive(db_url, mqtt_settings, broker) == {"received": 25, "new": 20}
    assert one(conn, "SELECT count(*) FROM raw.alarm_messages") == 20


@pytest.mark.integration
def test_more_alarms_than_the_default_broker_limits(db_url, conn, mqtt_settings, broker):
    """Mosquitto by default queues 1,000 messages and sends 20 before an answer."""
    receive(db_url, mqtt_settings, broker)
    publish(*broker, [alarm(n) for n in range(3000)])
    receive(db_url, mqtt_settings, broker)
    assert one(conn, "SELECT count(*) FROM raw.alarm_messages") == 3000


@pytest.mark.integration
def test_failed_database_write_is_not_confirmed_so_nothing_is_lost(
    db_url, conn, mqtt_settings, broker, monkeypatch
):
    from plantgraph import extract_alarms

    receive(db_url, mqtt_settings, broker)
    publish(*broker, [alarm(n) for n in range(10)])

    real_store = extract_alarms.store_messages

    def stores_then_fails(*args):
        real_store(*args)
        raise RuntimeError("database went away")

    monkeypatch.setattr(extract_alarms, "store_messages", stores_then_fails)
    with pytest.raises(RuntimeError, match="went away"):
        receive(db_url, mqtt_settings, broker)
    assert one(conn, "SELECT count(*) FROM raw.alarm_messages") == 0

    monkeypatch.setattr(extract_alarms, "store_messages", real_store)
    assert receive(db_url, mqtt_settings, broker) == {"received": 10, "new": 10}


@pytest.mark.integration
def test_crash_after_commit_but_before_confirming_does_not_duplicate(
    db_url, conn, mqtt_settings, broker, monkeypatch
):
    receive(db_url, mqtt_settings, broker)
    publish(*broker, [alarm(n) for n in range(10)])

    def dies(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr("paho.mqtt.client.Client.ack", dies)
    with pytest.raises(KeyboardInterrupt):
        receive(db_url, mqtt_settings, broker)
    assert one(conn, "SELECT count(*) FROM raw.alarm_messages") == 10, "already committed"

    monkeypatch.undo()
    assert receive(db_url, mqtt_settings, broker) == {"received": 10, "new": 0}
    assert one(conn, "SELECT count(*) FROM raw.alarm_messages") == 10


@pytest.mark.integration
def test_a_fresh_start_does_not_receive_alarms_of_older_data(
    db_url, conn, mqtt_settings, broker, monkeypatch
):
    """The broker keeps alarms for us, also those sent for another data set."""
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("MQTT_HOST", broker[0])
    monkeypatch.setenv("MQTT_PORT", str(broker[1]))
    monkeypatch.setattr("plantgraph.__main__.load_config", lambda: {"mqtt": mqtt_settings})
    monkeypatch.setattr(
        "sys.argv", ["plantgraph", "alarms", "--idle-seconds", "1", "--discard-waiting"]
    )
    receive(db_url, mqtt_settings, broker)
    publish(*broker, [alarm(n, message="old data") for n in range(10)])
    main()
    assert one(conn, "SELECT count(*) FROM raw.alarm_messages") == 0

    publish(*broker, [alarm(n, message="new data") for n in range(5)])
    assert receive(db_url, mqtt_settings, broker) == {"received": 5, "new": 5}
    assert one(conn, "SELECT count(*) FROM raw.alarm_messages WHERE payload LIKE '%new data%'") == 5


@pytest.mark.integration
def test_batch_size_fits_the_broker_limit(config):
    """A larger batch could never fill up, and would wait for its time limit."""
    limits = dict(line.split() for line in CONF.read_text().splitlines() if line and line[0] != "#")
    assert config["mqtt"]["batch_size"] <= int(limits["max_inflight_messages"])
    assert int(limits["max_queued_messages"]) >= 20_000
