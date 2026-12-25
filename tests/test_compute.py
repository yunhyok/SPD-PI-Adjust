from pathlib import Path

import numpy as np
import pytest

from pi_adjust import touchstone
from pi_adjust.compute import MAX_WORKERS, Engine, Inverter
from pi_adjust.cuda import Cuda, CudaError
from pi_adjust.planner import Target
from pi_adjust.project import Project

DEMO = Path(__file__).resolve().parents[1] / "examples"


def test_processor_bounds_and_cpu_threads():
    for workers in (-1, MAX_WORKERS + 1):
        with pytest.raises(ValueError):
            Engine(workers)
    with pytest.raises(ValueError):
        Engine(gpu="invalid")
    a = np.broadcast_to(np.eye(20, dtype=complex), (12, 20, 20)).copy()
    a[:, 3, 3] = 2j
    with Inverter(Engine(min(2, MAX_WORKERS), "cpu")) as backend:
        np.testing.assert_array_equal(backend.inverse(a), np.linalg.inv(a))
        assert backend.threads == min(2, MAX_WORKERS)
        assert "CUDA" not in backend.summary()


def test_cuda_failure_uses_cpu_and_gives_reason(monkeypatch):
    def fail(_):
        raise CudaError("no device")

    # Skip the driver lookup so the fallback is also exercised on a PC without NVIDIA.
    monkeypatch.setattr(Cuda, "__init__", lambda self: None)
    monkeypatch.setattr(Cuda, "__enter__", fail)
    with Inverter(Engine(1, "cuda")) as backend:
        a = np.array([[[1j, 2j], [2, 1]]])
        np.testing.assert_array_equal(backend.inverse(a), np.linalg.inv(a))
        assert "CPU 전환" in backend.summary() and "no device" in backend.summary()
        with pytest.raises(np.linalg.LinAlgError):
            backend.inverse(a * 0)


@pytest.mark.skipif(MAX_WORKERS < 2, reason="needs two workers")
def test_processes_preserve_wrapped_frequencies_and_recommendations(monkeypatch, tmp_path):
    monkeypatch.setattr(touchstone, "BLOCK_BYTES", 1987)
    path = DEMO / "demo.s12p"
    engine = Engine(2, "cpu")
    try:
        baseline = Project.read(DEMO / "demo.spd", path)
        parallel = Project.read(DEMO / "demo.spd", path, engine)
        assert engine.pool is not None
        np.testing.assert_array_equal(baseline.network.z, parallel.network.z)
        np.testing.assert_array_equal(baseline.network.hz, parallel.network.hz)
        assert baseline.ports == parallel.ports
        # Two failing channels exercise process-based candidate selection.
        targets = (Target(100, 0.5), Target(53, 5))
        baseline.calculate(baseline.ports, targets, True)
        parallel.calculate(parallel.ports, targets, True, engine)
        assert parallel.removed == baseline.removed
        assert [c.suggested for c in parallel.channels] == [c.suggested for c in baseline.channels]
        bad = tmp_path / "bad.s12p"
        bad.write_bytes(path.read_bytes() + b"BAD")
        with pytest.raises(touchstone.TouchstoneError):
            touchstone.read_network(bad, engine)
        # A comment in the numeric tail should select the streaming parser.
        bad.write_bytes(path.read_bytes() + b"\n! comment\n")
        np.testing.assert_array_equal(touchstone.read_network(bad, engine).z, baseline.network.z)
    finally:
        engine.close()
    assert engine.pool is None


def test_cuda_pivots_and_batched_inverse_on_hardware():
    if not Path(touchstone.__file__).with_name("inverse.ptx").exists():
        pytest.skip("build the optional CUDA kernel first")
    try:
        device = Cuda()
        device.__enter__()
    except (OSError, CudaError) as exc:
        pytest.skip(str(exc))
    try:
        rng = np.random.default_rng(703)
        for n in [2, 12, 44, 56, 112, 256]:
            size = (4, n, n)
            a = rng.normal(size=size) + 1j * rng.normal(size=size)
            a[:, 0, 0] = 0
            np.testing.assert_allclose(device.inverse(a), np.linalg.inv(a), rtol=1e-8, atol=1e-10)
        with pytest.raises(CudaError):
            device.inverse(np.zeros((2, 12, 12)))
    finally:
        device.close()
