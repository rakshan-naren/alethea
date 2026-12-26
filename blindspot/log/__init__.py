"""Layer 4: tamper-evident black-box log."""

from blindspot.log.blackbox import (
    DEFAULT_ANCHOR,
    EVENT_TYPES,
    GENESIS_HASH,
    AnchorState,
    BlackBoxLog,
    Head,
    LogEntry,
    LogError,
    LogIntegrityError,
    LogPayloadError,
    LogWriteError,
    VerifyResult,
    default_anchor,
    to_payload,
    verify,
)

__all__ = [
    "DEFAULT_ANCHOR",
    "EVENT_TYPES",
    "GENESIS_HASH",
    "AnchorState",
    "BlackBoxLog",
    "Head",
    "LogEntry",
    "LogError",
    "LogIntegrityError",
    "LogPayloadError",
    "LogWriteError",
    "VerifyResult",
    "default_anchor",
    "to_payload",
    "verify",
]
