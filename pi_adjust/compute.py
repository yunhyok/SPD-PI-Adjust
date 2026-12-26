"""Bound CPU concurrency, keep file order and use CUDA only for matrix batches."""

import multiprocessing as mp
import os
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import ExitStack

import numpy as np

from .cuda import Cuda, CudaError, CudaValidationError

MAX_WORKERS = max(1, min(61, os.cpu_count() or 1))
AUTO_WORKERS = min(MAX_WORKERS, max(1, (os.cpu_count() or 1) - 1))


class Engine:
    def __init__(self, workers=0, gpu="auto"):
        if gpu not in ("auto", "cpu", "cuda") or not 0 <= workers <= MAX_WORKERS:
            raise ValueError("연산 장치 설정을 확인하세요.")
        self.workers = workers
        self.limit = workers or AUTO_WORKERS
        self.gpu = gpu
        self.pool = None

    def submit(self, fn, *args):
        if self.pool is None:
            self.pool = ProcessPoolExecutor(self.limit, mp_context=mp.get_context("spawn"))
        return self.pool.submit(fn, *args)

    def close(self):
        if self.pool is not None:
            self.pool.shutdown(wait=True, cancel_futures=True)
            self.pool = None


class Inverter(ExitStack):
    """One context per file, used entirely on the file reader's thread."""

    def __init__(self, engine):
        super().__init__()
        self.engine = engine or Engine(1, "cpu")
        self.device = self.pool = None
        self.reason = ""
        self.retried = 0
        self.threads = 0
        self.gpu_count = 0
        self.cpu_count = 0

    def inverse(self, a):
        n = a.shape[1]
        mode = self.engine.gpu
        if not self.reason and (mode == "cuda" or (mode == "auto" and n >= 64)):
            try:
                if n > 256:
                    raise CudaError("256포트 초과")
                if self.device is None:
                    self.device = self.enter_context(Cuda())
                result = self.device.inverse(a)
                if np.max(np.abs(result)) > 1e10:
                    raise CudaValidationError("극단적인 역행렬 값")
                self.gpu_count += len(a)
                return result
            except CudaValidationError:
                self.retried += len(a)
            except (CudaError, OSError) as exc:
                self.reason = str(exc)
        self.cpu_count += len(a)
        per_worker = 1 if n >= 128 else 4
        workers = min(self.engine.limit, len(a) // per_worker) if n >= 16 else 1
        self.threads = max(self.threads, workers, 1)
        if workers <= 1:
            return np.linalg.inv(a)
        if self.pool is None:
            self.pool = self.enter_context(ThreadPoolExecutor(self.engine.limit))
        parts = np.array_split(a, workers)
        return np.concatenate(list(self.pool.map(np.linalg.inv, parts)))

    def summary(self):
        pieces = []
        if self.gpu_count:
            pieces.append(f"CUDA {self.device.name} · {self.gpu_count}점")
        if self.cpu_count:
            pieces.append(f"CPU {self.threads}스레드 · {self.cpu_count}점")
        if self.retried:
            pieces.append(f"CUDA 검증 실패 구간 {self.retried}점 CPU 재계산")
        if self.reason:
            pieces.append(f"CPU 전환 사유 — {self.reason}")
        elif self.retried and not self.gpu_count:
            pieces.append("전체 CPU 전환")
        elif self.engine.gpu == "auto" and not self.gpu_count:
            pieces.append("64포트 미만 자동 CPU")
        return "  /  ".join(pieces)
