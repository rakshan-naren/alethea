"""Command line for black-box logs.

``python -m blindspot.log verify <path>`` checks a log.
``python -m blindspot.log head <path>`` checks it and prints its COUNT:HASH. Keep
that somewhere safe and pass it to ``verify --expected-head`` later.

Both compare the log with its anchor, the copy of the head outside the log's folder (see
`blindspot.log.default_anchor`). With ``--anchor FILE`` that file must exist.

Exit codes: 0 the log verifies, 1 it does not, 2 usage error or unreadable file, 3 the chain
holds, but entries follow that the anchor does not cover. A crash can leave such entries, and
somebody who can write to the log's folder can add them. ``head`` prints no hash then.
"""

from __future__ import annotations

import argparse
import re
import sys

from blindspot.log.blackbox import (
    DEFAULT_ANCHOR,
    NOT_FOUND,
    UNREADABLE,
    AnchorState,
    Head,
    verify,
)

_ANCHOR_WORDS = {
    AnchorState.MATCHES: "the anchored head matches the end of the log",
    AnchorState.WRITING: "the anchored head is in the log, which is being written right now",
    AnchorState.WRONG: "the anchored head does NOT match",
}


def _head_arg(text: str) -> Head:
    # A space is accepted too: that is how the .head file separates them.
    match = re.fullmatch(r"([0-9]{1,20})[: ]([0-9a-f]{64})", text.strip())
    if match is None:
        raise argparse.ArgumentTypeError("expected COUNT:HASH, for example 12:ab34...")
    return Head(int(match[1]), match[2])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m blindspot.log")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("verify", help="check a log for tampering")
    check.add_argument("path")
    check.add_argument(
        "--expected-head",
        type=_head_arg,
        metavar="COUNT:HASH",
        help="a head copied from this log earlier and kept somewhere safe",
    )
    show = commands.add_parser("head", help="print COUNT:HASH for --expected-head")
    show.add_argument("path")
    for command in (check, show):
        command.add_argument(
            "--anchor", metavar="FILE", help="the log's anchor, if it is not in the default place"
        )
    args = parser.parse_args(argv)

    anchor = DEFAULT_ANCHOR if args.anchor is None else args.anchor
    result = verify(args.path, getattr(args, "expected_head", None), anchor)
    if result.reason in (NOT_FOUND, UNREADABLE):
        print(f"ERROR: {result.detail}", file=sys.stderr)
        return 2
    if not result.ok:
        index = result.first_broken_index
        where = "" if index is None else f" at entry {index}"
        out = sys.stderr if args.command == "head" else sys.stdout
        print(f"BROKEN{where}: {result.reason}: {result.detail}", file=out)
        return 1
    if result.anchor_state is AnchorState.BEHIND:
        out = sys.stderr if args.command == "head" else sys.stdout
        print(f"NOT CONFIRMED: {result.entries} entries. {result.detail}", file=out)
        print(
            f"WARNING: do not trust those entries before somebody has looked at them. "
            f"Anchor: {result.anchor_path}",
            file=out,
        )
        return 3
    if args.command == "head":
        assert result.head is not None
        print(f"{result.head.count}:{result.head.hash}")
    else:
        print(f"OK: {result.entries} entries. {result.detail}")
    notes = sys.stderr if args.command == "head" else sys.stdout
    if result.anchor_state in _ANCHOR_WORDS:
        words = _ANCHOR_WORDS[result.anchor_state]
        print(f"Anchor: {words} ({result.anchor_path}).", file=notes)
    else:
        print(
            f"WARNING: no anchor at {result.anchor_path or 'the default place'}. It was never "
            "made, or it was removed. Someone who rewrote the log and its head file would not be "
            "noticed.",
            file=notes,
        )
    if not result.anchored:
        # Kept off stdout for `head`, so its output can be saved as is.
        print(
            "WARNING: the end of the log is not anchored. Entries could have been added there, "
            "or removed after it, without breaking the chain.",
            file=sys.stderr if args.command == "head" else sys.stdout,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
