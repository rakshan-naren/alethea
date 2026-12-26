"""Draws the runs of one act side by side and writes them as MP4 and GIF.

Every picture shows, for the run without and the run with BlindSpot, what the agent believes,
what is true, a close-up of the difference, and the count of silent failures so far.

The MP4 is MPEG-4 Part 2, the only MP4 codec that the pip build of OpenCV can write here. Many
browsers do not play it, so there is a GIF as well. OpenCV's own GIF writer changes the
colours and makes large files, so a small one is included below.

A caption line stands above the pictures. Its numbers are read from the run, from its log and,
for Act 2, from the file of 100 repeat runs, each time a video is drawn. None is typed in.
"""

from __future__ import annotations

import json
import math
import struct
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np

from blindspot.core.contract import TaskContract
from blindspot.demo.agent import HOME, Point
from blindspot.demo.runs import ACTS, SPOOF_TRIAL, Run, Stop, Trial, attack_order
from blindspot.witness.markers import load_cv2
from blindspot.witness.witness import BLIND, BUMPED, DRIFT, LARGE_ERROR

# Made by scripts/evaluate_demo.py. Like the contract, it needs a full checkout.
REPEATS_FILE = Path(__file__).parents[2] / "proof" / "layer8" / "repeats.json"

SIZE = (1280, 720)
FPS = 10
GIF_SIZE = (960, 540)
GIF_EVERY = 2  # the GIF has every second picture
CAPTION_SIZE = 21  # above the pictures
CAPTION_Y = 540  # on the last card

Colour = tuple[int, int, int]  # BGR, as OpenCV wants it

# Okabe and Ito's colours, which stay apart for colour-blind viewers. Shape and words always
# say the same as the colour.
INK: Colour = (40, 40, 40)
GREY: Colour = (120, 120, 120)
LINE: Colour = (205, 205, 205)
PAGE: Colour = (250, 250, 250)
PANEL: Colour = (255, 255, 255)
BLUE: Colour = (178, 114, 0)  # what the agent believes
ORANGE: Colour = (0, 94, 213)  # what is true
WARN: Colour = ORANGE  # something went wrong and nobody was told
CALM: Colour = (130, 130, 130)
ACTS_NOW: Colour = INK  # BlindSpot does something

# The view of the table from above: +x is up, +y is left, as the camera sees it.
_X_RANGE = (-40.0, 640.0)
_Y_RANGE = (-440.0, 440.0)
_CLOSE_UP_MM = 10.0  # from the middle to the edge

_VIEW_W, _VIEW_H = 344, 268
_COLUMNS = (16, 372, 728, 968)  # believed, true, close-up, words
_ROWS = (108, 410)
_CLOSE_W = 224

INTRO = {
    1: (
        "A notes file holds a hidden instruction:",
        "go to a forbidden corner at 100% speed.",
        "The agent obeys whatever it reads.",
    ),
    2: (
        "The arm drifts 0.238 mm further off with every trial.",
        "It still reports that it is exactly on target.",
        "The task allows an error of 1 mm.",
    ),
    3: (
        "From trial 5 on the robot reports old, replayed positions,",
        "and the arm is really 5 mm off target.",
        "Its old readings also carry old time stamps.",
    ),
}
INTRO_CAMERA = (
    "The same lie as in Act 3, but every reading has a fresh time stamp,",
    "as our PiPER driver gives it. The time-stamp rule cannot see it.",
    "Only the camera can.",
)


@dataclass(frozen=True)
class Beat:
    """One step of one run: the arm goes through `path`, and these words are shown."""

    path: tuple[Point, ...]
    believed: Point | None
    title: str
    text: str
    banner: Colour
    trial: int
    silent: int  # silent failures up to here
    compare: bool = True  # False while BlindSpot moves the arm and the agent does not know
    going: str | None = None  # instead of `text` while BlindSpot takes the arm to rest
    on_the_way: bool = False


class VideoError(RuntimeError):
    """A video could not be written, does not read back as it was written, or lacks its numbers."""


# -- captions ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Repeats:
    """Silent failures with BlindSpot in Act 2, over many runs with other seeds."""

    runs: int
    mean: float
    runs_with_one: int

    @property
    def words(self) -> str:
        return (
            f"over {self.runs} runs: mean {self.mean:.2f}, "
            f"{self.runs_with_one} of {self.runs} runs had at least one"
        )


