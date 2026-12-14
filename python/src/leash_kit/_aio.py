"""Running the kit's blocking work from async code. Internal.

The kit's own work (reading and writing the store) is done in a worker thread,
so that the event loop is never held up. Work that has started is waited for
even when the caller is cancelled meanwhile: a call that was let through must
not be lost track of because its caller went away.

Works on asyncio, with or without anyio, and on any other event loop that
anyio supports when anyio is installed.
"""

from __future__ import annotations

import asyncio
import contextvars
import sys
from collections.abc import Callable
from typing import Any, Optional, TypeVar

T = TypeVar("T")


def _on_asyncio() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _anyio() -> Any:
    try:
        import anyio
        import anyio.lowlevel
        import anyio.to_thread
    except ImportError:
        raise RuntimeError(
            "leash-kit's async functions need asyncio, or anyio for other event loops. No event loop it knows is running"
        ) from None
    return anyio


async def _wait(future: "asyncio.Future[Any]") -> Optional[BaseException]:
    """Waits until a future is done, whatever happens to the task that waits.

    Returns the cancellation that arrived meanwhile, if one did.
    """
    cancelled: Optional[BaseException] = None
    loop = asyncio.get_running_loop()
    while not future.done():
        # Wait on a future of our own that the work's future completes. A
        # cancellation then cancels only ours, and the work's future is never
        # touched. (asyncio.shield would do, but it reports the error of work
        # that fails after its caller was cancelled as a problem of the loop.)
        waiter: "asyncio.Future[None]" = loop.create_future()

        def wake(_: Any, waiter: "asyncio.Future[None]" = waiter) -> None:
            if not waiter.done():
                waiter.set_result(None)

        future.add_done_callback(wake)
        try:
            await waiter
        except asyncio.CancelledError as error:
            # Kept, also when the work finished at the same moment: a cancellation must never be lost.
            cancelled = error
        finally:
            future.remove_done_callback(wake)
    return cancelled


async def _asyncio_thread(work: Callable[[], T], undo: Optional[Callable[[T], None]]) -> T:
    loop = asyncio.get_running_loop()
    context = contextvars.copy_context()
    future = loop.run_in_executor(None, context.run, work)
    cancelled = await _wait(future)
    if future.cancelled():
        raise cancelled if cancelled is not None else asyncio.CancelledError()
    error = future.exception()
    if cancelled is None:
        if error is not None:
            raise error
        return future.result()
    # The caller was cancelled while the work was running. The work is done; take it back, then go.
    if error is None and undo is not None:
        result = future.result()
        again = loop.run_in_executor(None, contextvars.copy_context().run, lambda: undo(result))
        await _wait(again)
        if not again.cancelled():
            again.exception()
    raise cancelled


async def in_thread(work: Callable[[], T], undo: Optional[Callable[[T], None]] = None) -> T:
    """Runs blocking work in a worker thread and waits for it to finish.

    The wait is not given up when the caller is cancelled. If the caller was
    cancelled meanwhile and the work succeeded, ``undo`` is called with its
    result, also in a worker thread, before the cancellation goes on its way.
    """
    if _on_asyncio():
        anyio = sys.modules.get("anyio")
        if anyio is None or not hasattr(anyio, "CancelScope"):
            return await _asyncio_thread(work, undo)
        # Someone in this process uses anyio, so the caller may sit in one of its
        # cancel scopes. Keep those out while the work runs; cancellations that
        # asyncio itself delivers are dealt with inside.
        with anyio.CancelScope(shield=True):
            result = await _asyncio_thread(work, undo)
        if undo is not None:
            import anyio.lowlevel

            try:
                await anyio.lowlevel.checkpoint_if_cancelled()
            except BaseException:
                with anyio.CancelScope(shield=True):
                    await _asyncio_thread(lambda: undo(result), None)
                raise
        return result

    anyio = _anyio()
    with anyio.CancelScope(shield=True):
        result = await anyio.to_thread.run_sync(work)
    if undo is not None:
        try:
            await anyio.lowlevel.checkpoint_if_cancelled()
        except BaseException:
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(lambda: undo(result))
            raise
    return result


async def sleep(seconds: float) -> None:
    """Waits. Stops waiting when the caller is cancelled."""
    if _on_asyncio():
        await asyncio.sleep(seconds)
    else:
        await _anyio().sleep(seconds)


def is_cancellation(error: BaseException) -> bool:
    """True when the error means "the caller was cancelled", on any event loop."""
    if isinstance(error, asyncio.CancelledError):
        return True
    anyio = sys.modules.get("anyio")
    if anyio is not None:
        try:
            return isinstance(error, anyio.get_cancelled_exc_class())
        except Exception:  # noqa: BLE001 - no event loop is running
            return False
    return False
