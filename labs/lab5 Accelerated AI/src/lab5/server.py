from __future__ import annotations

import asyncio
import os
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import treelite
import treelite.gtil
import typer
import uvicorn
from opentelemetry.trace import SpanKind
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from lab5.config import load_settings
from lab5.engines import load_model_artifacts
from lab5.telemetry import extract_trace_context, init_telemetry

app = typer.Typer(help="Run Lab 5 Dynamic Batching Inference Server (CPU mini-Triton using Treelite).")


@dataclass
class _InferItem:
    matrix: np.ndarray
    enqueue_t: float
    traceparent: str
    run_id: str
    future: asyncio.Future


class DynamicBatchInferenceService:
    """
    Lightweight Dynamic Batching Model Server (mini-Triton pattern):
    Coalesces concurrent HTTP requests from multiple workers into a single
    vectorized Treelite GTIL batch within `max_wait_ms` or `max_batch_size`.
    """

    def __init__(self, *, max_batch_size: int = 64, max_wait_ms: float = 15.0, nthread: int = 0):
        self.settings = load_settings()
        _, _, _, self.meta = load_model_artifacts(self.settings.models_dir)
        tl_path = self.settings.models_dir / "iforest.tl"
        if not tl_path.exists():
            raise FileNotFoundError(f"Treelite checkpoint not found at '{tl_path.resolve()}'. Run `uv run lab5-train` first.")

        self.tl_model = treelite.Model.deserialize(str(tl_path))
        self.offset = float(self.meta["iforest_offset"])
        self.score_sign = float(self.meta.get("treelite_score_sign", 1.0))
        self.max_batch_size = max(1, max_batch_size)
        self.max_wait_s = max(0.001, max_wait_ms / 1000.0)
        self.nthread = nthread

        self.telemetry = init_telemetry(
            self.settings,
            service_name="lab5-inference-server",
            sample_rate=1.0,
            metric_export_interval_ms=2000,
        )
        self.dyn_batch_hist = self.telemetry.meter.create_histogram(
            "lab5.server.dynamic_batch_size", unit="1", description="Rows per dynamic inference batch"
        )
        self.batch_wait_hist = self.telemetry.meter.create_histogram(
            "lab5.server.batch_wait_ms", unit="ms", description="Dynamic batching accumulation wait time"
        )
        self.server_inf_hist = self.telemetry.meter.create_histogram(
            "lab5.server.inference_ms", unit="ms", description="Treelite inference time inside server"
        )

        self.queue: asyncio.Queue[_InferItem] = asyncio.Queue()
        self._loop_task: asyncio.Task | None = None
        self.total_requests = 0
        self.total_rows = 0
        self.total_batches = 0

    def start(self) -> None:
        self._loop_task = asyncio.create_task(self._batch_loop())

    async def stop(self) -> None:
        if self._loop_task is not None:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except asyncio.CancelledError:
                pass
        self.telemetry.shutdown()

    async def infer(self, matrix: np.ndarray, *, traceparent: str = "", run_id: str = "auto") -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        await self.queue.put(
            _InferItem(
                matrix=matrix,
                enqueue_t=time.perf_counter(),
                traceparent=traceparent,
                run_id=run_id,
                future=fut,
            )
        )
        return await fut

    async def _batch_loop(self) -> None:
        while True:
            first = await self.queue.get()
            items = [first]
            total_rows = first.matrix.shape[0]
            deadline = first.enqueue_t + self.max_wait_s

            # Coalesce additional incoming requests until max_batch_size or max_wait_ms
            while total_rows < self.max_batch_size:
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    break
                try:
                    nxt = await asyncio.wait_for(self.queue.get(), timeout=remaining)
                    items.append(nxt)
                    total_rows += nxt.matrix.shape[0]
                except asyncio.TimeoutError:
                    break

            batch_start = time.perf_counter()
            wait_ms = (batch_start - first.enqueue_t) * 1000.0
            stacked = np.vstack([it.matrix for it in items]).astype(np.float32, copy=False)

            parent_ctx = None
            active_run_id = items[0].run_id
            for it in items:
                if it.traceparent:
                    parent_ctx = extract_trace_context({"traceparent": it.traceparent})
                    break

            try:
                if parent_ctx is not None:
                    with self.telemetry.tracer.start_as_current_span(
                        "inference_server.dynamic_batch",
                        context=parent_ctx,
                        kind=SpanKind.SERVER,
                    ) as span:
                        t0 = time.perf_counter()
                        raw = treelite.gtil.predict(self.tl_model, stacked, nthread=self.nthread).reshape(-1)
                        inf_ms = (time.perf_counter() - t0) * 1000.0

                        span.set_attribute("lab5.run_id", active_run_id)
                        span.set_attribute("lab5.dynamic_batch_rows", int(total_rows))
                        span.set_attribute("lab5.requests_coalesced", len(items))
                        span.set_attribute("lab5.batch_wait_ms", round(wait_ms, 3))
                        span.set_attribute("lab5.inference_ms", round(inf_ms, 3))
                else:
                    t0 = time.perf_counter()
                    raw = treelite.gtil.predict(self.tl_model, stacked, nthread=self.nthread).reshape(-1)
                    inf_ms = (time.perf_counter() - t0) * 1000.0

                decision = (self.score_sign * raw) - self.offset
                scores = (-decision).astype(np.float32)
                preds = (decision < 0.0).astype(np.int8)

                self.total_requests += len(items)
                self.total_rows += total_rows
                self.total_batches += 1

                attrs = {"run_id": active_run_id, "engine": "remote"}
                self.dyn_batch_hist.record(total_rows, attributes=attrs)
                self.batch_wait_hist.record(wait_ms, attributes=attrs)
                self.server_inf_hist.record(inf_ms, attributes=attrs)

                offset_idx = 0
                for it in items:
                    n = it.matrix.shape[0]
                    if not it.future.done():
                        it.future.set_result(
                            {
                                "anomaly_scores": scores[offset_idx : offset_idx + n].tolist(),
                                "predictions": preds[offset_idx : offset_idx + n].tolist(),
                                "server_batch_rows": int(total_rows),
                                "requests_coalesced": len(items),
                                "batch_wait_ms": round(wait_ms, 3),
                                "inference_ms": round(inf_ms, 3),
                            }
                        )
                    offset_idx += n
            except Exception as exc:
                for it in items:
                    if not it.future.done():
                        it.future.set_exception(exc)