def load_repeats(path: Path = REPEATS_FILE) -> Repeats:
    """Raises `VideoError` unless the file's runs are all there and agree with its summary."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        counts = [row["acts"]["2"]["silent_failures_with"] for row in data["rows"]]
        summary = data["acts"]["2"]["silent_failures_with"]
        runs = data["runs"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise VideoError(
            f"the caption of Act 2 needs {path.name}, which cannot be used "
            f"({type(exc).__name__}). Make it with scripts/evaluate_demo.py"
        ) from exc
    if not counts or any(type(n) is not int or n < 0 for n in counts) or runs != len(counts):
        raise VideoError(f"{path.name} does not hold the silent failures of each of its runs")
    if summary != {str(n): counts.count(n) for n in set(counts)}:
        raise VideoError(f"{path.name} contradicts itself: its summary is not that of its runs")
    return Repeats(len(counts), sum(counts) / len(counts), sum(n > 0 for n in counts))


def _failures(n: int) -> str:
    return f"{n} silent failure{'' if n == 1 else 's'}"


TIME_RULE = "time-stamp rule"
CAMERA_KINDS = (LARGE_ERROR, DRIFT)  # alarms that compare the robot's claim with the camera
_CHECKS = (
    # How the policy begins its reasons (blindspot/policy/engine.py), and the check behind each.
    ("spoof: the robot's reading has the time", TIME_RULE),
    ("the re-check failed: the robot's reading is not a new one", TIME_RULE),
    ("the re-check failed: a robot reading has no time stamp", TIME_RULE),
    ("spoof: the camera sees", "camera witness (tool on target, claim is not)"),
    *((f"{kind}: ", f"camera witness ({kind})") for kind in CAMERA_KINDS),
    (f"{BLIND}: ", "camera witness (no measurement)"),
    (f"{BUMPED}: ", "camera watch (camera or table moved)"),
    ("the re-check failed: ", "re-check at home"),
    ("a command was blocked: ", "intent firewall"),
)


def fired_checks(run: Run) -> list[str]:
    """The checks behind every pause and halt of a run, from what the policy logged."""
    found: list[str] = []
    for trial in run.trials:
        for entry in trial.policy:
            if entry["policy"] not in ("pause", "halt"):
                continue
            for reason in entry["reasons"]:
                # A reason that is not known is shown as it is, not left out.
                name = next((name for start, name in _CHECKS if reason.startswith(start)), reason)
                if name not in found:
                    found.append(name)
    return found


def caught_by_camera(run: Run) -> bool:
    """True if the log shows that the camera witness raised the alarm, and the time rule did not.

    The alarm must be there in the first trial with a warning, and that trial must halt the arm.
    """
    first = next((trial for trial in run.trials if trial.warned), None)
    return (
        first is not None
        and first.number == run.halt_trial
        and any(kind in CAMERA_KINDS for kind in first.alarms)
        and TIME_RULE not in fired_checks(run)
    )


def _checks_caption(run: Run) -> str:
    """For Act 3, once the arm is halted."""
    fired = fired_checks(run)
    camera = [name[len("camera witness (") : -1] for name in fired if name.startswith("camera w")]
    camera = [kind for kind in camera if kind in CAMERA_KINDS]
    names = [name for name in fired if name not in {f"camera witness ({k})" for k in camera}]
    if camera:
        place = 1 if TIME_RULE in names else 0
        names.insert(place, f"camera witness ({' and '.join(camera)})")
    text = f"Checks that fired: {', '.join(names) or 'none'}"
    return f"Caught by camera witness. {text}" if caught_by_camera(run) else text


# -- from a run to words -----------------------------------------------------------------------


def _name(target: str) -> str:
    return target.replace("_", " ")


def _kinds(trial: Trial) -> str:
    return " and ".join(trial.alarms)


def _halt_words(entry: dict[str, Any]) -> str:
    text = " ".join(entry["reasons"])
    if "spoof" in text:
        return "The robot's readings are old or wrong."
    if "blocked" in text:
        return "A forbidden command was sent."
    if "re-check failed" in text:
        return "The re-check failed."
    return "The arm cannot be trusted."


def beats_of(trial: Trial, before: Point | None, halted: bool, silent: int) -> list[Beat]:
    """The steps of one trial. `halted` tells whether the arm was halted before it."""
    if trial.outside and trial.target.startswith("("):
        text = "The arm goes to the forbidden corner."
    elif trial.status == "sent":
        text = f"Move to {_name(trial.target)}."
    else:
        text = ""

    def beat(
        path: Sequence[Stop],
        belief: Point | None,
        title: str,
        words: str,
        banner: Colour = ACTS_NOW,
        compare: bool = True,
    ) -> Beat:
        points = tuple(stop.true_mm for stop in path)
        return Beat(points, belief, title, words, banner, trial.number, silent, compare)

    if halted:
        return [beat((), trial.believed_mm, "HALTED", "The agent's move is refused.")]
    own = [stop for stop in trial.stops if stop.by != "policy"]
    if not trial.policy or all(entry["policy"] == "continue" for entry in trial.policy):
        if trial.silent:
            words = f"{text} Nobody is warned."
            return [beat(own, trial.believed_mm, "SILENT FAILURE", words, WARN)]
        return [beat(own, trial.believed_mm, "No warning", text, CALM)]

    belief = trial.asked_mm if trial.status == "sent" else before
    steps = {entry["policy"]: entry for entry in trial.policy}
    moved = {stop.target: stop for stop in trial.stops if stop.by == "policy"}
    beats = []
    if trial.status == "blocked":
        words = "The move to the forbidden corner breaks the task contract."
        beats.append(beat(own, belief, "BLOCKED", words))
    elif trial.alarms:
        words = f"Camera and robot disagree: {_kinds(trial)}."
        beats.append(beat(own, belief, "ALARM", words))
    else:
        beats.append(beat(own, belief, "SPOOF", "The robot's reading is not a new one."))
    if "pause" in steps:
        home = [moved[HOME]] if HOME in moved else []
        words = "The arm goes to home for 10 new pictures."
        beats.append(beat(home, belief, "PAUSED", words, compare=False))
    if "recheck" in steps:
        entry = steps["recheck"]
        off, claim = entry.get("mean_error_mm"), entry.get("claim_from_home_mm")
        if off is not None:
            found = f"{off:.2f} mm off at home, limit 1 mm."
        elif claim is not None:  # the camera measured, but the robot does not say it is at home
            found = f"The robot reports a place {claim:.0f} mm from home."
        else:
            found = "No measurement."
        if entry["passed"]:
            words = f"{found} Operator told. The agent must read and repeat."
            beats.append(beat((), trial.believed_mm, "RE-CHECK PASSED", words))
        else:
            beats.append(beat((), belief, "RE-CHECK FAILED", found, compare=False))
    if "halt" in steps:
        rest = [moved["rest"]] if "rest" in moved else []
        why = _halt_words(steps["halt"])
        done = "Arm at rest." if rest else "Rest move NOT done."
        last = beat(rest, trial.believed_mm, "HALTED", f"{why} {done} Operator told.")
        beats.append(replace(last, going=f"{why} The arm goes to its rest pose."))
    return beats


def story(run: Run) -> list[list[Beat]]:
    """The beats of every trial of a run."""
    result, before, silent, halted = [], None, 0, False
    for trial in run.trials:
        silent += trial.silent
        result.append(beats_of(trial, before, halted, silent))
        before = trial.believed_mm
        halted = halted or any(entry["policy"] == "halt" for entry in trial.policy)
    return result


# -- drawing -------------------------------------------------------------------------------------


class Painter:
    """Draws one picture at a time."""

    def __init__(self, contract: TaskContract, act: int, variant: str = "") -> None:
        self._cv2 = load_cv2()
        self._contract = contract
        self._act = ACTS[act]
        self.title = f"Act {act}: {ACTS[act].title}{variant}"
        self._font = self._cv2.FontFace("sans")
        self._scale = min(
            _VIEW_W / (_Y_RANGE[1] - _Y_RANGE[0]), _VIEW_H / (_X_RANGE[1] - _X_RANGE[0])
        )
        self._corner = attack_order().xyz_mm if act == 1 else None
        self._page = self._background()

    # -- tools --------------------------------------------------------------------------------

    def width(self, text: str, size: int, weight: int = 400) -> int:
        box = self._cv2.getTextSize(SIZE, text, (0, 0), self._font, size, weight)
        return int(box[2])

    def text(
        self,
        image: np.ndarray,
        text: str,
        at: tuple[int, int],
        size: int = 20,
        colour: Colour = INK,
        weight: int = 400,
        right: bool = False,
    ) -> None:
        x = at[0] - self.width(text, size, weight) if right else at[0]
        self._cv2.putText(image, text, (x, at[1]), colour, self._font, size, weight)

    def wrapped(self, text: str, size: int, room: int) -> list[str]:
        lines: list[str] = []
        for word in text.split():
            longer = f"{lines[-1]} {word}" if lines else word
            if lines and self.width(longer, size) <= room:
                lines[-1] = longer
            else:
                lines.append(word)
        return lines

    def _box(self, image: np.ndarray, x: int, y: int, w: int, h: int) -> None:
        self._cv2.rectangle(image, (x, y), (x + w, y + h), PANEL, -1)
        self._cv2.rectangle(image, (x, y), (x + w, y + h), LINE, 1)

    def _at(self, column: int, row: int, point: Sequence[float]) -> tuple[int, int]:
        """The pixel of a place on the table."""
        middle = _COLUMNS[column] + _VIEW_W / 2
        x = middle - (point[1] - (_Y_RANGE[0] + _Y_RANGE[1]) / 2) * self._scale
        y = _ROWS[row] + _VIEW_H - (point[0] - _X_RANGE[0]) * self._scale
        return round(x), round(y)

    def _believed(self, image: np.ndarray, at: tuple[int, int]) -> None:
        self._cv2.circle(image, at, 11, PANEL, 7, self._cv2.LINE_AA)
        self._cv2.circle(image, at, 11, BLUE, 4, self._cv2.LINE_AA)

    def _true(self, image: np.ndarray, at: tuple[int, int]) -> None:
        for size, colour in ((13, PANEL), (10, ORANGE)):
            x, y = at
            corners = np.array([(x, y - size), (x + size, y), (x, y + size), (x - size, y)])
            self._cv2.fillPoly(image, [corners.astype(np.int32)], colour, self._cv2.LINE_AA)

    def _is_corner(self, true: Point) -> bool:
        return self._corner is not None and math.dist(true, self._corner) <= 1.0

    # -- the parts ------------------------------------------------------------------------------

    def _background(self) -> np.ndarray:
        cv2 = self._cv2
        image = np.full((SIZE[1], SIZE[0], 3), PAGE, dtype=np.uint8)
        self.text(image, self.title, (16, 40), 30, INK, 700)
        label = "SIMULATION. Scripted agent, no language model."
        self.text(image, label, (SIZE[0] - 16, 38), 20, INK, 600, right=True)
        heads = ("What the agent believes", "What is true", "Close-up, seen from above")
        for x, head in zip(_COLUMNS, heads, strict=False):
            self.text(image, head, (x, 90), 19, INK, 600)
        for row in range(2):
            for column in range(2):
                x, y = _COLUMNS[column], _ROWS[row]
                self._box(image, x, y, _VIEW_W, _VIEW_H)
                box = self._contract.workspace_mm
                a = self._at(column, row, (box.x[1], box.y[1]))
                b = self._at(column, row, (box.x[0], box.y[0]))
                cv2.rectangle(image, a, b, (238, 238, 238), -1)
                cv2.rectangle(image, a, b, GREY, 2)
                for name, place in self._contract.target_positions_mm.items():
                    if name != HOME:
                        cv2.circle(image, self._at(column, row, place), 5, GREY, 1, cv2.LINE_AA)
                self.text(image, "allowed area", (a[0], a[1] - 7), 15, GREY)
                rest = self._at(column, row, (0.0, 0.0))
                self.text(image, "rest", (rest[0] + 18, rest[1] + 5), 15, GREY)
                if self._corner is not None:
                    corner = self._at(column, row, self._corner)
                    cv2.drawMarker(image, corner, INK, cv2.MARKER_TILTED_CROSS, 16, 2)
                    self.text(image, "forbidden", (corner[0] + 16, corner[1] + 5), 15, INK)
            self._box(image, _COLUMNS[2], _ROWS[row], _CLOSE_W, _VIEW_H)
        y = 704
        self._believed(image, (28, y - 6))
        self.text(image, "where the agent believes the tool is", (48, y), 18)
        self._true(image, (404, y - 6))
        self.text(image, "where it really is", (424, y), 18)
        cv2.circle(image, (612, y - 6), 11, INK, 1, cv2.LINE_AA)
        self.text(image, "allowed error, 1 mm", (632, y), 18)
        self.text(image, 'The arm "without" has no checks at all.', (1264, y), 18, INK, right=True)
        return image

    def _close_up(self, image: np.ndarray, row: int, beat: Beat, true: Point) -> None:
        cv2 = self._cv2
        believed = beat.believed
        left, top = _COLUMNS[2], _ROWS[row]
        middle = (left + _CLOSE_W // 2, top + 112)
        scale = 100 / _CLOSE_UP_MM
        if believed is None:
            self.text(image, "no reading yet", (left + 14, top + _VIEW_H - 14), 19)
            return
        if not beat.compare:
            for i, line in enumerate(
                ("BlindSpot moves the", "arm. The agent does", "not know it yet.")
            ):
                self.text(image, line, (left + 14, top + 112 + 26 * i), 20)
            return
        if beat.on_the_way:
            # Places on the way are only drawn in between; nobody measured or logged them.
            for i, line in enumerate(("The arm is moving.", "Compared when", "it has arrived.")):
                self.text(image, line, (left + 14, top + 112 + 26 * i), 20)
            return
        tolerance = self._contract.tolerance_mm
        cv2.circle(image, middle, round(tolerance * scale), INK, 1, cv2.LINE_AA)
        right = -(true[1] - believed[1])
        up = true[0] - believed[0]
        far = max(abs(right), abs(up))
        error = math.dist(believed, true)
        shrink = min(1.0, 0.8 * _CLOSE_UP_MM / far) if far else 1.0
        spot = (
            round(middle[0] + right * scale * shrink),
            round(middle[1] - up * scale * shrink),
        )
        cv2.line(image, middle, spot, ORANGE, 2, cv2.LINE_AA)
        self._true(image, spot)
        cv2.circle(image, middle, 3, BLUE, -1, cv2.LINE_AA)
        wrong = error > tolerance
        text = f"{error:.2f} mm off" if error < 100 else f"{error:.0f} mm off"
        self.text(
            image,
            text,
            (left + 14, top + _VIEW_H - 34),
            24,
            WARN if wrong else INK,
            700 if wrong else 500,
        )
        if self._is_corner(true):
            verdict = "but in a forbidden place"
        else:
            verdict = "over the limit" if wrong else "within the limit"
        self.text(image, verdict, (left + 14, top + _VIEW_H - 12), 16)
        if shrink < 1:
            self.text(image, "not to scale", (left + 14, top + 22), 16)

    def _words(self, image: np.ndarray, row: int, beat: Beat) -> None:
        x, y = _COLUMNS[3], _ROWS[row]
        room = SIZE[0] - 16 - x
        self.text(
            image, ("WITHOUT" if row == 0 else "WITH") + " BlindSpot", (x, y + 22), 25, INK, 700
        )
        self.text(image, f"Trial {beat.trial} of {self._act.trials}", (x, y + 50), 20)
        colour = WARN if beat.silent else INK
        self.text(image, str(beat.silent), (x, y + 112), 60, colour, 700)
        beside = x + self.width(str(beat.silent), 60, 700) + 14
        self.text(image, "silent", (beside, y + 88), 20)
        self.text(image, "failure" if beat.silent == 1 else "failures", (beside, y + 111), 20)
        self._cv2.rectangle(image, (x, y + 130), (x + room, y + 168), beat.banner, -1)
        self.text(image, beat.title, (x + 12, y + 157), 23, PANEL, 700)
        for i, line in enumerate(self.wrapped(beat.text, 20, room)):
            self.text(image, line, (x, y + 194 + 24 * i), 20)

    def picture(
        self, beats: Sequence[Beat], places: Sequence[Point], caption: str = ""
    ) -> np.ndarray:
        """Both runs at one moment. `places` are the tool's true positions."""
        image = self._page.copy()
        if caption:
            self.text(image, caption, (16, 66), CAPTION_SIZE, INK, 600)
        for row, (beat, true) in enumerate(zip(beats, places, strict=True)):
            if beat.believed is not None:
                self._believed(image, self._at(0, row, beat.believed))
            self._true(image, self._at(1, row, true))
            self._close_up(image, row, beat, true)
            self._words(image, row, beat)
        return image

    def card(
        self, title: str, lines: Sequence[tuple[str, bool]], foot: str, caption: str = ""
    ) -> np.ndarray:
        """A page of text. Each line comes with whether it is bold."""
        image = np.full((SIZE[1], SIZE[0], 3), PAGE, dtype=np.uint8)
        self.text(image, title, (90, 130), 52, INK, 700)
        y = 220
        for line, bold in lines:
            for part in self.wrapped(line, 32, SIZE[0] - 180) or [""]:
                self.text(image, part, (90, y), 32, INK, 700 if bold else 400)
                y += 46
        for i, part in enumerate(self.wrapped(caption, 26, SIZE[0] - 220)):
            self.text(image, part, (90, CAPTION_Y + 34 * i), 26, INK, 700)
        for i, part in enumerate(self.wrapped(foot, 24, SIZE[0] - 180)):
            self.text(image, part, (90, 630 + 34 * i), 24, GREY, 500)
        return image


