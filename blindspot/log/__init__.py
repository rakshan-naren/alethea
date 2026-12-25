"""Layer 4: tamper-evident black-box log."""

from blindspot.log.blackbox import (
    EVENT_TYPES,
    GENESIS_HASH,
    BlackBoxLog,
    Head,
    LogEntry,
    LogError,
    LogIntegrityError,
    LogPayloadError,
    LogWriteError,
    VerifyResult,
    to_payload,
    verify,
)

__all__ = [
    "EVENT_TYPES",
    "GENESIS_HASH",
    "BlackBoxLog",
    "Head",
    "LogEntry",
    "LogError",
    "LogIntegrityError",
    "LogPayloadError",
    "LogWriteError",
    "VerifyResult",
    "to_payload",
    "verify",
]
