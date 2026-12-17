"""Standardized error codes and typed exceptions for WOT G.I.M Python subsystems."""

from __future__ import annotations

from typing import Any, Dict, Optional


class ErrorCode:
    VALIDATION_ERROR = "validation_error"
    CONFIG_CONFLICT = "config_conflict"
    CONFIG_VERSION_UNSUPPORTED = "config_version_unsupported"
    CLIENT_INVALID = "client_invalid"
    CLIENT_VERSION_MISMATCH = "client_version_mismatch"
    GAME_RUNNING = "game_running"
    BUSY = "busy"
    CANCELLED = "cancelled"
    NOT_FOUND = "not_found"
    IO_ERROR = "io_error"
    PACKAGE_ERROR = "package_error"
    WORKER_ERROR = "worker_error"
    INTERNAL_ERROR = "internal_error"


class GimError(Exception):
    """Base structured error carrying a stable machine-readable code and HTTP status."""

    code: str = ErrorCode.INTERNAL_ERROR
    http_status: int = 500

    def __init__(
        self,
        message: str,
        *,
        code: Optional[str] = None,
        http_status: Optional[int] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if http_status is not None:
            self.http_status = http_status
        self.details = details

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "error": self.message,
            "code": self.code,
        }
        if self.details:
            payload["details"] = self.details
        return payload


class ValidationError(GimError, ValueError):
    code = ErrorCode.VALIDATION_ERROR
    http_status = 400


class ConfigVersionError(GimError, ValueError):
    code = ErrorCode.CONFIG_VERSION_UNSUPPORTED
    http_status = 422


class ClientError(GimError, RuntimeError):
    code = ErrorCode.CLIENT_INVALID
    http_status = 400


class GameRunningError(GimError, RuntimeError):
    code = ErrorCode.GAME_RUNNING
    http_status = 409


class BusyError(GimError, RuntimeError):
    code = ErrorCode.BUSY
    http_status = 409


class PackageError(GimError, RuntimeError):
    code = ErrorCode.PACKAGE_ERROR
    http_status = 409


class NotFoundError(GimError, FileNotFoundError):
    code = ErrorCode.NOT_FOUND
    http_status = 404


class CancelledError(GimError):
    code = ErrorCode.CANCELLED
    http_status = 499
