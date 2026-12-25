"""Where the tool is, worked out from one camera image and nothing else.

`MarkerTracker` gets the image, the lens data and the marker layout. It never sees the
simulated truth or the position the robot claims, and nothing here imports the
simulator or a driver. A measurement that is not possible is None with a reason, never
0.0 and never the last value.

Units and frames
- Positions are in mm in the arm base frame: z up, x forwards from the arm, y to its left.
- Image points are in pixels, (0, 0) is the centre of the top-left pixel (as in OpenCV).
  Marker corners are kept in undistorted pixels: where they would be without lens distortion.
- The camera frame is OpenCV's: x right, y down, z out of the lens.
- All markers lie flat and face up. Seen from above with x up the page, each reads upright.

Corners come from the marker's sides, not from OpenCV's `cornerSubPix`, which places the
corners of a blurred marker too far inside and so makes it look further away than it is.
Each side is where the brightness is halfway between the dark border and the light margin.
Blur does not move that point on a straight side.

Needs OpenCV (extra `witness`), but only once a `MarkerTracker` is made.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import ModuleType
from typing import Any

import numpy as np

Point = tuple[float, float, float]

CAMERA_BUMPED = "camera bumped"
REFERENCE_MOVED = "reference marker moved"


def load_cv2() -> ModuleType:
    """OpenCV, or an error that says how to get it."""
    try:
        import cv2
    except ImportError as exc:
        raise ImportError('the camera witness needs OpenCV: pip install -e ".[witness]"') from exc
    return cv2


@dataclass(frozen=True)
class Lens:
    """Image size and lens data, as a camera calibration gives them.

    UNVERIFIED[C1]: these numbers for a real camera. It must be calibrated, at the
    resolution, zoom and focus it is used with. `distortion` is in OpenCV's order.
    UNVERIFIED[C11]: that a real camera's grey values are near enough to proportional to
    the light. If not, the halfway point lies off the side and markers look too big or small.
    """

    width: int
    height: int
    fx: float
    fy: float
    cx: float
    cy: float
    distortion: tuple[float, ...] = ()

    def __post_init__(self) -> None:
        values = (self.fx, self.fy, self.cx, self.cy, *self.distortion)
        if not all(math.isfinite(value) for value in values) or min(self.fx, self.fy) <= 0:
            raise ValueError("lens data must be finite, with focal lengths above 0")
        if self.width < 1 or self.height < 1:
            raise ValueError("the image size must be at least 1x1")

    @property
    def matrix(self) -> np.ndarray:
        return np.array([[self.fx, 0, self.cx], [0, self.fy, self.cy], [0, 0, 1.0]])


@dataclass(frozen=True)
class MarkerLayout:
    """Which markers there are and where. `reference_mm` holds marker centres.

    UNVERIFIED[C2]: the reference positions must be measured on the real table in the
    arm base frame, and the printed sizes with a ruler. An error here shifts every
    measurement.
    UNVERIFIED[C3]: `tool_offset_mm`, from the tool tip to the centre of the tool marker.
    It is taken as constant in the base frame, so the tool must keep its orientation and
    the marker must be flat. The PiPER driver holds the orientation during a move.
    """

    reference_mm: Mapping[int, Point]
    reference_size_mm: float
    tool_id: int
    tool_size_mm: float
    tool_offset_mm: Point
    dictionary: str = "DICT_4X4_50"

    def __post_init__(self) -> None:
        if len(self.reference_mm) < 4:
            raise ValueError("at least 4 reference markers are needed")
        if self.tool_id in self.reference_mm:
            raise ValueError("the tool marker needs an id of its own")
        if not (self.reference_size_mm > 0 and self.tool_size_mm > 0):
            raise ValueError("marker sizes must be above 0")


def marker_corners_mm(centre: Sequence[float], size: float) -> np.ndarray:
    """Corners of a flat marker in the base frame, in the order OpenCV reports them.

    The top of the marker points along +x and its right side along -y.
    """
    half = size / 2
    offsets = [(half, half, 0), (half, -half, 0), (-half, -half, 0), (-half, half, 0)]
    return np.asarray(centre, dtype=float) + np.array(offsets, dtype=float)


# The set-up used in simulation. Chosen before any accuracy was measured; the reasons are
# in DECISIONS.md, "Layer 7".
SIM_LENS = Lens(width=1920, height=1080, fx=1900.0, fy=1900.0, cx=959.5, cy=539.5)
SIM_LAYOUT = MarkerLayout(
    reference_mm={
        0: (570.0, 400.0, 0.0),
        1: (570.0, -400.0, 0.0),
        2: (130.0, -400.0, 0.0),
        3: (130.0, 400.0, 0.0),
    },
    reference_size_mm=60.0,
    tool_id=10,
    tool_size_mm=60.0,
    tool_offset_mm=(60.0, 0.0, 40.0),
)


@dataclass(frozen=True)
class Measurement:
    """What one image showed. `position_mm` is the tool tip, or None with a reason."""

    position_mm: Point | None
    reason: str = ""
    bump: str | None = None  # CAMERA_BUMPED, REFERENCE_MOVED, or None
    references_seen: int = 0


class BaselineError(ValueError):
    """The images cannot serve as the camera's baseline."""


