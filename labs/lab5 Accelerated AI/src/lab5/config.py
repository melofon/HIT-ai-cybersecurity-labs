from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


ENGINE_CHOICES = ("sklearn-single", "sklearn-batch", "treelite", "remote")

DEFAULT_USER_RPS = 5.0
DEFAULT_ATTACK_PERCENT = 30
DEFAULT_TRACE_RATE = 0.1

# Default SLA used by Streamlit (editable there) and by `lab5-export`
SLA_P95_E2E_MS = 1000.0
SLA_MAX_LAG = 500


@dataclass(frozen=True)
class Settings:
    pandaproxy_url: str
    kafka_bootstrap: str
    otlp_endpoint: str
    clickstack_ui_url: str
    clickstack_api_key: str
    clickhouse_url: str
    clickhouse_user: str
    clickhouse_password: str
    topic_1p: str
    topic_4p: str
    models_dir: Path
    locust_ui_url: str
    inference_server_url: str


def load_settings() -> Settings:
    load_dotenv(override=False)
    return Settings(
        pandaproxy_url=os.getenv("PANDAPROXY_URL", "http://127.0.0.1:8082").rstrip("/"),
        kafka_bootstrap=os.getenv("KAFKA_BOOTSTRAP", "127.0.0.1:9092"),
        otlp_endpoint=os.getenv("OTLP_ENDPOINT", "http://127.0.0.1:4318").rstrip("/"),
        clickstack_ui_url=os.getenv("CLICKSTACK_UI_URL", "http://127.0.0.1:8080").rstrip("/"),
        clickstack_api_key=os.getenv("CLICKSTACK_API_KEY", "").strip(),
        clickhouse_url=os.getenv("CLICKHOUSE_URL", "http://127.0.0.1:8123").rstrip("/"),
        clickhouse_user=os.getenv("CLICKHOUSE_USER", "api"),
        clickhouse_password=os.getenv("CLICKHOUSE_PASSWORD", "api"),
        topic_1p=os.getenv("LAB5_TOPIC_1P", "secops.raw.1p"),
        topic_4p=os.getenv("LAB5_TOPIC_4P", "secops.raw.4p"),
        models_dir=Path(os.getenv("LAB5_MODELS_DIR", "models")),
        locust_ui_url=os.getenv("LOCUST_UI_URL", "http://localhost:8089").rstrip("/"),
        inference_server_url=os.getenv("INFERENCE_SERVER_URL", "http://127.0.0.1:8095").rstrip("/"),
    )
