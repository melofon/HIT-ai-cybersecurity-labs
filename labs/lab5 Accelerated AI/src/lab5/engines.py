from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import joblib
import numpy as np
import pandas as pd
import treelite
import treelite.gtil

from lab5.events import FEATURE_COLS, FastFeatureEncoder
from lab5.telemetry import inject_trace_context


@dataclass
class BatchInferenceResult:
    anomaly_scores: np.ndarray  # higher => more anomalous (-decision_function)
    predictions: np.ndarray     # 1 = anomaly, 0 = normal
    preprocess_ms: float
    inference_ms: float


def load_model_artifacts(models_dir: Path) -> tuple[Any, Any, FastFeatureEncoder, dict[str, Any]]:
    pipeline_path = models_dir / "iforest_pipeline.joblib"
    encoder_path = models_dir / "fast_encoder.joblib"
    meta_path = models_dir / "model_meta.json"

    if not pipeline_path.exists() or not encoder_path.exists() or not meta_path.exists():
        raise FileNotFoundError(
            f"Model artifacts not found in '{models_dir.resolve()}'. "
            "Run `uv run lab5-train` (or train in Streamlit Tab 1) first."
        )

    pipeline = joblib.load(pipeline_path)
    iforest = pipeline.named_steps["iforest"]
    encoder: FastFeatureEncoder = joblib.load(encoder_path)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    return pipeline, iforest, encoder, meta


class AnomalyEngine(ABC):
    name: str = "base"

    @abstractmethod
    def score_batch(self, events: list[dict[str, Any]], *, run_id: str = "auto") -> BatchInferenceResult:
        """Score a batch of raw event dicts and return timings + scores."""

    def close(self) -> None:
        return None


class SklearnSingleEngine(AnomalyEngine):
    """
    Stage 0 — Naive Baseline:
    Processes events 1-by-1 through pandas DataFrame + sklearn Pipeline,
    calling both decision_function() and predict() (classic anti-pattern).
    """

    name = "sklearn-single"

    def __init__(self, models_dir: Path):
        self.pipeline, _, _, _ = load_model_artifacts(models_dir)

    def score_batch(self, events: list[dict[str, Any]], *, run_id: str = "auto") -> BatchInferenceResult:
        n = len(events)
        scores = np.empty(n, dtype=np.float32)
        preds = np.empty(n, dtype=np.int8)
        prep_ms = 0.0
        inf_ms = 0.0

        for i, ev in enumerate(events):
            t0 = time.perf_counter()
            row_df = pd.DataFrame(
                [
                    {
                        "city": ev.get("city"),
                        "device": ev.get("device"),
                        "event_type": ev.get("event_type"),
                        "hour": int(ev.get("hour", 0)),
                        "failed_logins_1h": int(ev.get("failed_logins_1h", 0)),
                        "success": int(ev.get("success", 0)),
                        "bytes_out_kb": float(ev.get("bytes_out_kb", 0.0)),
                        "encoded_cmd": int(ev.get("encoded_cmd", 0)),
                    }
                ],
                columns=FEATURE_COLS,
            )
            t1 = time.perf_counter()
            dec = float(self.pipeline.decision_function(row_df)[0])
            pred = int(self.pipeline.predict(row_df)[0] == -1)
            t2 = time.perf_counter()

            scores[i] = -dec
            preds[i] = pred
            prep_ms += (t1 - t0) * 1000.0
            inf_ms += (t2 - t1) * 1000.0

        return BatchInferenceResult(
            anomaly_scores=scores,
            predictions=preds,
            preprocess_ms=prep_ms,
            inference_ms=inf_ms,
        )


class SklearnBatchEngine(AnomalyEngine):
    """
    Stage 1 — Vectorized Micro-Batching:
    Fast float32 NumPy feature encoding + single batched score_samples() call.
    """

    name = "sklearn-batch"

    def __init__(self, models_dir: Path):
        _, self.iforest, self.encoder, _ = load_model_artifacts(models_dir)
        self.offset = float(self.iforest.offset_)

    def score_batch(self, events: list[dict[str, Any]], *, run_id: str = "auto") -> BatchInferenceResult:
        t0 = time.perf_counter()
        x = self.encoder.transform_batch(events)
        t1 = time.perf_counter()
        decision = self.iforest.score_samples(x) - self.offset
        scores = (-decision).astype(np.float32)
        preds = (decision < 0.0).astype(np.int8)
        t2 = time.perf_counter()

        return BatchInferenceResult(
            anomaly_scores=scores,
            predictions=preds,
            preprocess_ms=(t1 - t0) * 1000.0,
            inference_ms=(t2 - t1) * 1000.0,
        )


