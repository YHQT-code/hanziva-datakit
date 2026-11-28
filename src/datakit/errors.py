"""Stable machine-readable error categories shared by DataKit entry points."""

from __future__ import annotations

import errno
import sqlite3

from .limits import ProcessingLimit
from .delivery import DeliveryVerificationError
from .store import MissingDataset, SnapshotUnavailable, StaleRevision


class PipelineInputError(ValueError):
    def __init__(self, step, input_error):
        self.input_error = input_error
        super().__init__(f'Step {step}: {error_message(input_error)}')


def _storage_error(error: BaseException):
    kind = None
    if isinstance(error, OSError):
        if error.errno == errno.ENOSPC or error.errno == getattr(errno, 'EDQUOT', errno.ENOSPC):
            kind = 'disk_full'
        elif isinstance(error, PermissionError) or error.errno == errno.EROFS:
            kind = 'storage_permission_denied'
    elif isinstance(error, sqlite3.Error):
        code = getattr(error, 'sqlite_errorcode', 0) & 0xff
        if code == sqlite3.SQLITE_FULL:
            kind = 'disk_full'
        elif code in {sqlite3.SQLITE_READONLY, sqlite3.SQLITE_PERM}:
            kind = 'storage_permission_denied'
    return kind


def error_message(error: BaseException) -> str:
    kind = _storage_error(error)
    if kind == 'disk_full':
        return 'There is not enough disk space to finish. Free space and retry.'
    if kind == 'storage_permission_denied':
        return 'DataKit could not access the file or write to its directory. Check permissions and retry.'
    return str(error) or error.__class__.__name__


def error_code(error: BaseException) -> str:
    """Map expected processing failures to stable codes independent of message text."""
    if isinstance(error, PipelineInputError):
        return error_code(error.input_error)
    if isinstance(error, MissingDataset):
        return "dataset_not_found"
    if isinstance(error, SnapshotUnavailable):
        return "snapshot_unavailable"
    if isinstance(error, StaleRevision):
        return "revision_conflict"
    if isinstance(error, InterruptedError):
        return "cancelled"
    if isinstance(error, ProcessingLimit):
        return "resource_limit"
    if isinstance(error, DeliveryVerificationError):
        return "delivery_invalid"
    storage = _storage_error(error)
    if storage is not None:
        return storage
    if isinstance(error, OSError):
        return "io_error"
    if error.__class__.__module__.startswith("polars"):
        return "processing_error"
    if isinstance(error, (ValueError, TypeError, KeyError)):
        return "invalid_input"
    return "operation_failed"
