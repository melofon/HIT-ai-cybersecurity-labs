from __future__ import annotations

import re
import uuid
from typing import Any

import httpx

VND_KAFKA_V2 = "application/vnd.kafka.v2+json"
VND_KAFKA_JSON_V2 = "application/vnd.kafka.json.v2+json"

_MAX_OFFSET_RE = re.compile(
    r'redpanda_kafka_max_offset\{[^}]*redpanda_partition="(\d+)"[^}]*redpanda_topic="([^"]+)"[^}]*\}\s+([0-9.eE+-]+)'
)
_COMMITTED_OFFSET_RE = re.compile(
    r'redpanda_kafka_consumer_group_committed_offset\{[^}]*redpanda_group="([^"]+)"[^}]*redpanda_partition="(\d+)"[^}]*redpanda_topic="([^"]+)"[^}]*\}\s+([0-9.eE+-]+)'
)


class PandaproxyProducer:
    """Thin HTTP producer for Redpanda Pandaproxy (:8082)."""

    def __init__(self, base_url: str, timeout: float = 5.0):
        self.base_url = base_url.rstrip("/")
        self.client = httpx.Client(base_url=self.base_url, timeout=timeout)

    def produce(self, topic: str, payloads: list[dict[str, Any]], key_field: str | None = "host") -> dict[str, Any]:
        records = []
        for payload in payloads:
            rec: dict[str, Any] = {"value": payload}
            if key_field:
                event_obj = payload.get("event", payload)
                key_val = event_obj.get(key_field)
                if key_val is not None:
                    rec["key"] = str(key_val)
            records.append(rec)

        resp = self.client.post(
            f"/topics/{topic}",
            headers={"Content-Type": VND_KAFKA_JSON_V2, "Accept": VND_KAFKA_V2},
            json={"records": records},
        )
        resp.raise_for_status()
        return resp.json()

    def close(self) -> None:
        self.client.close()


class PandaproxyConsumer:
    """HTTP consumer-group client for Redpanda Pandaproxy (:8082) with exact lag via Admin API (:9644)."""

    def __init__(
        self,
        base_url: str,
        group_id: str,
        topic: str,
        *,
        admin_url: str = "http://localhost:9644",
        instance_prefix: str = "worker",
        auto_offset_reset: str = "latest",
        timeout: float = 10.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.admin_url = admin_url.rstrip("/")
        self.group_id = group_id
        self.topic = topic
        self.instance_id = f"{instance_prefix}-{uuid.uuid4().hex[:8]}"
        self.auto_offset_reset = auto_offset_reset
        self.client = httpx.Client(base_url=self.base_url, timeout=timeout)
        self.admin_client = httpx.Client(base_url=self.admin_url, timeout=3.0)
        self._instance_path = f"/consumers/{self.group_id}/instances/{self.instance_id}"
        self._connected = False
        self._last_offsets: dict[int, int] = {}

    def connect(self) -> None:
        # Redpanda Pandaproxy v2 requires auto.offset.reset=earliest and explicit commits (auto.commit.enable=false)
        create_resp = self.client.post(
            f"/consumers/{self.group_id}",
            headers={"Content-Type": VND_KAFKA_V2},
            json={
                "name": self.instance_id,
                "format": "json",
                "auto.offset.reset": "earliest",
                "auto.commit.enable": "false",
            },
        )
        create_resp.raise_for_status()

        sub_resp = self.client.post(
            f"{self._instance_path}/subscription",
            headers={"Content-Type": VND_KAFKA_V2},
            json={"topics": [self.topic]},
        )
        sub_resp.raise_for_status()
        self._connected = True

        # If caller asked for 'latest', fast-forward past any pre-existing records
        if self.auto_offset_reset == "latest":
            self._drain_existing()

    def _drain_existing(self) -> None:
        skipped = 0
        for _ in range(50):
            recs = self.poll_batch(timeout_ms=200, max_bytes=4_194_304)
            if not recs:
                break
            skipped += len(recs)
            self.commit()
        if skipped > 0:
            print(f"[{self.instance_id}] Fast-forwarded past {skipped} old records on '{self.topic}'", flush=True)

    def poll_batch(self, *, timeout_ms: int = 400, max_bytes: int = 1_048_576) -> list[dict[str, Any]]:
        if not self._connected:
            raise RuntimeError("Consumer is not connected. Call connect() first.")

        resp = self.client.get(
            f"{self._instance_path}/records",
            params={"timeout": timeout_ms, "max_bytes": max_bytes},
            headers={"Accept": VND_KAFKA_JSON_V2},
        )
        resp.raise_for_status()
        records: list[dict[str, Any]] = resp.json()
        for rec in records:
            p = int(rec.get("partition", 0))
            off = int(rec.get("offset", 0))
            if off > self._last_offsets.get(p, -1):
                self._last_offsets[p] = off
        return records

    def commit(self) -> None:
        if not self._connected:
            return
        resp = self.client.post(f"{self._instance_path}/offsets", headers={"Content-Type": VND_KAFKA_V2})
        resp.raise_for_status()

    def estimate_lag(self) -> int:
        """Read exact topic max_offset vs consumer group committed_offset from Redpanda Admin /public_metrics."""
        try:
            resp = self.admin_client.get("/public_metrics")
            if resp.status_code != 200:
                return 0
            text = resp.text
        except httpx.HTTPError:
            return 0

        max_offsets: dict[int, int] = {}
        for m in _MAX_OFFSET_RE.finditer(text):
            part, topic, val = int(m.group(1)), m.group(2), int(float(m.group(3)))
            if topic == self.topic:
                max_offsets[part] = val

        committed: dict[int, int] = {}
        for m in _COMMITTED_OFFSET_RE.finditer(text):
            grp, part, topic, val = m.group(1), int(m.group(2)), m.group(3), int(float(m.group(4)))
            if grp == self.group_id and topic == self.topic:
                committed[part] = val

        if not max_offsets:
            return 0

        total_lag = 0
        for part, high_wm in max_offsets.items():
            # Prefer live local offset if newer than committed metric, else group committed offset
            local_next = (self._last_offsets[part] + 1) if part in self._last_offsets else None
            comm_next = (committed[part] + 1) if part in committed else None
            if local_next is not None and comm_next is not None:
                cur = max(local_next, comm_next)
            elif local_next is not None:
                cur = local_next
            elif comm_next is not None:
                cur = comm_next
            else:
                cur = high_wm
            total_lag += max(0, high_wm - cur)
        return total_lag

    def close(self) -> None:
        if self._connected:
            try:
                self.client.delete(self._instance_path, headers={"Content-Type": VND_KAFKA_V2})
            except httpx.HTTPError:
                pass
            self._connected = False
        self.client.close()
        self.admin_client.close()