# How a side of a marker is found. None of these was fitted to a measured accuracy.
_ALONG = np.linspace(0.1, 0.9, 48)  # places along the side; the corners are left out
_REACH = 0.7  # how far to look to each side of it, in cells: border and margin are 1 cell wide
_STEP_PX = 0.25  # distance between the samples across the side
_PASSES = 2  # the second one starts from the corners the first one found


class MarkerTracker:
    """Measures the tool from images, and notices when the camera or a marker moved.

    No position is given before `set_baseline`, nor after a bump until the next one.
    Not thread-safe: `WitnessCheck` takes care of that.
    """

    BUMP_LIMIT_PX = 1.0  # mean shift of a marker's four corners
    MIN_REFERENCES = 3
    FIT_LIMIT_PX = 1.0  # RMS distance between seen corners and the fitted pose
    MIN_CONTRAST = 20.0  # grey levels between border and margin; sensor noise is a few
    MIN_EDGE_SHARE = 0.75  # of the places along a side, how many must show one clear edge
    EDGE_SCATTER_PX = 0.25  # RMS distance of those edge points from a straight line

    def __init__(self, lens: Lens, layout: MarkerLayout) -> None:
        self._cv2 = cv2 = load_cv2()
        self.lens = lens
        self.layout = layout
        dictionary = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, layout.dictionary))
        # Only finds and reads the markers, to about a pixel. `_edge_corners` does the rest.
        self._detector = cv2.aruco.ArucoDetector(dictionary, cv2.aruco.DetectorParameters())
        self._cells = dictionary.markerSize + 2  # with the black border
        self._distortion = np.array(lens.distortion, dtype=float) if lens.distortion else None
        self._baseline: dict[int, np.ndarray] | None = None
        self._bump: str | None = None
        self._last_image: bytes | None = None  # hash of the last image

    @property
    def bump(self) -> str | None:
        """What moved since the baseline. Stays until the next baseline."""
        return self._bump

    @property
    def has_baseline(self) -> bool:
        return self._baseline is not None

    # -- the camera's baseline --------------------------------------------------------

    def set_baseline(self, images: Sequence[Any]) -> None:
        """Take these images as "the camera and the reference markers are in place".

        All reference markers must be in every image, at rest, and where the layout says: a
        displaced one would shift every reading.
        Raises `BaselineError` otherwise, and then keeps the old baseline and bump flag.
        """
        if not images:
            raise BaselineError("no image was given")
        seen: list[dict[int, np.ndarray]] = []
        last = self._last_image
        for image in images:
            grey, problem = self._grey(image)
            if grey is None:
                raise BaselineError(problem)
            digest = _digest(grey)
            if digest == last:
                raise BaselineError("two images are identical: the camera feed is frozen")
            last = digest
            corners, _, unclear = self._detect(grey)
            if blurred := sorted(unclear & set(self.layout.reference_mm)):
                raise BaselineError(f"the sides of reference markers {blurred} are not clear")
            missing = sorted(set(self.layout.reference_mm) - set(corners))
            if missing:
                raise BaselineError(f"reference markers {missing} were not seen")
            seen.append({i: corners[i] for i in self.layout.reference_mm})
        baseline = {i: np.mean([s[i] for s in seen], axis=0) for i in self.layout.reference_mm}
        for corners in seen:
            if self._moved(corners, baseline):
                raise BaselineError("the camera or a marker moved between the images")
        _, problem = self._camera_pose(baseline)
        problem = problem or self._out_of_place(baseline)
        if problem:
            raise BaselineError(problem)
        self._baseline = baseline
        self._bump = None
        self._last_image = last

    # -- one measurement ----------------------------------------------------------------

    def measure(self, image: Any) -> Measurement:
        """The tool tip in one image. `image` is None if the camera gave no frame."""
        grey, problem = self._grey(image)
        if grey is None:
            return Measurement(None, problem, self._bump)
        digest = _digest(grey)
        frozen = digest == self._last_image
        self._last_image = digest
        if frozen:
            reason = "the frame is identical to the last one: the camera feed is frozen"
            return Measurement(None, reason, self._bump)

        corners, repeated, unclear = self._detect(grey)
        references = {i: c for i, c in corners.items() if i in self.layout.reference_mm}
        count = len(references)

        def no(reason: str) -> Measurement:
            return Measurement(None, reason, self._bump, count)

        if self._baseline is None:
            return no("the camera has no baseline yet")
        if self._bump is None and (moved := self._moved(references, self._baseline)):
            self._bump = CAMERA_BUMPED if len(moved) == count else REFERENCE_MOVED
        if self._bump is not None:
            return no(f"{self._bump}: the operator must set a new camera baseline")
        if count < self.MIN_REFERENCES:
            return no(
                f"only {count} of {len(self.layout.reference_mm)} reference markers seen clearly: "
                "they are covered, or the camera points elsewhere"
            )
        if self.layout.tool_id in repeated:
            return no("more than one tool marker seen")
        if self.layout.tool_id in unclear:
            return no("the sides of the tool marker are not clear: partly covered or blurred")
        if self.layout.tool_id not in corners:
            return no("the tool marker was not seen")
        pose, problem = self._camera_pose(references)
        if pose is None:
            return no(problem)
        position, problem = self._tool_position(corners[self.layout.tool_id], pose)
        if position is None:
            return no(problem)
        return Measurement(position, "", None, count)

    # -- steps --------------------------------------------------------------------------

    def _grey(self, image: Any) -> tuple[np.ndarray | None, str]:
        if image is None:
            return None, "the camera gave no frame"
        size = (self.lens.height, self.lens.width)
        if (
            not isinstance(image, np.ndarray)
            or image.dtype != np.uint8
            or image.shape not in (size, (*size, 3))
        ):
            return None, f"the frame is not an 8-bit image of {size[1]}x{size[0]} pixels"
        if image.ndim == 3:
            return self._cv2.cvtColor(image, self._cv2.COLOR_BGR2GRAY), ""
        return image, ""

    def _detect(self, grey: np.ndarray) -> tuple[dict[int, np.ndarray], set[int], set[int]]:
        """Corners by marker id, ids seen more than once, and ids with unclear sides.

        The last two are left out of the first.
        """
        found, ids, _ = self._detector.detectMarkers(grey)
        seen = [int(i) for i in ids.ravel()] if ids is not None else []
        repeated = {i for i in seen if seen.count(i) > 1}  # which one is real?
        ours = {*self.layout.reference_mm, self.layout.tool_id} - repeated
        corners: dict[int, np.ndarray] = {}
        unclear: set[int] = set()
        for points, marker_id in zip(found, seen, strict=True):
            if marker_id not in ours:
                continue
            exact = self._edge_corners(grey, points.reshape(4, 2).astype(float))
            if exact is None:
                unclear.add(marker_id)
            else:
                corners[marker_id] = exact
        return corners, repeated, unclear

    def _edge_corners(self, grey: np.ndarray, rough: np.ndarray) -> np.ndarray | None:
        """Corners in undistorted pixels from lines along the four sides, or None.

        The samples are laid out in undistorted pixels, where the sides are straight, and
        read from the image where the lens puts them.
        """
        start = corners = self._undistorted(rough)
        with np.errstate(divide="ignore", invalid="ignore"):
            for _ in range(_PASSES):
                lines = self._side_lines(grey, corners)
                if lines is None:
                    return None
                # Corner i is where the side before it meets the side after it.
                points, directions = lines
                corners = np.empty((4, 2))
                for i in range(4):
                    (px, py), (dx, dy) = points[i - 1], directions[i - 1]
                    (qx, qy), (ex, ey) = points[i], directions[i]
                    t = ((qx - px) * ey - (qy - py) * ex) / (dx * ey - dy * ex)
                    corners[i] = px + t * dx, py + t * dy
        cell = np.linalg.norm(start - np.roll(start, -1, axis=0), axis=1).min() / self._cells
        # The detector is right to a pixel or two. Further off, other edges were found.
        if not np.linalg.norm(corners - start, axis=1).max() <= cell / 2:
            return None
        return corners

    def _side_lines(
        self, grey: np.ndarray, corners: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray] | None:
        """A point and a direction for each side, or None if one of them is not clear."""
        sides = np.roll(corners, -1, axis=0) - corners
        lengths = np.linalg.norm(sides, axis=1)
        if not np.isfinite(corners).all() or lengths.min() < self._cells:
            return None  # less than a pixel per cell
        along = sides / lengths[:, None]
        outward = np.stack([along[:, 1], -along[:, 0]], axis=1)
        middles = corners + sides / 2 - corners.mean(axis=0)
        outward *= np.where((outward * middles).sum(axis=1) < 0, -1.0, 1.0)[:, None]

        reach = _REACH * lengths / self._cells
        n = 2 * math.ceil(reach.max() / _STEP_PX) + 1
        across = np.linspace(-1, 1, n) * reach[:, None]  # (side, sample), from dark to light
        base = corners[:, None] + sides[:, None] * _ALONG[None, :, None]
        grid = base[:, :, None] + across[:, None, :, None] * outward[:, None, None]
        maps = self._distorted(grid.reshape(-1, 2)).reshape(-1, n, 2).astype(np.float32)
        values = self._cv2.remap(
            grey, maps, None, self._cv2.INTER_LINEAR, borderMode=self._cv2.BORDER_CONSTANT
        )
        values = values.reshape(4, len(_ALONG), n).astype(float)

        ends = max(2, n // 5)
        dark, light = values[..., :ends].mean(axis=2), values[..., -ends:].mean(axis=2)
        above = values >= ((dark + light) / 2)[..., None]
        steps = above[..., 1:] != above[..., :-1]
        # One change only, from dark to light. More means that something else is there.
        clear = (light - dark >= self.MIN_CONTRAST) & (steps.sum(axis=2) == 1)

        points, directions = np.empty((4, 2)), np.empty((4, 2))
        for i in range(4):
            rows = np.flatnonzero(clear[i])
            if len(rows) < self.MIN_EDGE_SHARE * len(_ALONG):
                return None
            at = steps[i, rows].argmax(axis=1)
            low, high = values[i, rows, at], values[i, rows, at + 1]
            half = (dark[i, rows] + light[i, rows]) / 2
            offset = across[i, at] + (half - low) / (high - low) * (across[i, 1] - across[i, 0])
            edge = base[i, rows] + offset[:, None] * outward[i]
            points[i] = edge.mean(axis=0)
            _, spread, axes = np.linalg.svd(edge - points[i], full_matrices=False)
            directions[i] = axes[0]
            if not spread[1] / math.sqrt(len(rows)) <= self.EDGE_SCATTER_PX:
                return None
        return points, directions

    def _undistorted(self, pixels: np.ndarray) -> np.ndarray:
        if self._distortion is None:
            return pixels
        k = self.lens.matrix
        ideal = self._cv2.undistortPoints(pixels[:, None], k, self._distortion, P=k)
        return ideal.reshape(-1, 2)

    def _distorted(self, pixels: np.ndarray) -> np.ndarray:
        """Where the lens puts points given in undistorted pixels."""
        if self._distortion is None:
            return pixels
        lens = self.lens
        x, y = (pixels[:, 0] - lens.cx) / lens.fx, (pixels[:, 1] - lens.cy) / lens.fy
        rays = np.stack([x, y, np.ones(len(x))], axis=1)
        zero = np.zeros(3)
        return self._cv2.projectPoints(rays, zero, zero, lens.matrix, self._distortion)[0][:, 0]

    def _moved(
        self, corners: Mapping[int, np.ndarray], baseline: Mapping[int, np.ndarray]
    ) -> list[int]:
        """Reference markers whose corners shifted by more than the limit on average."""
        return [
            i
            for i, points in corners.items()
            if not np.linalg.norm(points - baseline[i], axis=1).mean() <= self.BUMP_LIMIT_PX
        ]

    def _out_of_place(self, references: Mapping[int, np.ndarray]) -> str:
        """Whether a reference marker is not where the layout and the other ones say.

        The limit is that of a bump. All markers fitted together would hide most of a shift.
        """
        cv2, layout = self._cv2, self.layout
        worst = 0.0
        for i, seen in references.items():
            pose, problem = self._camera_pose({j: c for j, c in references.items() if j != i})
            if pose is None:
                return problem
            world = marker_corners_mm(layout.reference_mm[i], layout.reference_size_mm)
            rvec = cv2.Rodrigues(pose[0])[0]
            expected, _ = cv2.projectPoints(world, rvec, pose[1], self.lens.matrix, None)
            shift = float(np.linalg.norm(expected[:, 0] - seen, axis=1).mean())
            if not shift <= self.BUMP_LIMIT_PX:
                worst = max(worst, shift) if math.isfinite(shift) else math.inf
        if not worst:
            return ""
        # Not which one: a displaced marker also spoils the prediction for the others.
        return (
            "the reference markers do not fit the layout: put them back or measure them again "
            f"(off by up to {worst:.2f} px)"
        )

    def _camera_pose(
        self, references: Mapping[int, np.ndarray]
    ) -> tuple[tuple[np.ndarray, np.ndarray] | None, str]:
        """Rotation and translation from the base frame to the camera frame."""
        cv2, layout = self._cv2, self.layout
        world = np.concatenate(
            [
                marker_corners_mm(layout.reference_mm[i], layout.reference_size_mm)
                for i in references
            ]
        )
        pixels = np.concatenate(list(references.values()))
        done, rvec, tvec = cv2.solvePnP(
            world, pixels, self.lens.matrix, None, flags=cv2.SOLVEPNP_ITERATIVE
        )
        if not done:
            return None, "the camera pose could not be worked out"
        if problem := self._misfit(world, pixels, rvec, tvec):
            return None, f"the reference markers do not fit the layout ({problem})"
        return (cv2.Rodrigues(rvec)[0], tvec.reshape(3)), ""

    def _tool_position(
        self, pixels: np.ndarray, pose: tuple[np.ndarray, np.ndarray]
    ) -> tuple[Point | None, str]:
        cv2 = self._cv2
        half = self.layout.tool_size_mm / 2
        # The marker's own frame, in the order SOLVEPNP_IPPE_SQUARE asks for.
        square = np.array(
            [(-half, half, 0), (half, half, 0), (half, -half, 0), (-half, -half, 0)], dtype=float
        )
        lens = (self.lens.matrix, None)  # the corners are in undistorted pixels
        done, rvec, tvec = cv2.solvePnP(square, pixels, *lens, flags=cv2.SOLVEPNP_IPPE_SQUARE)
        if not done:
            return None, "the pose of the tool marker could not be worked out"
        rvec, tvec = cv2.solvePnPRefineLM(square, pixels, *lens, rvec, tvec)
        if problem := self._misfit(square, pixels, rvec, tvec):
            return None, f"the tool marker is not a flat square of the right shape ({problem})"
        rotation, translation = pose
        centre = rotation.T @ (tvec.reshape(3) - translation)
        tip = centre - np.asarray(self.layout.tool_offset_mm, dtype=float)
        if not np.isfinite(tip).all():
            return None, "the measured position is not finite"
        return (float(tip[0]), float(tip[1]), float(tip[2])), ""

    def _misfit(
        self, points: np.ndarray, pixels: np.ndarray, rvec: np.ndarray, tvec: np.ndarray
    ) -> str:
        projected, _ = self._cv2.projectPoints(points, rvec, tvec, self.lens.matrix, None)
        square_distances = ((projected.reshape(-1, 2) - pixels) ** 2).sum(axis=1)
        rms = float(np.sqrt(square_distances.mean()))
        return "" if rms <= self.FIT_LIMIT_PX else f"off by {rms:.2f} px"


def _digest(grey: np.ndarray) -> bytes:
    return hashlib.blake2b(np.ascontiguousarray(grey), digest_size=16).digest()
