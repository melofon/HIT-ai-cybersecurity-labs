from __future__ import annotations

import json
import os
import random
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
import treelite
import treelite.gtil
import treelite.sklearn
import typer
from rich.console import Console
from rich.table import Table
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import IsolationForest
from sklearn.metrics import f1_score, precision_score, recall_score
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from lab5.config import load_settings
from lab5.engines import TreeliteEngine, create_engine
from lab5.events import (
    ALL_CITIES,
    ALL_DEVICES,
    CAT_FEATURES,
    EVENT_TYPES,
    FEATURE_COLS,
    NUM_FEATURES,
    FastFeatureEncoder,
    build_training_dataset,
    generate_event,
)

app = typer.Typer(help="Train IsolationForest, export Treelite (.tl), and benchmark CPU batch engines.")
console = Console()


def train_and_export(
    models_dir: Path,
    *,
    normal_count: int = 4000,
    anomaly_count: int = 350,
    n_estimators: int = 250,
    contamination: float = 0.08,
    seed: int = 42,
) -> dict[str, Any]:
    """Train IsolationForest pipeline, export Treelite (.tl), and verify exact score equivalence."""
    models_dir.mkdir(parents=True, exist_ok=True)

    df = build_training_dataset(normal_count=normal_count, anomaly_count=anomaly_count, seed=seed)
    x_df = df[FEATURE_COLS].copy()
    y = df["label_hint"].astype(int).to_numpy()

    preprocessor = ColumnTransformer(
        transformers=[
            (
                "cat",
                OneHotEncoder(
                    categories=[list(ALL_CITIES), list(ALL_DEVICES), list(EVENT_TYPES)],
                    handle_unknown="ignore",
                    sparse_output=False,
                    dtype=np.float32,
                ),
                list(CAT_FEATURES),
            ),
            ("num", StandardScaler(), list(NUM_FEATURES)),
        ]
    )

    iforest = IsolationForest(
        n_estimators=n_estimators,
        contamination=contamination,
        random_state=seed,
        n_jobs=1,
    )

    pipeline = Pipeline([("prep", preprocessor), ("iforest", iforest)])

    x_train, x_test, _, y_test = train_test_split(
        x_df, y, test_size=0.25, random_state=seed, stratify=y
    )

    pipeline.fit(x_train)

    pred_test = (pipeline.predict(x_test) == -1).astype(int)
    precision = float(precision_score(y_test, pred_test, zero_division=0))
    recall = float(recall_score(y_test, pred_test, zero_division=0))
    f1 = float(f1_score(y_test, pred_test, zero_division=0))

    scaler: StandardScaler = pipeline.named_steps["prep"].named_transformers_["num"]
    fast_encoder = FastFeatureEncoder(
        num_means=scaler.mean_.astype(np.float32),
        num_scales=scaler.scale_.astype(np.float32),
    )

    fitted_iforest: IsolationForest = pipeline.named_steps["iforest"]
    tl_model = treelite.sklearn.import_model(fitted_iforest)
    tl_path = models_dir / "iforest.tl"
    tl_model.serialize(str(tl_path))

    x_test_mat = np.asarray(pipeline.named_steps["prep"].transform(x_test), dtype=np.float32)
    skl_score_samples = fitted_iforest.score_samples(x_test_mat).reshape(-1)
    tl_raw = treelite.gtil.predict(tl_model, x_test_mat).reshape(-1)

    diff_pos = float(np.max(np.abs(skl_score_samples - tl_raw)))
    diff_neg = float(np.max(np.abs(skl_score_samples - (-tl_raw))))
    if diff_pos <= diff_neg:
        score_sign = 1.0
        max_abs_diff = diff_pos
    else:
        score_sign = -1.0
        max_abs_diff = diff_neg

    sample_events = x_test.head(64).to_dict(orient="records")
    fast_mat = fast_encoder.transform_batch(sample_events)
    skl_mat = np.asarray(pipeline.named_steps["prep"].transform(x_test.head(64)), dtype=np.float32)
    encoder_max_diff = float(np.max(np.abs(fast_mat - skl_mat)))

    joblib.dump(pipeline, models_dir / "iforest_pipeline.joblib")
    joblib.dump(fast_encoder, models_dir / "fast_encoder.joblib")

    meta = {
        "n_estimators": n_estimators,
        "contamination": contamination,
        "normal_count": normal_count,
        "anomaly_count": anomaly_count,
        "n_features": fast_encoder.n_features,
        "iforest_offset": float(fitted_iforest.offset_),
        "treelite_score_sign": score_sign,
        "treelite_max_abs_diff": max_abs_diff,
        "encoder_max_abs_diff": encoder_max_diff,
        "test_precision": round(precision, 4),
        "test_recall": round(recall, 4),
        "test_f1": round(f1, 4),
        "cpu_cores": os.cpu_count() or 1,
    }
    (models_dir / "model_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def run_offline_benchmark(
    models_dir: Path,
    batch_sizes: tuple[int, ...] = (1, 16, 64, 256, 1024),
    n_repeats: int = 5,
    seed: int = 123,
) -> pd.DataFrame:
    """Benchmark CPU engines across batch sizes (sklearn-single, sklearn-batch, treelite 1T, treelite MT)."""
    rng = random.Random(seed)
    max_batch = max(batch_sizes)
    pool = [generate_event(is_anomaly=(i % 5 == 0), rng=rng) for i in range(max_batch)]

    engine_configs = [
        ("sklearn-single", create_engine("sklearn-single", models_dir)),
        ("sklearn-batch", create_engine("sklearn-batch", models_dir)),
        ("treelite (1T)", TreeliteEngine(models_dir, nthread=1)),
        ("treelite (auto)", TreeliteEngine(models_dir, nthread=0)),
    ]

    rows: list[dict[str, Any]] = []
    for label, engine in engine_configs:
        engine.score_batch(pool[: min(16, max_batch)])

        for bsz in batch_sizes:
            if label == "sklearn-single" and bsz > 16:
                continue
            batch = pool[:bsz]
            prep_samples: list[float] = []
            inf_samples: list[float] = []
            reps = 2 if label == "sklearn-single" else n_repeats
            for _ in range(reps):
                res = engine.score_batch(batch)
                prep_samples.append(res.preprocess_ms)
                inf_samples.append(res.inference_ms)

            prep_ms = float(np.median(prep_samples))
            inf_ms = float(np.median(inf_samples))
            total_ms = prep_ms + inf_ms
            eps = (bsz / (total_ms / 1000.0)) if total_ms > 0 else 0.0

            rows.append(
                {
                    "engine": label,
                    "batch_size": bsz,
                    "preprocess_ms": round(prep_ms, 3),
                    "inference_ms": round(inf_ms, 3),
                    "total_ms": round(total_ms, 3),
                    "ms_per_event": round(total_ms / bsz, 4),
                    "throughput_eps": round(eps, 1),
                }
            )

    return pd.DataFrame(rows)


