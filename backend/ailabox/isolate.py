"""Running risky work on untrusted input in a separate process with a memory limit.

Decrypting a message can expand a few kilobytes into gigabytes (compression inside
the encryption), and the library returns the whole plaintext at once. In a separate
process with a memory cap, such a message only kills that process: the server carries
on and the caller gets an IsolatedError.
"""

from __future__ import annotations

import asyncio
import contextlib
import multiprocessing
import sys
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from typing import Any

MEMORY_LIMIT = 1024 * 1024 * 1024  # bytes of address space for the worker process
TIMEOUT = 60.0

_pool: ProcessPoolExecutor | None = None


class IsolatedError(Exception):
    """The work ran out of memory or time, or its process died."""


def _limit_memory(limit: int) -> None:
    if sys.platform.startswith("linux"):
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))


def _get_pool() -> ProcessPoolExecutor:
    global _pool
    if _pool is None:
        _pool = ProcessPoolExecutor(
            max_workers=1,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_limit_memory,
            initargs=(MEMORY_LIMIT,),
        )
    return _pool


def _reset() -> None:
    global _pool
    pool, _pool = _pool, None
    if pool is not None:
        for proc in list(getattr(pool, "_processes", {}).values()):
            with contextlib.suppress(Exception):
                proc.kill()
        pool.shutdown(wait=False, cancel_futures=True)


async def run[T](func: Callable[..., T], *args: Any, within: float = TIMEOUT) -> T:
    """Run ``func(*args)`` in the worker process. ``func`` and its arguments must be
    importable and picklable."""
    loop = asyncio.get_running_loop()
    try:
        return await asyncio.wait_for(loop.run_in_executor(_get_pool(), func, *args), within)
    except (BrokenProcessPool, MemoryError) as e:
        _reset()
        raise IsolatedError("ran out of memory") from e
    except TimeoutError as e:
        _reset()
        raise IsolatedError("took too long") from e
