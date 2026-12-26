"""Renderer, marker measurement and the real-camera class (with a fake capture)."""

import ast
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from blindspot.core.config import Config  # noqa: E402
from blindspot.witness import markers  # noqa: E402
from blindspot.witness.camera import (  # noqa: E402
    CameraError,
    CameraPose,
    OpenCvCamera,
    SimCamera,
)
from blindspot.witness.markers import (  # noqa: E402
    CAMERA_BUMPED,
    REFERENCE_MOVED,
    SIM_LAYOUT,
    SIM_LENS,
    BaselineError,
    Lens,
    MarkerTracker,
    marker_corners_mm,
)

SPOT = (300.0, 20.0, 60.0)


def setup(position=SPOT, seed=1, **kwargs):
    place = {"at": position}
    camera = SimCamera(lambda: place["at"], rng=Config(seed).rng, **kwargs)
    tracker = MarkerTracker(SIM_LENS, SIM_LAYOUT)
    tracker.set_baseline([camera.read() for _ in range(3)])
    return camera, tracker, place


# -- renderer, without the detector --------------------------------------------------------


def test_projection_by_hand():
    pose = CameraPose.looking_down((350.0, 0.0, 1200.0))
    # Straight below: the image centre. 100 mm further forward (+x) is up in the image,
    # 100 mm to the left (+y) is left. 1900 * 100 / 1200 = 158.33 px on the table,
    # 1900 * 100 / 900 = 211.11 px at 300 mm height.
    points = np.array([(350, 0, 0), (450, 0, 0), (350, 100, 0), (450, 0, 300)], dtype=float)
    expected = [
        (959.5, 539.5),
        (959.5, 539.5 - 158.3333),
        (959.5 - 158.3333, 539.5),
        (959.5, 539.5 - 211.1111),
    ]
    assert pose.project(points, SIM_LENS) == pytest.approx(np.array(expected), abs=1e-3)


@pytest.mark.parametrize("height", [20.0, 300.0])
def test_drawn_edges_are_where_the_projection_says(height):
    """Edge positions from grey values alone, to a small part of a pixel."""
    camera = SimCamera(
        lambda: (290.0, 0.0, height),
        rng=Config(1).rng,
        blur_px=0,
        noise_levels=0,
        pose=CameraPose.looking_down((350.0, 0.0, 1200.0)),
    )
    image = camera.render()
    scale = 1900 / (1200 - height - 40)  # px per mm at the marker, 40 mm above the tip
    row = round(539.5 - 25 * scale)  # 25 mm forward: in the black border
    cells = image[row, round(959.5 - 36 * scale) : round(959.5 + 36 * scale)]
    black = ((215 - cells) / 175).clip(0, 1)
    assert black.sum() == pytest.approx(60 * scale, abs=0.2)
    centre = (black * np.arange(len(black))).sum() / black.sum() + round(959.5 - 36 * scale)
    assert centre == pytest.approx(959.5, abs=0.1)


# -- measurement -----------------------------------------------------------------------------


def test_positions_are_recovered():
    camera, tracker, place = setup()
    rng = Config(3).rng
    for _ in range(15):
        true = tuple(float(rng.uniform(*r)) for r in ((150, 450), (-200, 200), (20, 300)))
        place["at"] = true
        seen = tracker.measure(camera.read())
        assert seen.position_mm is not None, seen.reason
        # The stated error. The evaluation script judges it on 500 positions.
        error = np.subtract(seen.position_mm, true)
        assert np.linalg.norm(error[:2]) < 0.5 and np.linalg.norm(error) < 2.0


def corner_errors(tracker, camera, image, position, ids=(0, 10)):
    """Found minus projected corners, in pixels."""
    corners, _, unclear = tracker._detect(image)
    assert not unclear
    centres = {**SIM_LAYOUT.reference_mm, 10: np.add(position, SIM_LAYOUT.tool_offset_mm)}
    return np.array(
        [
            corners[i] - camera.pose.project(marker_corners_mm(centres[i], 60.0), SIM_LENS)
            for i in ids
        ]
    )