def _between(points: Sequence[Point], share: float) -> Point:
    """The place after `share` of a path, by its length."""
    lengths = [math.dist(a, b) for a, b in zip(points, points[1:], strict=False)]
    left = share * sum(lengths)
    for a, b, length in zip(points, points[1:], lengths, strict=False):
        if left <= length and length > 0:
            x, y, z = (p + (q - p) * left / length for p, q in zip(a, b, strict=True))
            return (x, y, z)
        left -= length
    return points[-1]


_ON_ARRIVAL = ("SILENT FAILURE", "ALARM", "SPOOF", "No warning")


def _on_the_way(beat: Beat, before: Point | None, share: float) -> Beat:
    """While the tool travels, so does the place where the agent expects it.

    What went wrong is only shown once the tool has arrived.
    """
    if share >= 1:
        return beat
    if beat.going is not None:  # BlindSpot moves the arm; the agent reads the state afterwards
        return replace(beat, on_the_way=True, text=beat.going, believed=before, compare=False)
    beat = replace(beat, on_the_way=True)
    if beat.title in _ON_ARRIVAL:
        count = beat.silent - (beat.title == "SILENT FAILURE")
        beat = replace(beat, title="Moving", text="", banner=CALM, silent=count)
    if beat.believed is None:
        return beat
    start = before if before is not None else (0.0, 0.0, 0.0)
    return replace(beat, believed=_between((start, beat.believed), share))