def create_asgi_app(*, max_batch_size: int = 64, max_wait_ms: float = 15.0, nthread: int = 0) -> Starlette:
    service = DynamicBatchInferenceService(
        max_batch_size=max_batch_size,
        max_wait_ms=max_wait_ms,
        nthread=nthread,
    )

    async def health(request: Request) -> JSONResponse:
        avg_batch = round(service.total_rows / service.total_batches, 1) if service.total_batches else 0.0
        return JSONResponse(
            {
                "status": "ok",
                "backend": "treelite-gtil-cpu",
                "max_batch_size": service.max_batch_size,
                "max_wait_ms": round(service.max_wait_s * 1000.0, 1),
                "total_requests": service.total_requests,
                "total_rows": service.total_rows,
                "total_batches": service.total_batches,
                "avg_dynamic_batch_rows": avg_batch,
            }
        )

    async def infer_endpoint(request: Request) -> JSONResponse:
        body = await request.json()
        features = body.get("features")
        if not features:
            return JSONResponse({"error": "missing 'features' 2D list"}, status_code=400)
        mat = np.asarray(features, dtype=np.float32)
        if mat.ndim == 1:
            mat = mat.reshape(1, -1)
        result = await service.infer(
            mat,
            traceparent=request.headers.get("traceparent", ""),
            run_id=str(body.get("run_id", "auto")),
        )
        return JSONResponse(result)

    @asynccontextmanager
    async def lifespan(_app: Starlette):
        service.start()
        try:
            yield
        finally:
            await service.stop()

    return Starlette(
        routes=[
            Route("/health", health, methods=["GET"]),
            Route("/v1/infer", infer_endpoint, methods=["POST"]),
        ],
        lifespan=lifespan,
    )


@app.command()
def main(
    host: str = typer.Option("127.0.0.1", help="Bind host"),
    port: int = typer.Option(8095, help="HTTP port for the Dynamic Batching Inference Server"),
    max_batch_size: int = typer.Option(64, min=1, help="Maximum rows coalesced into one Treelite batch"),
    max_wait_ms: float = typer.Option(15.0, min=1.0, help="Maximum accumulation window (ms) before running batch"),
    threads: int = typer.Option(0, min=0, help="Treelite CPU threads (0 = auto)"),
) -> None:
    print(
        f"[lab5-server] Starting Dynamic Batching Inference Server on http://{host}:{port} "
        f"(backend=treelite, max_batch_size={max_batch_size}, max_wait_ms={max_wait_ms}, threads={threads})",
        flush=True,
    )
    asgi = create_asgi_app(max_batch_size=max_batch_size, max_wait_ms=max_wait_ms, nthread=threads)

    control = Path(os.environ["LAB5_CONTROL"]) if "LAB5_CONTROL" in os.environ else None

    class _Server(uvicorn.Server):
        async def on_tick(self, counter: int) -> bool:
            if control and (control / "server-stop").exists():
                return True
            return await super().on_tick(counter)

        async def startup(self, sockets=None) -> None:
            await super().startup(sockets=sockets)
            if self.started:
                if control:
                    (control / "server-ready").touch()
                print(f"[lab5-server] READY on http://localhost:{port} | check http://localhost:{port}/health", flush=True)

    _Server(uvicorn.Config(asgi, host=host, port=port, log_level="warning")).run()


if __name__ == "__main__":
    app()
