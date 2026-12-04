"""How a TrialExecution fails, and how each failure is classified."""

from __future__ import annotations

import asyncio

from plural.common import ErrorCode
from plural.harness.protocol import HarnessProtocolError
from plural.harness.runner import HarnessExecutionError
from plural.sandbox import (
    CapabilityError,
    SandboxError,
)


class ExecutionFailure(RuntimeError):
    """Internal typed execution failure."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


def _classify(exc: BaseException) -> ErrorCode:
    if isinstance(exc, ExecutionFailure):
        return exc.code
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return ErrorCode.TIMEOUT
    if isinstance(exc, HarnessExecutionError) and exc.code is not None:
        return ErrorCode(exc.code)
    if isinstance(exc, HarnessProtocolError):
        return ErrorCode.PROTOCOL_FAILED
    if isinstance(exc, CapabilityError):
        return ErrorCode.RUNTIME_UNAVAILABLE
    if isinstance(exc, SandboxError):
        return ErrorCode.RUNTIME_UNAVAILABLE
    if isinstance(exc, asyncio.CancelledError):
        return ErrorCode.CANCELLED
    if isinstance(exc, (ValueError, FileNotFoundError)):
        return ErrorCode.CONFIGURATION
    return ErrorCode.INTERNAL
