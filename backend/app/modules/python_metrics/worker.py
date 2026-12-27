"""Isolated executable. Load trusted dependencies before denying filesystem and network."""

from __future__ import annotations

import ctypes
import json
import math
import resource
import sys
from typing import Any

import numpy as np
import pandas as pd


def isolate() -> None:
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (5, 6))
    if sys.platform == "darwin":
        lib = ctypes.CDLL("/usr/lib/libsandbox.dylib")
        error = ctypes.c_char_p()
        profile = b"(version 1)(deny default)(allow sysctl-read)"
        if lib.sandbox_init(profile, 0, ctypes.byref(error)) != 0:
            raise RuntimeError
    elif sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (1024**3, 1024**3))
        lib = ctypes.CDLL("libseccomp.so.2")
        lib.seccomp_init.restype = ctypes.c_void_p
        ctx = ctypes.c_void_p(lib.seccomp_init(0x00050001))  # SCMP_ACT_ERRNO(EPERM)
        if not ctx:
            raise RuntimeError
        for call in [
            "read",
            "write",
            "close",
            "fstat",
            "lseek",
            "brk",
            "mmap",
            "munmap",
            "mremap",
            "mprotect",
            "madvise",
            "futex",
            "rt_sigaction",
            "rt_sigreturn",
            "rt_sigprocmask",
            "sigaltstack",
            "getpid",
            "gettid",
            "clock_gettime",
            "gettimeofday",
            "getrandom",
            "sched_yield",
            "exit",
            "exit_group",
        ]:
            number = lib.seccomp_syscall_resolve_name(call.encode())
            if number < 0 or lib.seccomp_rule_add(ctx, 0x7FFF0000, number, 0) != 0:
                raise RuntimeError
        if lib.seccomp_load(ctx) != 0:
            raise RuntimeError
    else:
        raise RuntimeError


def number(x: Any) -> float | int | None:
    if x is None or x is pd.NA:
        return None
    if isinstance(x, (np.integer, np.floating)):
        x = x.item()
    if type(x) not in (float, int):
        raise ValueError
    if not math.isfinite(x):
        return None
    return x if isinstance(x, (float, int)) else None


def key(row: Any) -> tuple[Any, ...]:
    return tuple(None if pd.isna(x) else x for x in row)


def calculate(job: dict[str, Any]) -> list[list[Any]]:
    allowed = {f.__name__: f for f in (abs, len, round, int, float, min, max, sum, range)}
    env = {"__builtins__": allowed, "math": math, "np": np, "numpy": np, "pd": pd, "pandas": pd}
    exec(job["source"], env)  # noqa: S102 - validated source, OS sandbox already active
    groups = job["groups"]
    frame = pd.DataFrame(job["rows"], columns=job["columns"])
    # Return input offsets only. The parent retains the original grouping keys.
    indexes = {key(row[: len(groups)]): i for i, row in enumerate(job["rows"])}
    if not groups:
        indexes = {(): 0}
    if job["scope"] == "group":
        if not groups:
            return [[0, number(env["compute"](frame, {}))]]
        return [
            [int(part.index[0]), number(env["compute"](part, {}))]
            for _, part in frame.groupby(groups, sort=False, dropna=False)
        ]
    result = env["compute_table"](frame, groups.copy(), {})
    if (
        not isinstance(result, pd.DataFrame)
        or list(result.columns) != [*groups, "value"]
        or len(result) != len(indexes)
    ):
        raise ValueError
    output = []
    for row in result.itertuples(index=False, name=None):
        output.append([indexes.pop(key(row[:-1])), number(row[-1])])
    return output


if __name__ == "__main__":
    # Resolve lazy scientific imports before filesystem access is disabled.
    warm = pd.DataFrame({"key": ["a", "a", "b"], "v": [1, 2, 3]})
    warm.groupby(["key"])["v"].mean().reset_index(name="value")
    warm["v"].quantile(0.5)
    job = json.load(sys.stdin)
    try:
        isolate()
    except Exception:
        sys.exit(2)
    try:
        print(json.dumps(calculate(job), allow_nan=False))
    except BaseException:
        sys.exit(3)