class TreeliteEngine(AnomalyEngine):
    """
    Stage 2 — Compiled C++ Tree Inference (CPU, Windows/macOS/Linux):
    Loads universal Treelite checkpoint (.tl) and runs Treelite GTIL.
    """

    name = "treelite"

    def __init__(self, models_dir: Path, nthread: int = 0):
        _, _, self.encoder, self.meta = load_model_artifacts(models_dir)
        tl_path = models_dir / "iforest.tl"
        if not tl_path.exists():
            raise FileNotFoundError(
                f"Treelite checkpoint not found at '{tl_path.resolve()}'. Run `uv run lab5-train` first."
            )
        self.tl_model = treelite.Model.deserialize(str(tl_path))
        self.offset = float(self.meta["iforest_offset"])
        self.score_sign = float(self.meta.get("treelite_score_sign", 1.0))
        self.nthread = nthread

    def score_batch(self, events: list[dict[str, Any]], *, run_id: str = "auto") -> BatchInferenceResult:
        t0 = time.perf_counter()
        x = self.encoder.transform_batch(events)
        t1 = time.perf_counter()
        raw = treelite.gtil.predict(self.tl_model, x, nthread=self.nthread).reshape(-1)
        score_samples = self.score_sign * raw
        decision = score_samples - self.offset
        scores = (-decision).astype(np.float32)
        preds = (decision < 0.0).astype(np.int8)
        t2 = time.perf_counter()

        return BatchInferenceResult(
            anomaly_scores=scores,
            predictions=preds,
            preprocess_ms=(t1 - t0) * 1000.0,
            inference_ms=(t2 - t1) * 1000.0,
        )


class RemoteBatchServerEngine(AnomalyEngine):
    """
    Stage 5 — Decoupled Dynamic Batching Inference Server (mini-Triton pattern):
    Worker only runs feature encoding and sends vectors via HTTP to `lab5-server`,
    which dynamically batches concurrent worker requests through Treelite.
    """

    name = "remote"

    def __init__(self, models_dir: Path, server_url: str = "http://127.0.0.1:8095"):
        _, _, self.encoder, _ = load_model_artifacts(models_dir)
        self.server_url = server_url.rstrip("/")
        self.client = httpx.Client(base_url=self.server_url, timeout=10.0)
        # The server needs a few seconds to load the model, so wait for it before giving up
        deadline = time.perf_counter() + 20.0
        while True:
            try:
                self.client.get("/health", timeout=2.0).raise_for_status()
                break
            except httpx.HTTPError as exc:
                if time.perf_counter() > deadline:
                    self.client.close()
                    raise RuntimeError(
                        f"No answer from the inference server at {self.server_url}. "
                        "Start it in another terminal with `uv run lab5-server` and wait for READY."
                    ) from exc
                time.sleep(0.5)

    def score_batch(self, events: list[dict[str, Any]], *, run_id: str = "auto") -> BatchInferenceResult:
        t0 = time.perf_counter()
        x = self.encoder.transform_batch(events)
        t1 = time.perf_counter()

        headers = inject_trace_context()
        resp = self.client.post(
            "/v1/infer",
            headers=headers,
            json={"features": x.tolist(), "run_id": run_id},
        )
        resp.raise_for_status()
        data = resp.json()
        scores = np.asarray(data["anomaly_scores"], dtype=np.float32)
        preds = np.asarray(data["predictions"], dtype=np.int8)
        t2 = time.perf_counter()

        return BatchInferenceResult(
            anomaly_scores=scores,
            predictions=preds,
            preprocess_ms=(t1 - t0) * 1000.0,
            inference_ms=(t2 - t1) * 1000.0,
        )

    def close(self) -> None:
        self.client.close()


ENGINE_CHOICES = ("sklearn-single", "sklearn-batch", "treelite", "remote")


def create_engine(
    engine_name: str,
    models_dir: Path,
    *,
    nthread: int = 0,
    server_url: str = "http://127.0.0.1:8095",
) -> AnomalyEngine:
    key = engine_name.strip().lower()
    if key == "sklearn-single":
        return SklearnSingleEngine(models_dir)
    if key == "sklearn-batch":
        return SklearnBatchEngine(models_dir)
    if key == "treelite":
        return TreeliteEngine(models_dir, nthread=nthread)
    if key == "remote":
        return RemoteBatchServerEngine(models_dir, server_url=server_url)
    raise ValueError(f"Unknown engine '{engine_name}'. Choose from: {', '.join(ENGINE_CHOICES)}")
