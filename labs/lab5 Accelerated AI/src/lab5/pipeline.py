"""One local ML pipeline per Locust run. Control files work on Windows and POSIX."""
import logging
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import gevent
import psutil

log = logging.getLogger(__name__)


class Pipeline:
    def __init__(self, options):
        self.options = options
        self.directory = tempfile.TemporaryDirectory(prefix="lab5-")
        self.root = Path(self.directory.name)
        self.processes = {}
        self.ready = False

    def _launch(self, name, **params):
        args = [sys.executable, "-m", f"lab5.{name}"]
        for key, value in params.items():
            args.extend(["--" + key.replace("_", "-"), str(value)])
        log.info("Starting %s %s", name, params)
        # Locust handles terminal interrupts and orders shutdown after the producers stop.
        group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        self.processes[name] = subprocess.Popen(
            args, env={**os.environ, "LAB5_CONTROL": str(self.root)}, **group
        )

    def check(self):
        for name, proc in self.processes.items():
            if proc.poll() is not None:
                raise RuntimeError(f"{name} exited unexpectedly (code {proc.returncode}). Check the Locust terminal.")

    def _wait_ready(self, marker):
        deadline = time.monotonic() + 180
        while not (self.root / marker).exists():
            self.check()
            if time.monotonic() > deadline:
                raise TimeoutError(f"Timed out waiting for {marker}")
            gevent.sleep(0.1)
        self.check()

    def start(self):
        o = self.options
        if o.engine == "remote":
            self._launch("server", max_batch_size=o.max_batch_size, max_wait_ms=o.max_wait_ms, threads=o.threads)
            self._wait_ready("server-ready")
        self._launch("worker", engine=o.engine, batch_size=o.batch_size, workers=o.workers,
                     threads=o.threads, enrich_ms=o.enrich_ms, topic=o.target_topic,
                     run_id=o.run_id, trace_sample_rate=o.trace_sample_rate,
                     server_url="http://127.0.0.1:8095")
        self._wait_ready("ready")
        self.ready = True

    def _stop(self, name, marker):
        proc = self.processes.get(name)
        if proc is None:
            return
        (self.root / marker).touch()
        try:
            proc.wait(timeout=12)
        except subprocess.TimeoutExpired:
            log.warning("Forcing %s shutdown after timeout", name)
            try:
                children = psutil.Process(proc.pid).children(recursive=True)
                for child in children:
                    try:
                        child.kill()
                    except psutil.NoSuchProcess:
                        pass
            except psutil.NoSuchProcess:
                pass
            proc.kill()
            proc.wait()

    def close(self):
        try:
            if self.ready and self.options.drain_seconds:
                start = time.monotonic()
                (self.root / "drain").touch()
                while len(list(self.root.glob("worker-*"))) < self.options.workers:
                    if time.monotonic() - start >= self.options.drain_seconds:
                        log.warning("Drain limit reached, backlog may remain")
                        break
                    if any(p.poll() is not None for p in self.processes.values()):
                        break
                    gevent.sleep(0.1)
                else:
                    log.info("Queue drained in %.2f s", time.monotonic() - start)
        finally:
            try:
                self._stop("worker", "stop")
            finally:
                self._stop("server", "server-stop")
                self.directory.cleanup()