@app.command()
def main(
    n_estimators: int = typer.Option(250, help="Number of trees in IsolationForest"),
    contamination: float = typer.Option(0.08, help="Expected anomaly ratio in training data"),
    benchmark: bool = typer.Option(True, help="Run offline batch benchmark after training"),
) -> None:
    settings = load_settings()
    console.print(f"[bold cyan]Training IsolationForest ({n_estimators} trees)...[/bold cyan]")
    meta = train_and_export(
        settings.models_dir,
        n_estimators=n_estimators,
        contamination=contamination,
    )

    console.print(f"[green]Done![/green] Saved artifacts to [bold]{settings.models_dir.resolve()}[/bold]")
    console.print(
        f"Test F1={meta['test_f1']:.4f} (P={meta['test_precision']:.4f}, R={meta['test_recall']:.4f}) | "
        f"Treelite max_abs_diff={meta['treelite_max_abs_diff']:.2e} | CPU cores={meta['cpu_cores']}"
    )

    if benchmark:
        console.print("\n[bold cyan]Running offline CPU batch benchmark...[/bold cyan]")
        df = run_offline_benchmark(settings.models_dir)
        table = Table(title="Offline CPU Acceleration Benchmark (median)")
        for col in ["engine", "batch_size", "preprocess_ms", "inference_ms", "ms_per_event", "throughput_eps"]:
            table.add_column(col, justify="right" if col != "engine" else "left")
        for _, r in df.iterrows():
            table.add_row(
                str(r["engine"]),
                str(int(r["batch_size"])),
                f"{r['preprocess_ms']:.2f}",
                f"{r['inference_ms']:.2f}",
                f"{r['ms_per_event']:.4f}",
                f"{r['throughput_eps']:,.1f}",
            )
        console.print(table)


if __name__ == "__main__":
    app()
