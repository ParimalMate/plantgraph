"""Receive alarms over MQTT and store them in raw.

The broker may deliver a message more than once (QoS 1), but never loses one,
as long as we follow two rules:
  - We confirm a message only after its database transaction has committed.
  - We always connect with the same client id and a persistent session, so the
    broker keeps unconfirmed messages for us while we are away.
Double deliveries are harmless: event_id is unique in the raw table.
"""

import hashlib
import json
import logging
import queue
import time

import paho.mqtt.client as mqtt

log = logging.getLogger("plantgraph")


class AlarmReceiver:
    def __init__(self, run, settings: dict, host: str, port: int):
        self.run, self.settings = run, settings
        self.inbox: queue.Queue = queue.Queue()
        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=settings["client_id"],
            clean_session=False,
            manual_ack=True,
        )
        self.client.on_connect = self._on_connect
        self.client.on_message = lambda client, userdata, message: self.inbox.put(message)
        self.client.on_subscribe = lambda *args: self.inbox.put(None)  # we are ready
        self.client.connect(host, port)

    def _on_connect(self, client, userdata, flags, reason, properties) -> None:
        if reason.is_failure:
            log.error("MQTT broker refused the connection: %s", reason)
            return
        client.subscribe(self.settings["topic"], qos=1)

    def receive(self, idle_seconds: float) -> dict:
        """Store alarms until nothing has arrived for `idle_seconds` (0 = run forever)."""
        totals = {"received": 0, "new": 0}
        batch, batch_began = [], 0.0
        last_activity = time.monotonic()
        self.client.loop_start()
        try:
            while True:
                try:
                    message = self.inbox.get(timeout=0.1)
                    last_activity = time.monotonic()
                    if message is not None:
                        batch_began = batch_began if batch else last_activity
                        batch.append(message)
                except queue.Empty:
                    pass
                now = time.monotonic()
                full = len(batch) >= self.settings["batch_size"]
                waited = batch and now - batch_began >= self.settings["batch_seconds"]
                if full or waited:
                    totals["received"] += len(batch)
                    totals["new"] += self.save(batch)
                    batch = []
                if idle_seconds and not batch and now - last_activity >= idle_seconds:
                    return totals
        finally:
            self.client.disconnect()
            self.client.loop_stop()

    def save(self, batch: list) -> int:
        """Commit a batch first, and only then confirm it to the broker."""
        with self.run.conn.transaction():
            new = store_messages(
                self.run.conn,
                self.run.run_id,
                [(m.topic, m.payload.decode("utf-8", errors="replace")) for m in batch],
            )
        for message in batch:
            self.client.ack(message.mid, message.qos)
        return new


def forget_waiting_alarms(settings: dict, host: str, port: int) -> None:
    """Make the broker drop everything it keeps for us. Only for a fresh start."""
    # Connecting with a clean session replaces the stored one.
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2, client_id=settings["client_id"], clean_session=True
    )
    client.on_connect = lambda client, *args: client.disconnect()
    client.connect(host, port)
    client.loop_forever()  # returns once we are disconnected


def store_messages(conn, run_id: int, messages: list[tuple[str, str]]) -> int:
    """Insert alarm messages, skipping event ids we already have."""
    with conn.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO raw.alarm_messages (message_key, payload, topic, run_id)
               VALUES (%s, %s, %s, %s) ON CONFLICT (message_key) DO NOTHING""",
            # Postgres text cannot hold a zero character, so leave those out.
            [
                (message_key(text), text.replace("\0", ""), topic, run_id)
                for topic, text in messages
            ],
        )
        return cursor.rowcount


def message_key(payload: str) -> str:
    """The event_id. A message without one is identified by a hash of its text."""
    try:
        event_id = json.loads(payload)["event_id"]
        if isinstance(event_id, str) and event_id.strip():
            return event_id.strip()
    except (ValueError, KeyError, TypeError):
        pass
    return "hash:" + hashlib.sha256(payload.encode()).hexdigest()
