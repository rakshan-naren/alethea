"""Cameras for the reality witness: a simulated one and a real one.

`SimCamera` draws what a real camera above the table would see, with the tool at its TRUE
position, which it gets from a function. It never learns the claimed position.

`OpenCvCamera` reads a real camera. UNVERIFIED: it has only been tested with a fake
capture object, never with a camera. The assumptions are tagged UNVERIFIED[Cn] and listed
in DECISIONS.md. Importing this module or making an `OpenCvCamera` opens nothing.
"""

from __future__ import annotations

import abc
import math
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from blindspot.core.config import get_rng
from blindspot.witness.markers import (
    SIM_LAYOUT,
    SIM_LENS,
    Lens,
    MarkerLayout,
    Point,
    load_cv2,
    marker_corners_mm,
)


class CameraError(RuntimeError):
    """The camera could not be opened."""


class Camera(abc.ABC):
    """Gives one new image at a time."""

    lens: Lens

    def open(self) -> None:  # noqa: B027
        """Start the camera. Raises `CameraError` if that fails."""

    def close(self) -> None:  # noqa: B027
        """Stop the camera."""

    @abc.abstractmethod
    def read(self) -> np.ndarray | None:
        """An 8-bit image taken after this call began, or None. Must return in bounded time."""

    def __enter__(self) -> Camera:
        self.open()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


# -- simulation ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CameraPose:
    """Where the camera is, in the base frame, and how it is turned.

    `rotation` takes base-frame directions to camera-frame directions.
    """

    position_mm: Point
    rotation: np.ndarray = field(compare=False)

    @classmethod
    def looking_down(
        cls, position_mm: Point, turn_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    ) -> CameraPose:
        """Facing straight down with the top of the image towards +x, then turned."""
        straight = np.array([[0.0, -1.0, 0.0], [-1.0, 0.0, 0.0], [0.0, 0.0, -1.0]])
        return cls(position_mm, _rotation(turn_deg) @ straight)

    def pushed(
        self,
        shift_mm: Sequence[float] = (0.0, 0.0, 0.0),
        turn_deg: Sequence[float] = (0.0, 0.0, 0.0),
    ) -> CameraPose:
        """Moved in the base frame and turned about the camera's own axes."""
        position = tuple(float(p + s) for p, s in zip(self.position_mm, shift_mm, strict=True))
        return CameraPose(position, _rotation(turn_deg) @ self.rotation)

    def project(self, points_mm: np.ndarray, lens: Lens) -> np.ndarray:
        """Pixel positions of points in the base frame (pinhole, no lens distortion)."""
        local = (np.asarray(points_mm, dtype=float) - self.position_mm) @ self.rotation.T
        if not (local[:, 2] > 0).all():
            raise ValueError("a point is behind the camera")
        u = lens.fx * local[:, 0] / local[:, 2] + lens.cx
        v = lens.fy * local[:, 1] / local[:, 2] + lens.cy
        return np.stack([u, v], axis=1)


def _rotation(turn_deg: Sequence[float]) -> np.ndarray:
    """Rotation by a vector: its direction is the axis, its length the angle in degrees."""
    vector = np.radians(np.asarray(turn_deg, dtype=float))
    angle = float(np.linalg.norm(vector))
    if angle == 0:
        return np.eye(3)
    x, y, z = vector / angle
    cross = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    return np.eye(3) + math.sin(angle) * cross + (1 - math.cos(angle)) * cross @ cross


# 1.2 m above the table over the middle of the area, and not quite square to it, since no
# mount is.
SIM_POSE = CameraPose.looking_down((350.0, 0.0, 1200.0), (1.0, 0.5, 1.0))

# Grey levels, 0 to 255: not pure black and white, as in a normally lit picture.
_TABLE, _PAPER, _INK = 130.0, 215.0, 40.0
_SAMPLES = 8  # each pixel is the mean of 8 x 8 points


