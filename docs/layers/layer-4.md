# Layer 4: Black-box log
Goal: append-only audit log where any edit to a past entry is detectable.
Build:
- Entries are JSON: index, timestamp, event_type (command, block, hold, witness_error, alarm, decision, note), payload, prev_hash, hash. hash = SHA-256 over a canonical serialization (sorted keys, no whitespace, UTF-8) of all other fields. First entry uses a fixed genesis prev_hash.
- JSON Lines file, append-only, flush and fsync per append.
- BlackBoxLog(path).append(event_type, payload). Standalone verify(path) returns ok, or the first broken index and the reason (hash mismatch, wrong prev_hash, index gap, malformed line, truncated file).
- Reopening resumes the chain, and refuses to resume a log that fails verification.
- Edge cases: empty file, trailing partial line, non-serializable payload (clear error, never a half entry), deterministic float and None serialization.
- CLI: python -m blindspot.log verify <path>.
Acceptance criteria:
- Tamper tests all detected with the correct first broken index: edited payload, deleted entry, reordered entries, changed hash, truncated file, forged entry with a valid-looking hash but wrong prev_hash.
- Append overhead measured and reported (target under 5 ms per entry on this machine).
