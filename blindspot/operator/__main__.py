"""The operator console.

    python -m blindspot.operator --log run.jsonl             a prompt for the commands below
    python -m blindspot.operator --log run.jsonl list        held calls, with their ids
    python -m blindspot.operator --log run.jsonl approve ID  let the agent send that call once more
    python -m blindspot.operator --log run.jsonl deny ID     drop a held call for good
    python -m blindspot.operator --log run.jsonl status      is the arm halted, and why
    python -m blindspot.operator --log run.jsonl clear       end a halt, after a typed confirmation

--log names the log of the running session. Every request is recorded there as "human".
Exit codes: 0 done, 1 refused, 2 no running session or a usage error.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from blindspot.operator.channel import ChannelError, ask, default_session_file
from blindspot.operator.desk import CLEAR_PHRASE

COMMANDS = ("list", "approve", "deny", "status", "clear")
HELP = "commands: list, approve ID, deny ID, status, clear, quit"


def _say(text: Any) -> None:
    """Text from the agent's side may hold control characters that change what a terminal shows."""
    print("".join(c if c.isprintable() else repr(c)[1:-1] for c in str(text)))


def _show_held(answer: dict[str, Any]) -> None:
    for held in answer.get("held", ()):
        what = ", ".join(f"{key}={value}" for key, value in held["arguments"].items())
        _say(f"{held['call_id']}  {held['tool']}({what})  from: {held['source']}")
        if held["xyz_mm"] is not None:
            _say(f"    goes to {held['xyz_mm']} mm")
        _say(f"    held because: {held['reason']}")


def _clear(session: Path) -> dict[str, Any]:
    status = ask(session, {"action": "status"})
    _say(status["message"])
    if status.get("halted") is None:
        return {"done": False, "message": "nothing was done: there is no halt"}
    print("Look at the arm first. After this the agent can move it again.")
    phrase = input(f"Type {CLEAR_PHRASE} to go on: ")
    note = input("Who checked the arm, and what was done? ")
    request = {"action": "clear", "phrase": phrase, "note": note, "was": status["halted"]}
    return ask(session, request)


def run_command(session: Path, words: list[str]) -> bool:
    """Do one command and print the answer. Returns whether it was done."""
    name, rest = words[0], words[1:]
    if name not in COMMANDS or len(rest) != (name in ("approve", "deny")):
        print(HELP)
        return False
    if name == "clear":
        answer = _clear(session)
    else:
        request = {"action": name, **({"call_id": rest[0]} if rest else {})}
        answer = ask(session, request)
    _say(answer["message"])
    _show_held(answer)
    return answer["done"] is True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m blindspot.operator",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--log", help="the log of the running session")
    where.add_argument("--session", type=Path, help="its session file, if that is elsewhere")
    parser.add_argument("command", nargs="*", metavar="COMMAND", help="none: ask for commands")
    args = parser.parse_args(argv)
    session = args.session if args.session is not None else default_session_file(args.log)
    try:
        if args.command:
            return 0 if run_command(session, args.command) else 1
        run_command(session, ["status"])
        print(HELP)
        while True:
            words = input("operator> ").split()
            if words[:1] in (["quit"], ["exit"]):
                return 0
            if words:
                run_command(session, words)
    except ChannelError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (EOFError, KeyboardInterrupt):
        print()
        return 1 if args.command else 0


if __name__ == "__main__":
    raise SystemExit(main())