class SimCamera(Camera):
    """Renders the markers in true perspective, height included, with blur and noise.

    A pixel is the mean brightness of the points it covers, so edges are not jagged. The
    arm itself, shadows, uneven light and lens distortion are not simulated.
    """

    def __init__(
        self,
        true_position: Callable[[], Point],
        lens: Lens = SIM_LENS,
        layout: MarkerLayout = SIM_LAYOUT,
        pose: CameraPose = SIM_POSE,
        blur_px: float = 0.8,
        noise_levels: float = 2.0,
        rng: np.random.Generator | None = None,
    ) -> None:
        if lens.distortion:
            raise ValueError("SimCamera cannot draw lens distortion")
        if not (math.isfinite(blur_px) and blur_px >= 0):
            raise ValueError("blur_px must be a finite number >= 0")
        if not (math.isfinite(noise_levels) and noise_levels >= 0):
            raise ValueError("noise_levels must be a finite number >= 0")
        self._cv2 = cv2 = load_cv2()
        self._true_position = true_position
        self.lens = lens
        self.layout = layout
        self.pose = pose
        self.blur_px = blur_px
        self.noise_levels = noise_levels
        self._rng = rng if rng is not None else get_rng()
        dictionary = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, layout.dictionary))
        self._cells = dictionary.markerSize + 2  # with the black border
        self._patterns = {
            i: cv2.aruco.generateImageMarker(dictionary, i, self._cells) > 0
            for i in (*layout.reference_mm, layout.tool_id)
        }
        self.reference_mm: dict[int, Point] = dict(layout.reference_mm)
        self.hidden: set[int] = set()  # ids of covered markers
        self.frozen = False  # keep sending the last image
        self.dead = False  # send nothing
        self._last: np.ndarray | None = None
        self._still: tuple[Any, np.ndarray] | None = None  # the table, redrawn on a change

    def push(
        self,
        shift_mm: Sequence[float] = (0.0, 0.0, 0.0),
        turn_deg: Sequence[float] = (0.0, 0.0, 0.0),
    ) -> None:
        """Knock the camera out of place."""
        self.pose = self.pose.pushed(shift_mm, turn_deg)

    def read(self) -> np.ndarray | None:
        if self.dead:
            return None
        if self.frozen and self._last is not None:
            return self._last.copy()
        image = self.render().astype(np.float32)
        if self.noise_levels:
            noise = self._rng.standard_normal(image.shape, dtype=np.float32)
            noise *= self.noise_levels
            image += noise
        np.rint(image, out=image)
        np.clip(image, 0, 255, out=image)
        self._last = image.astype(np.uint8)
        return self._last.copy()

    def render(self) -> np.ndarray:
        """The image before sensor noise, in grey levels."""
        canvas = self._table().copy()
        if self.layout.tool_id not in self.hidden:
            tip = np.asarray(self._true_position(), dtype=float)
            if tip.shape != (3,) or not np.isfinite(tip).all():
                raise ValueError("the true position must be three finite numbers")
            centre = tip + self.layout.tool_offset_mm
            self._draw(canvas, self.layout.tool_id, centre, self.layout.tool_size_mm)
        if self.blur_px:
            canvas = self._cv2.GaussianBlur(canvas, (0, 0), self.blur_px)
        return canvas

    def _table(self) -> np.ndarray:
        shown = {i: p for i, p in self.reference_mm.items() if i not in self.hidden}
        key = (self.pose.position_mm, self.pose.rotation.tobytes(), tuple(sorted(shown.items())))
        if self._still is None or self._still[0] != key:
            canvas = np.full((self.lens.height, self.lens.width), _TABLE, dtype=np.float32)
            for marker_id, centre in shown.items():
                self._draw(canvas, marker_id, centre, self.layout.reference_size_mm)
            self._still = (key, canvas)
        return self._still[1]

    def _draw(self, canvas: np.ndarray, marker_id: int, centre: Any, size: float) -> None:
        """Draw one marker with a white margin of one cell, over what is there."""
        cell = size / self._cells
        corners = marker_corners_mm(centre, size)
        outline = self.pose.project(marker_corners_mm(centre, size + 2 * cell), self.lens)
        left, top = np.floor(outline.min(axis=0)).astype(int) - 1
        right, bottom = np.ceil(outline.max(axis=0)).astype(int) + 2
        left, top = max(left, 0), max(top, 0)
        right, bottom = min(right, self.lens.width), min(bottom, self.lens.height)
        if left >= right or top >= bottom:
            return

        # A point (a, b) of the marker plane, in cells from the marker's top-left corner,
        # is at origin + a*across + b*down. That gives a homography to pixels.
        origin = corners[0] - np.asarray(self.pose.position_mm)
        across = (corners[1] - corners[0]) / self._cells
        down = (corners[3] - corners[0]) / self._cells
        plane = self.pose.rotation @ np.stack([across, down, origin], axis=1)
        to_plane = np.linalg.inv(self.lens.matrix @ plane)

        n = self._cells
        # Lookup with the white margin around the pattern, and nothing drawn around that.
        values = np.zeros((n + 4, n + 4), dtype=np.float32)
        values[1:-1, 1:-1] = _PAPER
        values[2:-2, 2:-2] = np.where(self._patterns[marker_id], _PAPER, _INK)
        filled = (values > 0).astype(np.float32)

        def cell_at(u: np.ndarray, v: np.ndarray) -> np.ndarray:
            """Index into `values` of the cell that each image point lies in."""
            h = to_plane
            w = h[2, 0] * u + h[2, 1] * v + h[2, 2]
            a = np.floor((h[0, 0] * u + h[0, 1] * v + h[0, 2]) / w)
            b = np.floor((h[1, 0] * u + h[1, 1] * v + h[1, 2]) / w)
            index = (np.clip(b, -2, n + 1) + 2) * (n + 4) + np.clip(a, -2, n + 1) + 2
            return index.astype(np.intp)

        # Pixel i covers i - 0.5 to i + 0.5. If its four corners lie in one cell, all of it
        # does, because the cells and the pixel are convex.
        edges = cell_at(
            np.arange(left, right + 1) - 0.5, (np.arange(top, bottom + 1) - 0.5)[:, None]
        )
        first = edges[:-1, :-1]
        whole = (first == edges[1:, :-1]) & (first == edges[:-1, 1:]) & (first == edges[1:, 1:])
        covered, drawn = filled.take(first), values.take(first)
        rows, columns = np.nonzero(~whole)
        step = (np.arange(_SAMPLES) + 0.5) / _SAMPLES - 0.5
        mixed = cell_at(
            (columns + left)[:, None, None] + step, (rows + top)[:, None, None] + step[:, None]
        )
        covered[rows, columns] = filled.take(mixed).mean(axis=(1, 2))
        drawn[rows, columns] = values.take(mixed).mean(axis=(1, 2))
        area = canvas[top:bottom, left:right]
        area *= 1 - covered
        area += drawn