# With hardly any blur an edge along the pixel rows shows only as steps, so a little is lost.
@pytest.mark.parametrize(("blur", "limit"), [(0.0, 0.2), (0.4, 0.2), (0.8, 0.1), (1.6, 0.1)])
def test_corners_do_not_depend_on_blur(blur, limit):
    # OpenCV's cornerSubPix is off by 0.1 to 0.4 px here, always inwards.
    camera, tracker, _ = setup(blur_px=blur)
    errors = np.mean(
        [corner_errors(tracker, camera, camera.read(), SPOT) for _ in range(4)], axis=0
    )
    assert np.abs(errors).max() < limit
    assert np.abs(errors.mean(axis=1)).max() < limit / 3  # nor is the whole marker shifted


def through_lens(image, lens):
    """The picture that a lens with distortion makes of a scene drawn without."""
    v, u = np.mgrid[0 : lens.height, 0 : lens.width].astype(np.float32)
    pixels = np.stack([u.ravel(), v.ravel()], axis=1)[:, None]
    # More iterations than the default, which is off by up to 0.1 px near the edge.
    exact = (cv2.TERM_CRITERIA_COUNT, 40, 0)
    ideal = cv2.undistortPoints(
        pixels, lens.matrix, np.array(lens.distortion), None, None, lens.matrix, exact
    )
    u, v = ideal.reshape(lens.height, lens.width, 2).transpose(2, 0, 1).astype(np.float32)
    return cv2.remap(image, u, v, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def test_lens_distortion_is_taken_out():
    lens = replace(SIM_LENS, distortion=(-0.25, 0.08, 0.001, -0.001))
    camera, _, place = setup()
    tracker = MarkerTracker(lens, SIM_LAYOUT)
    straight = camera.pose.project(marker_corners_mm(SIM_LAYOUT.reference_mm[0], 60.0), SIM_LENS)
    assert np.linalg.norm(tracker._distorted(straight) - straight, axis=1).min() > 8  # not a trifle
    tracker.set_baseline([through_lens(camera.read(), lens) for _ in range(2)])
    for position in (SPOT, (160.0, -190.0, 250.0), (440.0, 190.0, 30.0)):
        place["at"] = position
        seen = tracker.measure(through_lens(camera.read(), lens))
        assert seen.position_mm is not None, seen.reason
        error = np.subtract(seen.position_mm, position)
        assert np.linalg.norm(error[:2]) < 0.5 and np.linalg.norm(error) < 2.0


def tool_side(camera, position):
    """Middle of one side of the tool marker and half its length, in pixels."""
    centre = np.add(position, SIM_LAYOUT.tool_offset_mm)
    corners = camera.pose.project(marker_corners_mm(centre, 60.0), SIM_LENS)
    middle = (corners[0] + corners[1]) / 2
    return round(middle[0]), round(middle[1]), round(np.linalg.norm(corners[1] - corners[0]) / 2)


def test_a_partly_covered_marker_gives_no_measurement():
    camera, tracker, _ = setup()
    u, v, half = tool_side(camera, SPOT)
    image = camera.read()
    # A finger over the light margin and a little of the black border: still readable.
    image[v - 20 : v + 5, u - half // 2 : u + half // 4] = 120
    found, _, unclear = tracker._detect(image)
    assert unclear == {SIM_LAYOUT.tool_id} and 0 in found
    seen = tracker.measure(image)
    assert seen.position_mm is None and "not clear" in seen.reason


def test_a_partly_covered_reference_marker_is_left_out():
    camera, tracker, _ = setup()
    corners = camera.pose.project(marker_corners_mm(SIM_LAYOUT.reference_mm[0], 60.0), SIM_LENS)
    u, v = (int(x) for x in (corners[0] + corners[1]) / 2)
    image = camera.read()
    image[v - 20 : v + 4, u - 25 : u + 15] = 120
    again = image.copy()
    again[0, 0] += 1  # not the same image
    seen = tracker.measure(image)
    assert seen.position_mm is not None and seen.references_seen == 3 and seen.bump is None
    with pytest.raises(BaselineError, match=r"\[0\] are not clear"):
        tracker.set_baseline([again])


def square(side=90, dark=40, light=215):
    """A black square with a light margin around it, and its corners."""
    image = np.full((SIM_LENS.height, SIM_LENS.width), light, np.uint8)
    image[400 : 400 + side, 500 : 500 + side] = dark
    a, b, c, d = 499.5, 399.5, 499.5 + side, 399.5 + side
    return image, np.array([(a, b), (c, b), (c, d), (a, d)])


def test_a_clean_square_is_found_and_bad_sides_are_refused():
    tracker = MarkerTracker(SIM_LENS, SIM_LAYOUT)
    image, corners = square()
    rough = corners + [(1.0, -0.6), (-0.8, 0.7), (0.5, 1.0), (-1.0, -1.0)]
    assert tracker._edge_corners(image, rough) == pytest.approx(corners, abs=0.02)

    ragged = image.copy()  # teeth 3 px deep, one clean edge in every place
    for u in range(500, 590, 10):
        ragged[400:403, u : u + 5] = 215
    assert tracker._edge_corners(ragged, rough) is None
    covered = image.copy()
    covered[380:420, 510:545] = 40  # no margin left there
    assert tracker._edge_corners(covered, rough) is None
    faint, _ = square(dark=100, light=112)
    assert tracker._edge_corners(faint, rough) is None
    assert tracker._edge_corners(image, corners + 12.0) is None  # that is not this square
    larger = corners + 9.0 * np.array([(-1, -1), (1, -1), (1, 1), (-1, 1)])
    assert tracker._edge_corners(image, larger) is None  # sides found, but too far away
    scratched = image.copy()  # a straight light line in the black border
    scratched[404:406, 506:584] = 215
    assert tracker._edge_corners(scratched, rough) is None
    # A marker half out of the picture.
    assert tracker._edge_corners(image[:, 540:], corners - (540, 0)) is None


def test_measuring_code_cannot_reach_the_truth():
    tree = ast.parse(Path(markers.__file__).read_text(encoding="utf-8"))
    names = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    names |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert not any("blindspot" in (name or "") for name in names)


def test_missing_things_give_none_with_a_reason():
    camera, tracker, _ = setup()
    camera.hidden = {SIM_LAYOUT.tool_id}
    assert "tool marker" in tracker.measure(camera.read()).reason
    camera.hidden = {0}
    assert tracker.measure(camera.read()).position_mm is not None
    camera.hidden = {0, 1}
    seen = tracker.measure(camera.read())
    assert seen.position_mm is None and "only 2 of 4" in seen.reason
    assert "camera points elsewhere" in seen.reason
    assert tracker.measure(None).position_mm is None
    assert tracker.measure(np.zeros((10, 10), np.uint8)).position_mm is None


def test_frozen_feed():
    camera, tracker, _ = setup()
    assert tracker.measure(camera.read()).position_mm is not None
    camera.frozen = True
    seen = tracker.measure(camera.read())
    assert seen.position_mm is None and "frozen" in seen.reason


def test_two_tool_markers_are_refused():
    camera, tracker, _ = setup()
    image = camera.read()
    image[400:600, 500:700] = 215
    dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    marker = cv2.aruco.generateImageMarker(dictionary, SIM_LAYOUT.tool_id, 120)
    image[440:560, 540:660] = marker
    assert "more than one" in tracker.measure(image).reason


@pytest.mark.parametrize("push", [{"shift_mm": (10, 0, 0)}, {"turn_deg": (0, 1, 0)}])
def test_camera_bump_is_flagged_until_a_new_baseline(push):
    camera, tracker, _ = setup()
    camera.push(**push)
    seen = tracker.measure(camera.read())
    assert seen.bump == CAMERA_BUMPED and seen.position_mm is None
    assert tracker.measure(camera.read()).position_mm is None
    tracker.set_baseline([camera.read() for _ in range(3)])
    assert tracker.measure(camera.read()).position_mm is not None


def test_a_small_push_is_enough():
    camera, tracker, _ = setup()
    camera.push(shift_mm=(2, 0, 0))  # about 3 px
    assert tracker.measure(camera.read()).bump == CAMERA_BUMPED


def test_nothing_is_measured_without_a_baseline():
    camera, _, _ = setup()
    seen = MarkerTracker(SIM_LENS, SIM_LAYOUT).measure(camera.read())
    assert seen.position_mm is None and "no baseline" in seen.reason


def test_a_reference_marker_seen_twice_is_not_used():
    camera, tracker, _ = setup()
    image = camera.read()
    corner = camera.pose.project(marker_corners_mm(SIM_LAYOUT.reference_mm[0], 60.0), SIM_LENS)
    u, v = corner.min(axis=0).astype(int) - 20
    copy = image[v : v + 140, u : u + 140].copy()
    image[100:240, 900:1040] = copy
    seen = tracker.measure(image)
    assert seen.references_seen == 3 and seen.bump is None


def test_a_tool_marker_of_the_wrong_shape_is_refused():
    camera, tracker, _ = setup()
    centre = np.add(SPOT, SIM_LAYOUT.tool_offset_mm)
    pixels = camera.pose.project(marker_corners_mm(centre, 60.0), SIM_LENS)
    pose, _ = tracker._camera_pose(tracker._baseline)
    assert tracker._tool_position(pixels, pose)[0] == pytest.approx(SPOT, abs=0.5)
    pixels[1] += (9.0, 0.0)
    position, problem = tracker._tool_position(pixels, pose)
    assert position is None and "flat square" in problem


def test_one_moved_reference_marker():
    camera, tracker, _ = setup()
    camera.reference_mm[2] = (135.0, -400.0, 0.0)
    assert tracker.measure(camera.read()).bump == REFERENCE_MOVED


@pytest.mark.parametrize("shift", [(2.0, 0.0), (0.0, -1.0), (0.8, 0.8)])
def test_a_displaced_table_marker_makes_no_baseline(shift):
    # 2 mm used to pass, and shifted every reading by up to 1.5 mm.
    camera, tracker, _ = setup()
    x, y, z = SIM_LAYOUT.reference_mm[2]
    camera.reference_mm[2] = (x + shift[0], y + shift[1], z)
    with pytest.raises(BaselineError, match="fit the layout"):
        tracker.set_baseline([camera.read() for _ in range(3)])
    camera.reference_mm[2] = (x, y, z)
    tracker.set_baseline([camera.read() for _ in range(3)])


def test_a_camera_moving_during_the_baseline():
    camera, tracker, _ = setup()
    images = [camera.read()]
    camera.push(shift_mm=(4, 0, 0))
    with pytest.raises(BaselineError, match="moved between"):
        tracker.set_baseline([*images, camera.read()])


def test_bad_baselines():
    camera, tracker, _ = setup()
    with pytest.raises(BaselineError):
        tracker.set_baseline([])
    image = camera.read()
    with pytest.raises(BaselineError, match="frozen"):
        tracker.set_baseline([image, image])
    camera.hidden = {3}
    with pytest.raises(BaselineError, match="not seen"):
        tracker.set_baseline([camera.read()])
    assert tracker.has_baseline


# -- real camera class --------------------------------------------------------------------------

SMALL = Lens(8, 6, 10, 10, 4, 3)


class FakeCapture:
    """Frames carry their number. The first ones come at once, like a driver's buffer."""

    def __init__(self, opened=True, shape=(6, 8, 3), limit=10**9):
        self.opened, self.shape, self.limit = opened, shape, limit
        self.count, self.released, self.hang = 0, threading.Event(), threading.Event()

    def isOpened(self):  # noqa: N802
        return self.opened

    def set(self, name, value):
        return False

    def read(self):
        if self.hang.is_set():
            self.released.wait(60)
        time.sleep(0.002)
        if self.count >= self.limit:
            return False, None
        self.count += 1
        return True, np.full(self.shape, self.count % 256, np.uint8)

    def release(self):
        self.released.set()


def make(capture, **kwargs):
    # Long, so that a busy computer does not look like a camera that gives nothing. Tests in
    # which nothing comes set a short one.
    kwargs.setdefault("read_timeout_s", 30.0)
    return OpenCvCamera(0, SMALL, lambda index: capture, open_timeout_s=30.0, **kwargs)


def test_read_skips_buffered_frames():
    capture = FakeCapture()
    with make(capture, skip_frames=3) as camera:
        before = capture.count
        assert int(camera.read()[0, 0, 0]) >= before + 3
    assert capture.released.wait(30)


def test_exactly_the_buffered_frames_are_skipped():
    class Stepped(FakeCapture):
        """Gives a frame only when told to."""

        def __init__(self):
            super().__init__()
            self.go = threading.Semaphore(0)

        def read(self):
            if not self.go.acquire(timeout=60):
                return False, None
            self.count += 1
            return True, np.full(self.shape, self.count, np.uint8)

    def reaches(count):
        with stream.changed:
            return stream.changed.wait_for(lambda: stream.count == count, 30)

    capture = Stepped()
    camera = make(capture, skip_frames=3)
    camera.open()
    stream, got = camera._stream, []
    capture.go.release(2)
    assert reaches(2)
    reader = threading.Thread(target=lambda: got.append(camera.read()))
    begun, real = threading.Event(), stream.changed.wait_for

    def wait_for(*args):
        if threading.current_thread() is reader:
            begun.set()  # it knows which frame it wants, and holds the lock until it waits
        return real(*args)

    stream.changed.wait_for = wait_for
    reader.start()
    assert begun.wait(30)
    # Frame 3 may have been on its way before, and 4 and 5 in a buffer as well.
    for number in (3, 4, 5):
        capture.go.release()
        assert reaches(number)
    reader.join(0.2)
    assert reader.is_alive()
    capture.go.release()
    reader.join(30)
    assert int(got[0][0, 0, 0]) == 6
    capture.go.release()
    camera.close()


def test_no_camera_frames_or_wrong_size():
    with pytest.raises(CameraError):
        make(FakeCapture(opened=False)).open()
    assert make(FakeCapture()).read() is None  # never opened
    with make(FakeCapture(limit=2), read_timeout_s=0.3) as camera:
        assert camera.read() is None and camera.problem
    with make(FakeCapture(shape=(3, 4, 3))) as camera:
        assert camera.read() is None and "shape" in camera.problem


def test_a_hanging_driver_does_not_hang_us():
    capture = FakeCapture()
    camera = make(capture)
    camera.open()
    assert camera.read() is not None
    capture.hang.set()
    camera._read_timeout_s = 0.3
    thread = camera._thread
    assert camera.read() is None
    camera.close()
    assert thread.is_alive()  # neither call waited for the driver, which still hangs
    capture.released.set()


def test_works_without_opencv_until_it_is_needed():
    code = (
        "import sys; sys.modules['cv2'] = None\n"
        "import blindspot.witness, blindspot.firewall, blindspot.agent\n"
        "from blindspot.witness import MarkerTracker, SIM_LENS, SIM_LAYOUT\n"
        "try: MarkerTracker(SIM_LENS, SIM_LAYOUT)\n"
        "except ImportError as e: assert 'witness' in str(e)\n"
        "else: raise SystemExit(1)\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)
