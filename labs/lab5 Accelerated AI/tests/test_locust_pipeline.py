"""Exercise Locust's real form and shape without Docker or model artifacts."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from lab5.consumer import StreamConsumer
from lab5.pipeline import Pipeline


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.setenv("LOCUST_SKIP_MONKEY_PATCH", "1")
    from lab5 import locustfile as lab

    monkeypatch.setattr(lab, "_PIPELINE", None)
    return lab


@pytest.fixture
def options(lab):
    return SimpleNamespace(
        run_id="test", shape="manual", target_topic=lab._TOPICS[0], engine="treelite",
        num_users=5, spawn_rate=2, run_time=None,
        **{name: default for name, default, *_ in lab._FIELDS},
    )


def test_shape_restart_and_live_edit(lab, options, monkeypatch):
    factory = Mock(side_effect=lambda opts: Mock(options=opts))
    monkeypatch.setattr(lab, "Pipeline", factory)
    shape = lab.LabWorkloadShape()
    env = SimpleNamespace(parsed_options=options)
    shape.runner = SimpleNamespace(environment=env)
    assert shape.tick() == (5, 2)
    first = lab._PIPELINE
    first.start.assert_called_once()
    options.num_users = 20
    assert shape.tick() == (20, 2)
    assert factory.call_count == 1
    lab._stop_pipeline(env)
    first.close.assert_called_once()
    options.shape = "burst"
    options.run_id = "second"
    assert shape.tick() == (5, 5)
    monkeypatch.setattr(shape, "get_run_time", lambda: 15)
    assert shape.tick() == (40, 20)
    monkeypatch.setattr(shape, "get_run_time", lambda: 45)
    assert shape.tick() is None
    assert lab._PIPELINE.options.run_id == "second"
    lab._stop_pipeline(env)


def test_invalid_form(lab, options):
    from flask import Flask

    app = Flask(__name__)
    lab._init(SimpleNamespace(parsed_options=options), SimpleNamespace(app=app))
    for data in ({"workers": "0"}, {"trace_sample_rate": "nan"}, {"batch_size": ""}, {"run_id": "auto"}):
        assert app.test_client().post("/swarm", data=data).json["success"] is False


def test_remote_lifecycle(options, monkeypatch):
    options.engine = "remote"
    options.workers = 2
    pipeline = Pipeline(options)
    calls = []

    def launch(args, **kwargs):
        name = args[2]
        calls.append(name)
        if name == "lab5.worker":
            assert args[args.index("--run-id") + 1] == options.run_id
            assert args[args.index("--topic") + 1] == options.target_topic
            assert args[args.index("--workers") + 1] == "2"
            (pipeline.root / "ready").touch()
        else:
            (pipeline.root / "server-ready").touch()
        return Mock(poll=Mock(return_value=None), wait=lambda timeout: calls.append("stop " + name))

    monkeypatch.setattr("lab5.pipeline.subprocess.Popen", launch)
    pipeline.start()
    for i in (1, 2):
        (pipeline.root / f"worker-{i}").touch()
    pipeline.close()
    assert calls == ["lab5.server", "lab5.worker", "stop lab5.worker", "stop lab5.server"]
    assert not pipeline.root.exists()


def test_failed_start_never_spawns_users(lab, options, monkeypatch):
    pipeline = Mock()
    pipeline.start.side_effect = RuntimeError("missing model")
    monkeypatch.setattr(lab, "Pipeline", lambda opts: pipeline)
    shape = lab.LabWorkloadShape()
    env = SimpleNamespace(parsed_options=options)
    shape.runner = Mock(environment=env)
    assert shape.tick() is None
    assert env.process_exit_code == 1
    lab._stop_pipeline(env)
    pipeline.close.assert_called_once()


def test_empty_assignment_differs_from_timeout(monkeypatch):
    kafka = Mock()
    monkeypatch.setattr("lab5.consumer.Consumer", lambda config: kafka)
    consumer = StreamConsumer("local", "group", "topic")
    with pytest.raises(TimeoutError):
        consumer.connect(timeout_s=0)
    kafka.poll.side_effect = lambda timeout: consumer._on_assign(kafka, [])
    assert consumer.connect() == []
