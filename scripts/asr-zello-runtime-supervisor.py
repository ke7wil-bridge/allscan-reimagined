#!/usr/bin/env python3
"""Bounded supervision of an independently supplied Zello process.

This component has no credentials, shell command construction, service
installation or Docker control. Its caller supplies a validated launch
callback, live media pump and bounded discard callback. Do not use the
lab fault-injection marker as a production control interface.
"""
from __future__ import annotations

import asyncio
from collections import deque
import time


class RestartLimit(RuntimeError):
    pass


class Supervisor:
    def __init__(self, launch, pump, discard, *, interval=.005,
                 initial_delay=.4, max_delay=10.0, failure_window=60.0,
                 max_failures=5, stable_seconds=30.0, shutdown_timeout=5.0,
                 clock=time.monotonic):
        if not (0 < interval <= .1 and 0 < initial_delay <= max_delay
                and failure_window > 0 and max_failures >= 1
                and stable_seconds > 0 and shutdown_timeout > 0):
            raise ValueError("invalid supervision policy")
        self.launch, self.pump, self.discard = launch, pump, discard
        self.interval, self.initial_delay, self.max_delay = interval, initial_delay, max_delay
        self.failure_window, self.max_failures = failure_window, max_failures
        self.stable_seconds, self.shutdown_timeout = stable_seconds, shutdown_timeout
        self.clock = clock
        self.child = None
        self.starts = 0
        self.failures = deque()

    async def pause(self, stop, seconds):
        deadline = self.clock() + seconds
        while not stop.is_set() and self.clock() < deadline:
            self.discard()
            await asyncio.sleep(min(self.interval, max(0, deadline-self.clock())))

    async def stop_child(self):
        child = self.child
        self.child = None
        if child is None:
            return
        if child.returncode is None:
            try:
                child.terminate()
            except ProcessLookupError:
                pass
        try:
            await asyncio.wait_for(child.wait(), self.shutdown_timeout)
        except asyncio.TimeoutError:
            try:
                child.kill()
            except ProcessLookupError:
                pass
            await child.wait()

    async def run(self, stop):
        delay = self.initial_delay
        try:
            while not stop.is_set():
                self.discard()
                started = self.clock()
                try:
                    self.child = await self.launch()
                except OSError:
                    self.child = None
                else:
                    self.starts += 1
                    while not stop.is_set() and self.child.returncode is None:
                        self.pump()
                        await asyncio.sleep(self.interval)
                    if stop.is_set():
                        break
                    await self.stop_child()
                if stop.is_set():
                    break
                now = self.clock()
                if now - started >= self.stable_seconds:
                    delay = self.initial_delay
                self.failures.append(now)
                while self.failures and now-self.failures[0] >= self.failure_window:
                    self.failures.popleft()
                self.discard()
                if len(self.failures) >= self.max_failures:
                    raise RestartLimit("external runtime restart limit reached")
                await self.pause(stop, delay)
                delay = min(self.max_delay, delay*2)
        finally:
            await self.stop_child()
            self.discard()
