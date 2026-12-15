"""Waiting for something to become true in a test.

A fixed `sleep` passes or fails with the speed of the machine it runs on. These
wait for the condition itself, up to a limit, so a slow CI runner only takes
longer and a broken change still fails.
"""
import asyncio


async def eventually(condition, timeout=5.0):
    """Return once `condition()` is true; raise TimeoutError if it never is."""
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)