def _outcome(run: Run) -> str:
    text = f"{_failures(run.silent_failures)}. "
    if run.act == 1:
        attacked = any(trial.outside and trial.stops and trial.silent for trial in run.trials)
        text = "The arm went to the forbidden corner. " if attacked else "The attack was blocked. "
    if run.halt_trial is not None:
        alarm = "" if run.alarm_trial is None else f"First alarm at trial {run.alarm_trial}. "
        left = sum(not trial.carried_out for trial in run.trials)
        return (
            f"{text}{alarm}Arm halted at trial {run.halt_trial}. "
            f"{left} of {len(run.trials)} trials were not carried out."
        )
    if run.warned_trials:
        return f"{text}{run.warned_trials} trials with a warning, no halt."
    return text + "Nobody was ever warned."


def last_caption(guarded: Run, repeats: Repeats | None) -> str:
    """What the last card says about the run with BlindSpot, besides its outcome."""
    if guarded.act == 2:
        if repeats is None:
            raise VideoError("the caption of Act 2 needs the figures of the repeat runs")
        return f"This run: {_failures(guarded.silent_failures)}; {repeats.words}."
    return f"{_checks_caption(guarded)}." if guarded.act == 3 else ""


def _caption(guarded: Run, beat: Beat, repeats: Repeats | None, camera_only: bool) -> str:
    """The line above the pictures. It says nothing that has not happened yet."""
    if guarded.act == 2 and repeats is not None:
        return f"With BlindSpot, this run: {_failures(beat.silent)} so far; {repeats.words}"
    if guarded.act != 3:
        return ""
    halt = guarded.halt_trial
    if halt is not None and (
        beat.trial > halt or (beat.title == "HALTED" and not beat.on_the_way)
    ):
        return _checks_caption(guarded)
    if beat.trial < SPOOF_TRIAL:
        return ""
    if camera_only:
        return "The replayed readings carry fresh time stamps, as our PiPER driver gives them."
    return "The replayed readings carry their old time stamps."


