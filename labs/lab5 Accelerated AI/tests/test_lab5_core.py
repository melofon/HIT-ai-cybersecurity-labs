from __future__ import annotations

from pathlib import Path

import numpy as np
from starlette.testclient import TestClient

from lab5.consumer import decode
from lab5.engines import create_engine
from lab5.events import generate_event, map_mitre
from lab5.export import _histogram_quantile
from lab5.server import create_asgi_app
from lab5.telemetry import compute_health_level
from lab5.train import train_and_export


def test_event_generation_and_mitre_mapping() -> None:
    normal = generate_event(is_anomaly=False)
    assert normal["label_hint"] == 0
    assert map_mitre(normal, 0) == ("BENIGN", "NONE")

    attack = generate_event(is_anomaly=True)
    assert attack["label_hint"] == 1
    tactic, technique = map_mitre(attack, 1)
    assert tactic.startswith("TA")
    assert technique.startswith("T")


def test_train_export_and_treelite_equivalence(tmp_path: Path) -> None:
    meta = train_and_export(tmp_path, normal_count=400, anomaly_count=40, n_estimators=40, seed=7)
    assert (tmp_path / "iforest.tl").exists()
    assert meta["treelite_max_abs_diff"] < 1e-5
    assert meta["encoder_max_abs_diff"] < 1e-5

    batch = [generate_event(is_anomaly=(i % 4 == 0)) for i in range(16)]
    skl_batch = create_engine("sklearn-batch", tmp_path).score_batch(batch)
    tl_batch = create_engine("treelite", tmp_path).score_batch(batch)

    assert np.allclose(skl_batch.anomaly_scores, tl_batch.anomaly_scores, atol=1e-4)
    assert np.array_equal(skl_batch.predictions, tl_batch.predictions)


def test_dynamic_batch_server_endpoint(tmp_path: Path, monkeypatch) -> None:
    train_and_export(tmp_path, normal_count=400, anomaly_count=40, n_estimators=30, seed=7)
    monkeypatch.setenv("LAB5_MODELS_DIR", str(tmp_path))

    asgi = create_asgi_app(max_batch_size=32, max_wait_ms=5.0, nthread=1)
    with TestClient(asgi) as client:
        h = client.get("/health")
        assert h.status_code == 200
        assert h.json()["status"] == "ok"

        tl_engine = create_engine("treelite", tmp_path, nthread=1)
        events = [generate_event(is_anomaly=(i % 3 == 0)) for i in range(8)]
        expected = tl_engine.score_batch(events)
        features = tl_engine.encoder.transform_batch(events).tolist()

        r = client.post("/v1/infer", json={"features": features, "run_id": "unit_test"})
        assert r.status_code == 200
        body = r.json()
        assert np.allclose(body["anomaly_scores"], expected.anomaly_scores, atol=1e-4)
        assert body["predictions"] == expected.predictions.tolist()


def test_health_levels() -> None:
    assert compute_health_level(35.0, 10) == (0, "NORMAL")
    assert compute_health_level(75.0, 20) == (1, "HIGH_LOAD")
    assert compute_health_level(95.0, 50) == (2, "OVERLOADED")
    assert compute_health_level(20.0, 500) == (2, "OVERLOADED")


def test_decode_ignores_broken_messages() -> None:
    class Msg:
        def __init__(self, raw):
            self.raw = raw

        def value(self):
            return self.raw

    assert decode(Msg(b'{"event": {"a": 1}}')) == {"event": {"a": 1}}
    assert decode(Msg(b"not json")) == {}
    assert decode(Msg(b"[1, 2]")) == {}
    assert decode(Msg(None)) == {}


def test_histogram_quantile_interpolates() -> None:
    assert _histogram_quantile([10.0, 20.0], [0, 10, 0], 0.5) == 15.0
    assert _histogram_quantile([10.0, 20.0], [], 0.5) == 0.0


def test_event_latency_and_label_accounting():
    from types import SimpleNamespace
    from unittest.mock import Mock
    from lab5.worker import _record_telemetry_and_alerts

    telemetry = Mock()
    events = [generate_event(is_anomaly=value) for value in (True, False, True)]
    result = SimpleNamespace(predictions=np.array([1, 1, 0]), anomaly_scores=[0.2, 0.1, -0.2],
                             preprocess_ms=1, inference_ms=2)
    _record_telemetry_and_alerts(
        telemetry=telemetry, events_list=events, result=result,
        metas=[{"produced_ts_ms": ts} for ts in (100, 1190, 1199)],
        recv_ms=1200, done_ms=1210, active_run_id="demo", engine_name="treelite",
        attrs={"worker_id": "worker-1", "topic": "demo", "load_profile": "manual"},
    )
    assert [c.args[0] for c in telemetry.e2e_latency_ms.record.call_args_list] == [1110, 20, 11]
    alerts = [c.kwargs["attributes"] for c in telemetry.emit_alert_log.call_args_list]
    assert [a["lab5.late"] for a in alerts] == [True, False]
    assert [a["lab5.label"] for a in alerts] == ["attack", "benign"]
    assert telemetry.attacks_scored.add.call_args.args[0] == 2
    assert telemetry.true_positives.add.call_args.args[0] == 1


def test_course_verdict_and_detection_quality():
    from lab5.export import sla_status, detection_scores

    assert sla_status(1000, 500) == "PASS"
    assert sla_status(1001, 500) == sla_status(1000, 501) == "FAIL"
    assert sla_status(None, 0) == sla_status(1, np.nan) == "NO DATA"
    assert detection_scores(4, 3, 5) == dict(
        false_positives=2, missed_attacks=1, precision_pct=60.0, recall_pct=75.0
    )
    assert detection_scores(0, 0, 0)["recall_pct"] is None
    assert detection_scores(None, None, 3)["false_positives"] is None