# -- real camera ----------------------------------------------------------------------------


class _Stream:
    """One run of the reading thread. A new `open()` never shares it with an old thread."""

    def __init__(self) -> None:
        self.changed = threading.Condition()
        self.stop = threading.Event()
        self.opened = False
        self.ended = False
        self.problem = ""
        self.count = 0  # good frames so far
        self.image: Any = None


class OpenCvCamera(Camera):
    """A real camera through `cv2.VideoCapture`. UNVERIFIED: never run with a camera.

    Drivers keep a few old frames in a buffer, so a plain read can show the arm where it
    was. A thread therefore reads all the time, and `read()` skips `skip_frames` frames
    and gives the next one. Every wait has a limit, even if the camera driver hangs.

    UNVERIFIED[C4]: that no driver buffers more than `skip_frames` frames.
    UNVERIFIED[C5]: that the camera accepts this image size and fixed focus. A frame of
    another size is refused, since the lens data would not fit; a changed focus is not noticed.
    UNVERIFIED[C6]: that a camera on this computer opens and gives frames within the limits.
    """

    def __init__(
        self,
        index: int,
        lens: Lens,
        capture_factory: Callable[[int], Any] | None = None,
        open_timeout_s: float = 10.0,
        read_timeout_s: float = 2.0,
        skip_frames: int = 4,
    ) -> None:
        for name, value in (("open_timeout_s", open_timeout_s), ("read_timeout_s", read_timeout_s)):
            if not (math.isfinite(value) and value > 0):
                raise ValueError(f"{name} must be a finite number above 0")
        if skip_frames < 1:
            # The frame being read when read() is called may have been taken before it.
            raise ValueError("skip_frames must be at least 1")
        self.lens = lens
        self.problem = ""  # why the last read() gave None
        self._index = index
        self._factory = capture_factory
        self._open_timeout_s = open_timeout_s
        self._read_timeout_s = read_timeout_s
        self._skip = skip_frames
        self._stream: _Stream | None = None
        self._thread: threading.Thread | None = None

    def open(self) -> None:
        if self._stream is not None:
            return
        factory = self._factory if self._factory is not None else load_cv2().VideoCapture
        stream = _Stream()
        thread = threading.Thread(
            target=self._run, args=(stream, factory), name="blindspot-camera", daemon=True
        )
        thread.start()
        with stream.changed:
            stream.changed.wait_for(lambda: stream.opened or stream.ended, self._open_timeout_s)
            if not stream.opened or stream.ended:
                stream.stop.set()
                why = stream.problem or f"no answer within {self._open_timeout_s} s"
                raise CameraError(f"camera {self._index} could not be opened: {why}")
        self._stream, self._thread = stream, thread

    def close(self) -> None:
        """Stop reading. If the driver hangs, its thread is left to end by itself."""
        stream, thread = self._stream, self._thread
        self._stream = self._thread = None
        if stream is not None and thread is not None:
            stream.stop.set()
            thread.join(self._read_timeout_s)

    def read(self) -> np.ndarray | None:
        stream = self._stream
        if stream is None:
            self.problem = "the camera is not open"
            return None
        with stream.changed:
            wanted = stream.count + self._skip + 1
            stream.changed.wait_for(
                lambda: stream.count >= wanted or stream.ended, self._read_timeout_s
            )
            if stream.count < wanted:
                self.problem = stream.problem or f"no new frame within {self._read_timeout_s} s"
                return None
            image = stream.image
        shape = getattr(image, "shape", ())
        if tuple(shape[:2]) != (self.lens.height, self.lens.width):
            self.problem = f"the frame has shape {shape}, which does not fit the lens data"
            return None
        self.problem = ""
        return image

    def _run(self, stream: _Stream, factory: Callable[[int], Any]) -> None:
        capture = None
        try:
            capture = factory(self._index)
            if not capture.isOpened():
                stream.problem = "it did not open"
                return
            cv2 = load_cv2()
            for name, value in (
                (cv2.CAP_PROP_FRAME_WIDTH, self.lens.width),
                (cv2.CAP_PROP_FRAME_HEIGHT, self.lens.height),
                (cv2.CAP_PROP_BUFFERSIZE, 1),
                (cv2.CAP_PROP_AUTOFOCUS, 0),
            ):
                capture.set(name, value)  # a camera may ignore any of these
            with stream.changed:
                stream.opened = True
                stream.changed.notify_all()
            while not stream.stop.is_set():
                done, image = capture.read()
                if not done or image is None:
                    stream.problem = "the camera gives no frames"
                    stream.stop.wait(0.01)  # do not spin on a camera that is gone
                    continue
                with stream.changed:
                    stream.problem = ""
                    stream.count += 1
                    stream.image = image
                    stream.changed.notify_all()
        except Exception as exc:
            stream.problem = f"{type(exc).__name__}: {exc}"
        finally:
            if capture is not None:
                try:
                    capture.release()
                except Exception:
                    pass  # nothing more can be done with it
            with stream.changed:
                stream.ended = True
                stream.changed.notify_all()
