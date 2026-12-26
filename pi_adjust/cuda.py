"""Optional Windows CUDA driver path for batches of complex double matrices."""

from __future__ import annotations

import ctypes as ct
import sys
from pathlib import Path

import numpy as np


class CudaError(RuntimeError):
    pass


class CudaValidationError(CudaError):
    """Only the current batch needs a CPU retry."""


class Cuda:
    """Keep the context on the thread reading the network. Destroy it after the sweep."""

    def __init__(self):
        if sys.platform != "win32":
            raise CudaError("Windows CUDA 드라이버 필요")
        try:
            self.lib = ct.WinDLL("nvcuda.dll", winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
        except OSError as exc:
            raise CudaError("NVIDIA 드라이버를 찾을 수 없음") from exc
        self.context = ct.c_void_p()
        self.kernel = ct.c_void_p()
        self.memory = ct.c_uint64()
        self.capacity = 0

    def call(self, function, *args):
        f = getattr(self.lib, function, None)
        if not f:
            raise CudaError(f"{function} 미지원")
        status = f(*args)
        if status:
            name = ct.c_char_p()
            self.lib.cuGetErrorName(status, ct.byref(name))
            reason = name.value.decode() if name.value else str(status)
            raise CudaError(f"{function} · {reason}")

    def __enter__(self):
        ptx = Path(__file__).with_name("inverse.ptx").read_bytes()
        self.call("cuInit", 0)
        number = ct.c_int()
        self.call("cuDeviceGetCount", ct.byref(number))
        candidates = []
        for i in range(number.value):
            dev, major, minor, cores = (ct.c_int() for _ in range(4))
            self.call("cuDeviceGet", ct.byref(dev), i)
            for result, attribute in [(major, 75), (minor, 76), (cores, 16)]:
                self.call("cuDeviceGetAttribute", ct.byref(result), attribute, dev)
            if (major.value, minor.value) >= (7, 5):
                candidates.append((cores.value, dev.value))
        if not candidates:
            raise CudaError("CUDA 연산 능력 7.5 이상 장치 없음")
        device = max(candidates)[1]
        name = ct.create_string_buffer(256)
        self.call("cuDeviceGetName", name, len(name), device)
        self.name = name.value.decode(errors="replace")
        self.call("cuCtxCreate_v2", ct.byref(self.context), 0, device)
        try:
            module = ct.c_void_p()
            self.call("cuModuleLoadData", ct.byref(module), ptx)
            self.call("cuModuleGetFunction", ct.byref(self.kernel), module, b"invert")
        except (OSError, CudaError):
            self.close()
            raise
        return self

    def close(self):
        if self.context:
            # Destroying our private context also releases its module and scratch memory.
            self.lib.cuCtxDestroy_v2(self.context)
            self.context = ct.c_void_p()
            self.capacity = 0

    def __exit__(self, *_):
        self.close()

    def inverse(self, matrices: np.ndarray):
        a = np.ascontiguousarray(matrices, dtype=np.complex128)
        batch, n, cols = a.shape
        if not self.context or not 1 <= n == cols <= 256 or not batch or a.nbytes > 128 * 1024**2:
            raise CudaError("CUDA 입력 크기 또는 컨텍스트 확인 필요")
        if a.nbytes > self.capacity:
            if self.capacity:
                self.call("cuMemFree_v2", self.memory)
            self.call("cuMemAlloc_v2", ct.byref(self.memory), ct.c_size_t(a.nbytes * 2))
            self.capacity = a.nbytes
        dest = ct.c_uint64(self.memory.value + self.capacity)
        count = ct.c_size_t(a.nbytes)
        self.call("cuMemcpyHtoD_v2", self.memory, ct.c_void_p(a.ctypes.data), count)
        width = ct.c_int(n)
        args = (ct.c_void_p * 3)(ct.addressof(self.memory), ct.addressof(dest), ct.addressof(width))
        self.call("cuLaunchKernel", self.kernel, batch, 1, 1, 256, 1, 1, 0, None, args, None)
        result = np.empty_like(a)
        self.call("cuMemcpyDtoH_v2", ct.c_void_p(result.ctypes.data), dest, count)
        # Check every frequency, including the diagonal used for the final Zii.
        eye_diag = np.einsum("bij,bji->bi", a, result)
        if not np.isfinite(result).all() or not np.allclose(eye_diag, 1, atol=1e-9, rtol=0):
            raise CudaValidationError("CUDA 역행렬 검증 실패")
        return result
