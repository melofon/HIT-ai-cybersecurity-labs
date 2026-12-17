"""Kafka consumer-group client used by the AI workers.

Locust *produces* over HTTP (Pandaproxy :8082), workers *consume* over the native Kafka protocol (:9092).
Consuming through Pandaproxy does not scale: all HTTP clients share one internal broker connection,
so several long-polling consumers block each other and the producers.
"""

from __future__ import annotations

import json
import time
from typing import Any

from confluent_kafka import Consumer, KafkaException, TopicPartition


def _client_config(bootstrap: str, group_id: str) -> dict[str, Any]:
    return {
        "bootstrap.servers": bootstrap,
        "group.id": group_id,
        "enable.auto.commit": False,
        "auto.offset.reset": "earliest",
        # Docker Desktop publishes ports on IPv4; "localhost" may resolve to ::1 first on Windows
        "broker.address.family": "v4",
    }


def start_group_at_end(bootstrap: str, group_id: str, topic: str) -> int:
    """Commit the current end of every partition, so a new run never sees events of earlier runs."""
    consumer = Consumer(_client_config(bootstrap, group_id))
    try:
        metadata = consumer.list_topics(topic, timeout=10).topics[topic]
        if metadata.error is not None or not metadata.partitions:
            raise RuntimeError(f"Topic '{topic}' does not exist. Use secops.raw.1p or secops.raw.4p.")
        ends = [
            TopicPartition(topic, p, consumer.get_watermark_offsets(TopicPartition(topic, p), timeout=10)[1])
            for p in metadata.partitions
        ]
        consumer.commit(offsets=ends, asynchronous=False)
        return len(ends)
    except KafkaException as exc:
        raise RuntimeError(
            f"Cannot reach Redpanda at {bootstrap}. Start it with `docker compose up -d` and wait until it is healthy."
        ) from exc
    finally:
        consumer.close()


class StreamConsumer:
    """Member of a consumer group. Offsets are committed only after a batch has been processed."""

    def __init__(self, bootstrap: str, group_id: str, topic: str):
        self._consumer = Consumer(_client_config(bootstrap, group_id))
        self._topic = topic
        self._next_offset: dict[int, int] = {}  # partition -> first offset not processed yet
        self._assigned = False
        self._buffer: list[Any] = []

    def connect(self, timeout_s: float = 15.0) -> list[int]:
        """Join the group and return the assigned partitions (empty when there are more workers than partitions)."""
        self._consumer.subscribe([self._topic], on_assign=self._on_assign, on_revoke=self._on_revoke)
        deadline = time.perf_counter() + timeout_s
        while not self._assigned and time.perf_counter() < deadline:
            msg = self._consumer.poll(0.2)
            if msg is not None and msg.error() is None:
                self._buffer.append(msg)
        if not self._assigned:
            raise TimeoutError(f"Timed out joining the consumer group for {self._topic}")
        return sorted(self._next_offset)

    def _on_assign(self, consumer, partitions) -> None:
        # An empty assignment is valid when workers outnumber partitions.
        self._assigned = True
        if not partitions:
            return
        for tp in consumer.committed(partitions, timeout=10):
            self._next_offset[tp.partition] = max(0, tp.offset)

    def _on_revoke(self, consumer, partitions) -> None:
        self._assigned = False
        for tp in partitions:
            self._next_offset.pop(tp.partition, None)

    def poll_batch(self, max_events: int, *, timeout_s: float = 0.2, linger_s: float = 0.01) -> list[Any]:
        """Wait for a first message, then take whatever else is available (up to max_events)."""
        msgs, self._buffer = self._buffer[:max_events], self._buffer[max_events:]
        if not msgs:
            first = self._consumer.poll(timeout_s)
            if first is None:
                return []
            msgs = [first]
        if len(msgs) < max_events:
            msgs += self._consumer.consume(max_events - len(msgs), timeout=linger_s)
        return [m for m in msgs if m.error() is None]

    def commit(self, msgs: list[Any]) -> None:
        ends: dict[int, int] = {}
        for m in msgs:
            ends[m.partition()] = max(ends.get(m.partition(), 0), m.offset() + 1)
        # A partition may have moved to another worker while the batch was being processed
        ends = {p: off for p, off in ends.items() if p in self._next_offset}
        if ends:
            self._next_offset.update(ends)
            self._consumer.commit(
                offsets=[TopicPartition(self._topic, p, off) for p, off in ends.items()], asynchronous=True
            )

    def lag(self, *, strict: bool = False) -> int:
        """Events waiting in the partitions owned by THIS worker. Sum over workers = backlog of the topic."""
        total = 0
        for partition, next_offset in list(self._next_offset.items()):
            try:
                _, high = self._consumer.get_watermark_offsets(TopicPartition(self._topic, partition), timeout=2)
            except KafkaException:
                if strict:
                    raise
                continue
            total += max(0, high - next_offset)
        return total

    def close(self) -> None:
        self._consumer.close()


def decode(msg: Any) -> dict[str, Any]:
    try:
        value = json.loads(msg.value() or b"{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}
