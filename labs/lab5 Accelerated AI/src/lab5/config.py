from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    pandaproxy_url: str
    redpanda_admin_url: str
    otlp_endpoint: str
    clickstack_ui_url: str
    clickstack_api_key: str
    clickhouse_url: str
    clickhouse_user: str
    clickhouse_password: str
    topic_1p: str
    topic_4p: str
    alerts_topic: str
    models_dir: Path
    locust_ui_url: str
    inference_server_url: str


def load_settings() -> Settings:
    load_dotenv(override=False)
    return Settings(
        pandaproxy_url=os.getenv("PANDAPROXY_URL", "http://localhost:8082").rstrip("/"),
        redpanda_admin_url=os.getenv("REDPANDA_ADMIN_URL", "http://localhost:9644").rstrip("/"),
        otlp_endpoint=os.getenv("OTLP_ENDPOINT", "http://localhost:4318").rstrip("/"),
        clickstack_ui_url=os.getenv("CLICKSTACK_UI_URL", "http://localhost:8080").rstrip("/"),
        clickstack_api_key=os.getenv("CLICKSTACK_API_KEY", "").strip(),
        clickhouse_url=os.getenv("CLICKHOUSE_URL", "http://localhost:8123").rstrip("/"),
        clickhouse_user=os.getenv("CLICKHOUSE_USER", "api"),
        clickhouse_password=os.getenv("CLICKHOUSE_PASSWORD", "api"),
        topic_1p=os.getenv("LAB5_TOPIC_1P", "secops.raw.1p"),
        topic_4p=os.getenv("LAB5_TOPIC_4P", "secops.raw.4p"),
        alerts_topic=os.getenv("LAB5_ALERTS_TOPIC", "secops.alerts"),
        models_dir=Path(os.getenv("LAB5_MODELS_DIR", "models")),
        locust_ui_url=os.getenv("LOCUST_UI_URL", "http://localhost:8089").rstrip("/"),
        inference_server_url=os.getenv("INFERENCE_SERVER_URL", "http://localhost:8095").rstrip("/"),
    )
