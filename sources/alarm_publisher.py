"""A stand-in for the alarm system: publishes the generated alarms over MQTT.

    python -m sources.alarm_publisher data/small-42 --repeat-every 50

QoS 1 means "at least once", so real brokers sometimes deliver a message twice.
--repeat-every 50 sends every 50th alarm twice, to make that happen on purpose.
"""

import argparse
import os
from pathlib import Path

import paho.mqtt.client as mqtt

TOPIC = "plant/alarms"


def publish(host: str, port: int, payloads: list[str], repeat_every: int = 0) -> int:
    """Send all messages and wait until the broker has confirmed each of them."""
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="alarm-system")
    client.max_inflight_messages_set(200)
    client.connect(host, port)
    client.loop_start()
    sent = []
    for number, payload in enumerate(payloads, start=1):
        copies = 2 if repeat_every and number % repeat_every == 0 else 1
        sent += [client.publish(TOPIC, payload, qos=1) for _ in range(copies)]
    for message in sent:
        message.wait_for_publish(timeout=60)
        if not message.is_published():
            raise RuntimeError("The broker did not confirm all alarms")
    client.disconnect()
    client.loop_stop()
    return len(sent)


def main() -> None:
    parser = argparse.ArgumentParser(description="Publish generated alarms over MQTT")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--repeat-every", type=int, default=0)
    args = parser.parse_args()
    lines = (args.folder / "alarms.jsonl").read_text().splitlines()
    host = os.environ.get("MQTT_HOST", "127.0.0.1")
    port = int(os.environ.get("MQTT_PORT", "1883"))
    sent = publish(host, port, lines, args.repeat_every)
    print(f"published {sent:,} messages ({len(lines):,} different alarms)")


if __name__ == "__main__":
    main()