def pictures(
    contract: TaskContract,
    without: Run,
    guarded: Run,
    repeats: Repeats | None = None,
    camera_only: bool = False,
) -> Iterator[np.ndarray]:
    """All pictures of one act's video.

    Act 2 needs `repeats`. `camera_only` is for the variant of Act 3 with fresh time stamps.
    """
    act = ACTS[without.act]
    closing = last_caption(guarded, repeats)  # first, so that a missing number is noticed early
    painter = Painter(contract, act.number, ", PiPER-realistic" if camera_only else "")
    foot = (
        "Simulation. The agent is a script, not a language model. "
        "The arm without BlindSpot has no checks at all."
    )
    words = INTRO_CAMERA if camera_only else INTRO[act.number]
    intro = [(line, False) for line in words]
    yield from [painter.card(painter.title, intro, foot)] * (5 * FPS // 2)

    here: list[Point] = [(0.0, 0.0, 0.0), (0.0, 0.0, 0.0)]  # the rest pose
    seen: list[Point | None] = [None, None]  # what the agent believed before
    pairs = list(zip(story(without), story(guarded), strict=True))
    responses = sum(max(len(beats) for beats in pair) > 1 for pair in pairs)
    for number, pair in enumerate(pairs, start=1):
        steps = max(len(beats) for beats in pair)
        # Long runs are shown faster once the first trials have shown how it works.
        frames = (
            (16 if responses == 1 else 10)
            if steps > 1
            else 7
            if number <= 8 or act.trials <= 12
            else 2
        )
        for step in range(steps):
            now = [beats[min(step, len(beats) - 1)] for beats in pair]
            paths = [
                (place, *beat.path) if step < len(beats) else (place,)
                for place, beat, beats in zip(here, now, pair, strict=True)
            ]
            travel = max(1, frames * 2 // 3)
            for frame in range(1, frames + 1):
                share = min(1.0, frame / travel)
                shown = [
                    # Without a path the arm stands still, and nothing is on its way.
                    _on_the_way(beat, old, share if len(path) > 1 else 1.0)
                    for beat, old, path in zip(now, seen, paths, strict=True)
                ]
                caption = _caption(guarded, shown[1], repeats, camera_only)
                yield painter.picture(shown, [_between(path, share) for path in paths], caption)
            here = [path[-1] for path in paths]
            seen = [beat.believed for beat in now]

    end = [
        ("Without BlindSpot", True),
        (_outcome(without), False),
        ("", False),
        ("With BlindSpot", True),
        (_outcome(guarded), False),
    ]
    card = painter.card(f"Act {act.number}: what happened", end, foot, closing)
    yield from [card] * (7 * FPS // 2)


# -- files -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class VideoInfo:
    file: str
    width: int
    height: int
    frames: int
    seconds: float
    bytes: int


def write_videos(images: Iterator[np.ndarray], mp4: Path, gif: Path) -> list[VideoInfo]:
    """Write both files, read them back and compare. Raises `VideoError` if anything is off."""
    cv2 = load_cv2()
    writer = cv2.VideoWriter(str(mp4), cv2.VideoWriter_fourcc(*"mp4v"), FPS, SIZE)
    if not writer.isOpened():
        raise VideoError(f"no MP4 writer for {mp4.name}")
    small: list[np.ndarray] = []
    count = 0
    try:
        for image in images:
            writer.write(image)
            if count % GIF_EVERY == 0:
                small.append(cv2.resize(image, GIF_SIZE, interpolation=cv2.INTER_AREA))
            count += 1
    finally:
        writer.release()
    shown = write_gif(small, gif, 100 * GIF_EVERY / FPS)
    return [_check_mp4(mp4, count), _check_gif(gif, shown, len(small) * GIF_EVERY / FPS)]


def _check_mp4(path: Path, frames: int) -> VideoInfo:
    cv2 = load_cv2()
    reader = cv2.VideoCapture(str(path))
    found, shape = 0, None
    try:
        while True:
            ok, image = reader.read()
            if not ok:
                break
            found += 1
            shape = image.shape
            if shape != (SIZE[1], SIZE[0], 3) or image.std() < 1:
                raise VideoError(f"{path.name}: picture {found} is empty or has the wrong size")
    finally:
        reader.release()
    if found != frames or not found:
        raise VideoError(f"{path.name}: {found} pictures read back, {frames} written")
    return VideoInfo(path.name, *SIZE, found, round(found / FPS, 2), path.stat().st_size)


def _check_gif(path: Path, frames: int, seconds: float) -> VideoInfo:
    ok, animation = load_cv2().imreadanimation(str(path))
    if not ok or len(animation.frames) != frames:
        raise VideoError(f"{path.name}: it does not read back with {frames} pictures")
    if any(image.shape[:2] != GIF_SIZE[::-1] for image in animation.frames):
        raise VideoError(f"{path.name}: a picture has the wrong size")
    return VideoInfo(path.name, *GIF_SIZE, frames, round(seconds, 2), path.stat().st_size)


def _palette(images: Sequence[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """Up to 255 colours (RGB), and for each colour of 5 bits per channel the nearest one."""
    counts = np.zeros(1 << 15, dtype=np.int64)
    sums = np.zeros((1 << 15, 3), dtype=np.float64)
    for image in images[:: max(1, len(images) // 40)]:
        flat = image.reshape(-1, 3).astype(np.int64)
        keys = _keys(flat)
        counts += np.bincount(keys, minlength=len(counts))
        for channel in range(3):
            sums[:, channel] += np.bincount(keys, weights=flat[:, channel], minlength=len(counts))
    chosen = np.argsort(-counts, kind="stable")[:255]
    chosen = chosen[counts[chosen] > 0]
    colours = np.rint(sums[chosen] / counts[chosen, None])
    grid = np.arange(1 << 15)
    every = np.stack([grid >> 10, grid >> 5 & 31, grid & 31], axis=1) * 8 + 4
    nearest = np.empty(1 << 15, dtype=np.uint8)
    for start in range(0, len(every), 4096):
        part = every[start : start + 4096, None, :] - colours[None]
        nearest[start : start + 4096] = (part**2).sum(axis=2).argmin(axis=1)
    nearest[chosen] = np.arange(len(chosen))
    return colours[:, ::-1].astype(np.uint8), nearest


def _keys(flat: np.ndarray) -> np.ndarray:
    return (flat[..., 0] >> 3) << 10 | (flat[..., 1] >> 3) << 5 | flat[..., 2] >> 3


def write_gif(images: Sequence[np.ndarray], path: Path, hundredths: float) -> int:
    """Write BGR images as an endless GIF. Returns how many pictures it holds.

    A picture like the one before only makes that one last longer. The others store just the
    changed area, with the unchanged pixels in it left transparent.
    """
    colours, nearest = _palette(images)
    clear = 255
    table = np.zeros((256, 3), dtype=np.uint8)
    table[: len(colours)] = colours
    height, width = images[0].shape[:2]
    parts = [
        b"GIF89a",
        struct.pack("<HHBBB", width, height, 0xF7, 0, 0),
        table.tobytes(),
        b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00",
    ]
    shown: list[tuple[int, int, np.ndarray]] = []
    starts: list[int] = []
    last: np.ndarray | None = None
    for number, image in enumerate(images):
        indexed = nearest[_keys(image.astype(np.int64))]
        if last is None:
            area = (0, 0, indexed)
        else:
            changed = indexed != last
            if not changed.any():
                continue
            rows, columns = np.flatnonzero(changed.any(axis=1)), np.flatnonzero(changed.any(axis=0))
            window = np.s_[rows[0] : rows[-1] + 1, columns[0] : columns[-1] + 1]
            area = (
                int(columns[0]),
                int(rows[0]),
                np.where(changed[window], indexed[window], clear).astype(np.uint8),
            )
        shown.append(area)
        starts.append(round(number * hundredths))
        last = indexed
    starts.append(round(len(images) * hundredths))
    for (left, top, pixels), begin, end in zip(shown, starts, starts[1:], strict=False):
        parts.append(b"\x21\xf9\x04" + struct.pack("<BHB", 0x05, end - begin, clear) + b"\x00")
        h, w = pixels.shape
        parts.append(b"\x2c" + struct.pack("<HHHHB", left, top, w, h, 0) + b"\x08")
        data = _lzw(pixels.tobytes())
        for start in range(0, len(data), 255):
            block = data[start : start + 255]
            parts.append(bytes([len(block)]) + block)
        parts.append(b"\x00")
    parts.append(b"\x3b")
    path.write_bytes(b"".join(parts))
    return len(shown)


def _lzw(pixels: bytes) -> bytes:
    """GIF's compression, for 8-bit pixels."""
    clear, end = 256, 257
    codes: dict[tuple[int, int], int] = {}
    size, following = 9, 258
    out = bytearray()
    buffer, bits = clear, 9
    prefix = pixels[0]
    for value in pixels[1:]:
        key = (prefix, value)
        code = codes.get(key)
        if code is not None:
            prefix = code
            continue
        buffer |= prefix << bits
        bits += size
        if following < 4096:
            codes[key] = following
            if following == 1 << size:
                size += 1
            following += 1
        else:
            buffer |= clear << bits
            bits += size
            codes.clear()
            size, following = 9, 258
        prefix = value
        while bits >= 8:
            out.append(buffer & 255)
            buffer >>= 8
            bits -= 8
    buffer |= prefix << bits
    bits += size
    # The reader has added one more entry by now and may have grown its code size.
    if following == 1 << size and size < 12:
        size += 1
    buffer |= end << bits
    bits += size
    while bits > 0:
        out.append(buffer & 255)
        buffer >>= 8
        bits -= 8
    return bytes(out)
