"""The Layer 7 measurements. All of it is simulation.

The rules, seeds, grid and definitions were fixed in PLAN_layer7.md before this was written.
`scripts/evaluate_witness.py` runs it and writes the results.

Two kinds of data
- Gaussian errors, drawn as the Layer 2 `WitnessNoiseInjector` draws them, for everything that
  needs many trials. Three axes, each with the same sigma.
- Errors of the simulated camera on rendered images, for what needs the real measuring chain.

H counting: S = 0 when drift starts, the first trial with drift is trial 1, and in trial n
the arm is n * rho off along one axis. H is the trial of the first alarm.
"""

from __future__ import annotations

import copy
import math
import tempfile
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from blindspot.agent.gateway import Gateway, Source
from blindspot.agent.pipeline import Pipeline
from blindspot.core.config import DEFAULT_SEED, Config
from blindspot.core.contract import TaskContract
from blindspot.core.models import Command
from blindspot.drivers.sim_backend import SimBackend
from blindspot.log import BlackBoxLog
from blindspot.sim.calibration import PowerLawFit, fit_power_law
from blindspot.sim.injectors import DriftInjector
from blindspot.witness.camera import SimCamera
from blindspot.witness.markers import SIM_LAYOUT, SIM_LENS, MarkerTracker, load_cv2
from blindspot.witness.sentinel import (
    TARGET_FALSE_ALARM_RATE,
    Calibration,
    NoiseModel,
    Threshold,
    advance,
    calibrate_by_target,
    calibrate_threshold,
    count_alarms,
)
from blindspot.witness.witness import (
    AT_ONCE,
    BASELINE_IMAGES,
    HOME,
    RealityWitness,
    WitnessCheck,
    open_witnessed_gateway,
)

CALIBRATION_SEED = DEFAULT_SEED
EVALUATION_SEED = 9100  # 9000 gave the first results, see PLAN_layer7.md, amendment 1

SIGMAS_MM = (0.1, 0.3, 0.5, 0.75, 1.0, 2.0)
RHOS_MM = (0.02, 0.05, 0.1, 0.2, 0.238, 0.5, 1.0)
SILENT_SIGMA_MM = 2.0

XY_LIMIT_MM = 0.5
XYZ_LIMIT_MM = 2.0

SHIFTS_MM = (0.5, 1.0, 2.0, 5.0, 10.0, 20.0)
TURNS_DEG = (0.1, 0.2, 0.5, 1.0, 2.0)

END_TO_END_RHOS_MM = (0.05, 0.238)

# Errors of this size that change direction every trial. 0 shows what chance alone gives; the
# others are over the tolerance of 1 mm.
ALTERNATING_MM = (0.0, 1.2, 1.9, 4.0)
ALTERNATING_TRIALS = 200
RENDERED_ALTERNATING_MM = (1.2, 1.9)

ONE_TARGET = ("tray_A1", "tray_A3", "tray_A12")  # each repeated in a session of its own
ONE_TO_THREE = ("tray_A1", "tray_A2", "tray_A3")
RANDOM_ORDER = "random"


@dataclass(frozen=True)
class Sizes:
    """How much data. The defaults are the ones the results are judged on."""

    model_trials: int = 100_000  # for the mean and covariance of one noise level
    threshold_trials: int = 2_000_000  # for h; the plan asks for at least 400,000
    false_alarm_trials: int = 400_000
    run_trials: int = 2_000  # length of one run in the two above, and the cap of the sweep
    sweep_runs: int = 2_000
    positions: int = 500
    pushes: int = 40  # per size
    camera_trials: int = 500  # to calibrate on the camera, and again without drift
    drift_sessions: int = 10  # per drift rate, rendered
    order_trials: int = 240  # without drift, per order of targets, rendered
    alternating_sessions: int = 5  # per size, rendered
    alternating_trials: int = 40  # longest such session
    small_samples: tuple[int, ...] = (100, 500)
    small_repeats: int = 400
    small_runs: int = 25  # runs per repeat


def child_seeds(seed: int, n: int) -> list[int]:
    return [int(v) for v in Config(seed).rng.integers(0, 2**63 - 1, size=n)]


def _rounded(value: float) -> float:
    return round(float(value), 6)


# -- Gaussian errors ---------------------------------------------------------------------------


def gaussian_errors(
    rng: np.random.Generator, sigma_mm: float, shape: tuple[int, ...]
) -> np.ndarray:
    """No-drift witness errors, by the model of `WitnessNoiseInjector`."""
    return rng.normal(0.0, sigma_mm, size=(*shape, 3))


def calibrate_level(sigma_mm: float, seed: int, sizes: Sizes) -> Calibration:
    """Mean and covariance from one set of no-drift errors, h from another."""
    rng = Config(seed).rng
    noise = NoiseModel.estimate(gaussian_errors(rng, sigma_mm, (sizes.model_trials,)))
    runs = max(1, sizes.threshold_trials // sizes.run_trials)
    errors = gaussian_errors(rng, sigma_mm, (sizes.run_trials, runs))
    return Calibration(noise, calibrate_threshold(noise.standardize(errors)))


def false_alarms(
    calibration: Calibration, sigma_mm: float, seed: int, sizes: Sizes, tolerance_mm: float
) -> tuple[int, int]:
    """On fresh errors without drift: alarms of the sentinel, and single large errors."""
    runs = sizes.false_alarm_trials // sizes.run_trials
    errors = gaussian_errors(Config(seed).rng, sigma_mm, (sizes.run_trials, runs))
    threshold = calibration.threshold
    z = calibration.noise.standardize(errors)
    distances = np.linalg.norm(errors - np.asarray(calibration.noise.mean), axis=-1)
    large = int((distances > calibration.distance_limit(tolerance_mm)).sum())
    return int(count_alarms(z, threshold.k, threshold.h).sum()), large


def alternating(
    calibration: Calibration,
    sigma_mm: float,
    size_mm: float,
    tolerance_mm: float,
    runs: int,
    seed: int,
) -> dict[str, Any]:
    """Errors of +size and -size along x in turn: which of the two alarms sees them?"""
    rng = Config(seed).rng
    noise, threshold = calibration.noise, calibration.threshold
    limit = calibration.distance_limit(tolerance_mm)
    state = np.zeros((runs, 3))
    first = {name: np.zeros(runs, dtype=int) for name in ("sentinel", "large")}  # 0: none
    for trial in range(1, ALTERNATING_TRIALS + 1):
        errors = gaussian_errors(rng, sigma_mm, (runs,))
        errors[:, 0] += size_mm if trial % 2 else -size_mm
        state, statistic = advance(state, noise.standardize(errors), threshold.k)
        distances = np.linalg.norm(errors - np.asarray(noise.mean), axis=1)
        for name, alarm in (("sentinel", statistic > threshold.h), ("large", distances > limit)):
            first[name][alarm & (first[name] == 0)] = trial
    seen = first["large"][first["large"] > 0]
    return {
        "sigma_mm": sigma_mm,
        "size_mm": size_mm,
        "runs": runs,
        "trials": ALTERNATING_TRIALS,
        "limit_mm": _rounded(limit),
        "share_seen_by_sentinel": _rounded((first["sentinel"] > 0).mean()),
        "share_seen_as_large_error": _rounded((first["large"] > 0).mean()),
        "mean_trial_of_large_error": _rounded(seen.mean()) if len(seen) else None,
    }


@dataclass(frozen=True)
class Detection:
    """First alarms of many runs with drift."""

    trials: np.ndarray  # trial of the alarm, or the cap if there was none
    capped: np.ndarray  # no alarm within the cap
    also_without_drift: np.ndarray  # same noise, no drift, alarm by the same trial


def detect(
    calibration: Calibration,
    sigma_mm: float,
    rho_mm: float,
    runs: int,
    cap: int,
    seed: int,
    axis: int = 0,
    offset_mm: Callable[[int], float] | None = None,
) -> Detection:
    """Run a drift until each run alarms or reaches `cap` trials.

    It goes along `axis`, x by default. `offset_mm` gives how far the arm is off in trial n, for a
    drift that is not steady. Without it that is n * rho.
    """
    rng = Config(seed).rng
    noise, threshold = calibration.noise, calibration.threshold
    state = np.zeros((runs, 3))
    twin_state = np.zeros((runs, 3))
    trials = np.full(runs, cap)
    done = np.zeros(runs, dtype=bool)
    twin_alarmed = np.zeros(runs, dtype=bool)
    coincident = np.zeros(runs, dtype=bool)
    for trial in range(1, cap + 1):
        errors = gaussian_errors(rng, sigma_mm, (runs,))
        twin_state, twin = advance(twin_state, noise.standardize(errors), threshold.k)
        twin_alarmed |= twin > threshold.h
        off = trial * rho_mm if offset_mm is None else offset_mm(trial)
        errors[:, axis] -= off  # claimed minus observed: the arm is ahead of the claim
        state, statistic = advance(state, noise.standardize(errors), threshold.k)
        new = (statistic > threshold.h) & ~done
        trials[new] = trial
        coincident[new] = twin_alarmed[new]
        done |= new
        if done.all():
            break
    return Detection(trials, ~done, coincident)


def silent_failures(trials: np.ndarray, rho_mm: float, tolerance_mm: float) -> np.ndarray:
    """Per run: trials before the alarm in which the true error was over the tolerance."""
    within = np.arange(1, int(trials.max()) + 1) * rho_mm <= tolerance_mm + 1e-9
    return np.maximum(trials - 1 - int(within.sum()), 0)


def summary(values: np.ndarray) -> dict[str, float]:
    return {
        "mean": _rounded(values.mean()),
        "median": _rounded(np.median(values)),
        "p95": _rounded(np.percentile(values, 95)),
    }


def measure_level(
    sigma_mm: float,
    calibration_seed: int,
    evaluation_seed: int,
    tolerance_mm: float,
    sizes: Sizes,
    rhos: Sequence[float] = RHOS_MM,
) -> dict[str, Any]:
    """Calibrate one noise level, then its false alarms and its row of the sweep."""
    calibration = calibrate_level(sigma_mm, calibration_seed, sizes)
    threshold = calibration.threshold
    alarm_seed, alternating_seed, *sweep_seeds = child_seeds(evaluation_seed, 2 + len(rhos))
    alarms, large = false_alarms(calibration, sigma_mm, alarm_seed, sizes, tolerance_mm)
    trials = sizes.false_alarm_trials
    half = 1.96 * math.sqrt(max(alarms, 1)) / trials  # alarms are close to a Poisson count
    rate = alarms / trials
    rows = []
    for rho, seed in zip(rhos, sweep_seeds, strict=True):
        found = detect(calibration, sigma_mm, rho, sizes.sweep_runs, sizes.run_trials, seed)
        times = found.trials
        rows.append(
            {
                "sigma_mm": sigma_mm,
                "rho_mm": rho,
                "sigma_over_rho": _rounded(sigma_mm / rho),
                "runs": len(times),
                "H_mean": _rounded(times.mean()),
                "H_standard_error": _rounded(times.std(ddof=1) / math.sqrt(len(times))),
                "H_median": _rounded(np.median(times)),
                "H_p95": _rounded(np.percentile(times, 95)),
                "runs_without_alarm": int(found.capped.sum()),
                "share_also_without_drift": _rounded(found.also_without_drift.mean()),
                "silent": summary(silent_failures(times, rho, tolerance_mm)),
            }
        )
    return {
        "sigma_mm": sigma_mm,
        "k": threshold.k,
        "h": _rounded(threshold.h),
        "calibration": {
            "trials_for_mean_and_covariance": calibration.noise.n_errors,
            "trials_for_h": threshold.trials,
            "alarms": threshold.alarms,
        },
        "fresh": {
            "trials": trials,
            "alarms": alarms,
            "rate": round(rate, 9),
            "ci95": [round(rate - half, 9), round(rate + half, 9)],
            "of_target": _rounded(rate / TARGET_FALSE_ALARM_RATE),
            "large_errors": large,
            "large_error_rate": round(large / trials, 9),
        },
        "alternating": [
            alternating(calibration, sigma_mm, size, tolerance_mm, sizes.sweep_runs, seed)
            for size, seed in zip(
                ALTERNATING_MM, child_seeds(alternating_seed, len(ALTERNATING_MM)), strict=True
            )
        ],
        "sweep": rows,
    }


def fit_detection_law(rows: Iterable[dict[str, Any]]) -> PowerLawFit:
    """Least squares of log H on log(sigma / rho). Uses every row, whatever its alarms were."""
    return fit_power_law(
        [
            {
                "sigma_mm": row["sigma_mm"],
                "rho_mm": row["rho_mm"],
                "trials_to_detection": row["H_mean"],
                "detected": True,
            }
            for row in rows
        ]
    )


def standard_threshold(seed: int, sizes: Sizes) -> Threshold:
    """h for errors that are exactly standardized, for use with any Gaussian noise."""
    runs = max(1, sizes.threshold_trials // sizes.run_trials)
    return calibrate_threshold(gaussian_errors(Config(seed).rng, 1.0, (sizes.run_trials, runs)))


def small_calibrations(threshold: Threshold, seed: int, sizes: Sizes) -> list[dict[str, Any]]:
    """False alarms if mean and covariance come from few trials, with h left as it is."""
    results = []
    for n, sample_seed in zip(
        sizes.small_samples, child_seeds(seed, len(sizes.small_samples)), strict=True
    ):
        rng = Config(sample_seed).rng
        models = [
            NoiseModel.estimate(gaussian_errors(rng, 1.0, (n,))) for _ in range(sizes.small_repeats)
        ]
        means = np.array([model.mean for model in models])
        scalings = np.array([model.scaling() for model in models])
        shape = (sizes.small_repeats, sizes.small_runs)
        state = np.zeros((shape[0] * shape[1], 3))
        alarms = np.zeros(len(state), dtype=np.int64)
        for _ in range(sizes.run_trials):  # one trial at a time, to keep memory small
            errors = gaussian_errors(rng, 1.0, shape) - means[:, None, :]
            z = np.einsum("rij,rnj->rni", scalings, errors).reshape(-1, 3)
            state, statistic = advance(state, z, threshold.k)
            alarm = statistic > threshold.h
            alarms += alarm
            state[alarm] = 0.0
        rates = alarms.reshape(shape).sum(axis=1) / (sizes.small_runs * sizes.run_trials)
        results.append(
            {
                "calibration_trials": n,
                "repeats": sizes.small_repeats,
                "mean_rate": round(float(rates.mean()), 9),
                "p5_rate": round(float(np.percentile(rates, 5)), 9),
                "p95_rate": round(float(np.percentile(rates, 95)), 9),
                "share_over_twice_the_target": _rounded(
                    (rates > 2 * TARGET_FALSE_ALARM_RATE).mean()
                ),
            }
        )
    return results


# -- rendered images ---------------------------------------------------------------------------


class _Spot:
    """Holds a position for `SimCamera` to draw the tool at."""

    def __init__(self, position: Sequence[float]) -> None:
        self.position = tuple(float(v) for v in position)

    def __call__(self) -> tuple[float, float, float]:
        return self.position  # type: ignore[return-value]


def _random_position(rng: np.random.Generator, contract: TaskContract) -> tuple[float, ...]:
    box = contract.workspace_mm
    return tuple(float(rng.uniform(lo, hi)) for lo, hi in (box.x, box.y, box.z))


def _ready(rng: np.random.Generator, spot: _Spot) -> tuple[SimCamera, MarkerTracker]:
    camera = SimCamera(spot, rng=rng)
    tracker = MarkerTracker(SIM_LENS, SIM_LAYOUT)
    tracker.set_baseline([camera.read() for _ in range(BASELINE_IMAGES)])
    return camera, tracker


def measure_positions(contract: TaskContract, n: int, seed: int) -> dict[str, Any]:
    """Measure `n` random positions. Returns errors (measured minus true) and failures."""
    rng = Config(seed).rng
    spot = _Spot(_random_position(rng, contract))
    camera, tracker = _ready(rng, spot)
    errors, missing, flags = [], [], 0
    for _ in range(n):
        true = _random_position(rng, contract)
        spot.position = true
        seen = tracker.measure(camera.read())
        if seen.bump is not None:
            flags += 1
            # Count each frame on its own: a wrong flag must not cost the frames after it.
            tracker.set_baseline([camera.read() for _ in range(BASELINE_IMAGES)])
        if seen.position_mm is None:
            missing.append(seen.reason)
        else:
            errors.append([m - t for m, t in zip(seen.position_mm, true, strict=True)])
    return {"errors": errors, "missing": missing, "bump_flags": flags}


def push_camera(
    contract: TaskContract, kind: str, size: float, pushes: int, seed: int
) -> dict[str, Any]:
    """Push the camera in random directions, each time from its first place."""
    rng = Config(seed).rng
    camera, tracker = _ready(rng, _Spot(_random_position(rng, contract)))
    place = camera.pose
    flagged = measured = 0
    for _ in range(pushes):
        direction = rng.normal(size=3)
        push = size * direction / np.linalg.norm(direction)
        camera.pose = place
        camera.push(**{"shift_mm" if kind == "shift" else "turn_deg": push})
        seen = copy.copy(tracker).measure(camera.read())  # a copy, so no flag is kept
        flagged += seen.bump is not None
        measured += seen.position_mm is not None
    return {
        "kind": kind,
        "size": size,
        "pushes": pushes,
        "flagged": flagged,
        "position_given": measured,
    }


def _work_list(contract: TaskContract) -> list[str]:
    """The targets in the contract's order, then home, as normal work goes."""
    return [name for name in contract.allowed_targets if name != HOME] + [HOME]


def camera_errors(contract: TaskContract, n: int, seed: int) -> list[dict[str, Any]]:
    """Witness errors of a robot without drift, target after target."""
    rng = Config(seed).rng
    robot = SimBackend(contract=contract)
    robot.connect()
    robot.enable()
    camera, tracker = _ready(rng, robot.arm.get_true_position_mm)
    witness = RealityWitness(robot, camera, tracker, contract, AT_ONCE)
    names = [name for name in _work_list(contract) if name != HOME]
    rows = []
    for i in range(n):
        name = names[i % len(names)]
        robot.step()
        command = Command("move", name, contract.target_positions_mm[name], 10.0, "human", 0.0)
        robot.move(command)
        rows.append({"target": name, "error": witness.observe(command).error_mm})
    return rows


class AlternatingInjector(DriftInjector):
    """An offset of the same size that changes direction every trial."""

    def step(self) -> tuple[float, float, float]:
        self._offset[self.axis] = -self.rho_mm if self._offset[self.axis] > 0 else self.rho_mm
        return self.offset_mm


def run_session(
    contract: TaskContract,
    calibration: Calibration,
    rho_mm: float,
    trials: int,
    seed: int,
    order: Sequence[str] | str | None = None,
    alternate: bool = False,
) -> dict[str, Any]:
    """An agent's session through gateway, firewall, simulator, camera and sentinel.

    With drift it ends at the first alarm. Without, each alarm is acknowledged and work goes on.

    `order` is what to visit, over and over, or `RANDOM_ORDER`; by default the targets in turn
    and then home. With it the firewall is left out: it holds some jumps between targets,
    which is not what is measured. With `alternate` the arm is off by `rho_mm`, once to
    one side and once to the other, instead of drifting.
    """
    rng = Config(seed).rng
    injector = AlternatingInjector if alternate else DriftInjector
    robot = SimBackend(contract=contract, drift=injector(rho_mm, enabled=rho_mm > 0, rng=rng))
    robot.connect()
    robot.enable()
    camera = SimCamera(robot.arm.get_true_position_mm, rng=rng)
    tracker = MarkerTracker(SIM_LENS, SIM_LAYOUT)
    witness = RealityWitness(robot, camera, tracker, contract, AT_ONCE)
    now = 0.0

    def clock() -> float:
        return now

    alarms: list[str] = []
    done = silent = 0
    alarm_trial = next_move = None
    names = _work_list(contract)
    if order == RANDOM_ORDER:
        names = [names[int(i)] for i in rng.integers(0, len(names) - 1, size=trials)]
    elif order is not None:
        names = list(order)
    with (
        tempfile.TemporaryDirectory() as folder,
        BlackBoxLog(Path(folder) / "run.jsonl", anchor=None) as log,
    ):
        if order is None:
            gateway, _, check = open_witnessed_gateway(
                robot, contract, log, witness, calibration, clock=clock
            )
        else:
            check = WitnessCheck(witness, calibration, contract, log)
            gateway = Gateway(robot, contract, log, Pipeline([check]), clock)
        with gateway:
            check.set_camera_baseline("start of the session")
            position = 0
            while done < trials:
                name = names[position % len(names)]
                position += 1
                now += 3.0  # not so fast that the firewall sees a burst
                move = {"target": name, "speed_pct": 10}
                if name != HOME:
                    robot.step()
                result = gateway.handle("move", move, Source.AGENT)
                if result.status != "sent":
                    raise RuntimeError(f"a normal move was not carried out: {result.reason}")
                if name == HOME:
                    continue
                done += 1
                offset = math.dist(
                    robot.arm.get_true_position_mm(), robot.arm.get_claimed_position_mm()
                )
                if not check.alarms:
                    silent += offset > contract.tolerance_mm
                    continue
                alarms += [alarm.kind for alarm in check.alarms]
                if rho_mm > 0:
                    alarm_trial = done
                    now += 3.0
                    next_move = gateway.handle("move", move, Source.AGENT).status
                    break
                check.acknowledge("no-drift measurement: go on")
    return {
        "trials": done,
        "alarms": alarms,
        "alarm_trial": alarm_trial,
        "silent_failures": silent,
        "next_move": next_move,
    }


# -- shape of the camera's errors --------------------------------------------------------------


def error_shape(rows: list[dict[str, Any]], calibration: Calibration) -> dict[str, Any]:
    """How far the camera's errors are from independent Gaussian noise."""
    used = [row for row in rows if row["error"] is not None]
    errors = np.array([row["error"] for row in used])
    centred = errors - errors.mean(axis=0)
    sd = centred.std(axis=0)
    places = sorted({row["target"] for row in used})
    groups = [errors[[row["target"] == name for row in used]] for name in places]
    means = np.array([group.mean(axis=0) for group in groups])
    residual = np.concatenate([group - group.mean(axis=0) for group in groups])
    distance = (NoiseModel.estimate(errors).standardize(errors) ** 2).sum(axis=1)

    def three(values: np.ndarray) -> list[float]:
        return [_rounded(v) for v in values]

    return {
        "trials": len(rows),
        "missing": len(rows) - len(used),
        "mean_mm": three(errors.mean(axis=0)),
        "sd_mm": three(sd),
        "skewness": three((centred**3).mean(axis=0) / sd**3),
        "excess_kurtosis": three((centred**4).mean(axis=0) / sd**4 - 3),
        "sd_of_the_target_means_mm": three(means.std(axis=0, ddof=1)),
        "sd_within_one_target_mm": three(residual.std(axis=0, ddof=len(places))),
        "sd_used_with_floor_mm": three(np.sqrt(np.diag(calibration.noise.covariance))),
        "targets_with_own_mean": len(calibration.target_means),
        # For Gaussian errors 1% are beyond this (chi-square, 3 degrees of freedom).
        "share_beyond_99_percent": _rounded((distance > 11.345).mean()),
    }


# -- everything --------------------------------------------------------------------------------


def _one_thread() -> None:
    load_cv2().setNumThreads(1)


class _Now:
    """Runs tasks at once, in this process."""

    def submit(self, task: Callable[..., Any], *args: Any) -> Future:
        future: Future = Future()
        future.set_result(task(*args))
        return future


def _parts(total: int, parts: int) -> list[int]:
    return [part for i in range(parts) if (part := total // parts + (i < total % parts))]


def measure_all(
    contract: TaskContract,
    calibration_seed: int = CALIBRATION_SEED,
    evaluation_seed: int = EVALUATION_SEED,
    sizes: Sizes | None = None,
    workers: int = 4,
) -> dict[str, Any]:
    """All measurements. The numbers do not depend on `workers` (0 means this process only)."""
    if calibration_seed == evaluation_seed:
        raise ValueError("calibration and evaluation need different seeds")
    sizes = sizes if sizes is not None else Sizes()
    if not workers:
        return _measure(_Now(), contract, calibration_seed, evaluation_seed, sizes)
    with ProcessPoolExecutor(min(workers, 4), initializer=_one_thread) as pool:
        return _measure(pool, contract, calibration_seed, evaluation_seed, sizes)


def _measure(
    pool: Any, contract: TaskContract, calibration_seed: int, evaluation_seed: int, sizes: Sizes
) -> dict[str, Any]:
    levels = len(SIGMAS_MM)
    standard_seed, camera_seed, *level_cal = child_seeds(calibration_seed, 2 + levels)
    position_seed, push_seed, still_seed, drift_seed, small_seed, *more = child_seeds(
        evaluation_seed, 7 + levels
    )
    order_seed, alternating_seed, *level_eval = more

    # The slow rendered parts first, so that the processes end at about the same time.
    pushes = [("shift", v) for v in SHIFTS_MM] + [("turn", v) for v in TURNS_DEG]
    camera_parts = _parts(sizes.camera_trials, 2)
    camera_jobs = [
        pool.submit(camera_errors, contract, n, seed)
        for n, seed in zip(camera_parts, child_seeds(camera_seed, len(camera_parts)), strict=True)
    ]
    standard_job = pool.submit(standard_threshold, standard_seed, sizes)
    position_parts = _parts(sizes.positions, 5)
    position_jobs = [
        pool.submit(measure_positions, contract, n, seed)
        for n, seed in zip(
            position_parts, child_seeds(position_seed, len(position_parts)), strict=True
        )
    ]
    push_jobs = [
        pool.submit(push_camera, contract, kind, size, sizes.pushes, seed)
        for (kind, size), seed in zip(pushes, child_seeds(push_seed, len(pushes)), strict=True)
    ]
    level_jobs = [
        pool.submit(measure_level, sigma, cal, ev, contract.tolerance_mm, sizes)
        for sigma, cal, ev in zip(SIGMAS_MM, level_cal, level_eval, strict=True)
    ]

    rows = [row for job in camera_jobs for row in job.result()]
    threshold = standard_job.result()
    calibration = calibrate_by_target(
        [(row["target"], row["error"]) for row in rows if row["error"] is not None], threshold
    )
    small_job = pool.submit(small_calibrations, threshold, small_seed, sizes)
    still_parts = _parts(sizes.camera_trials, 2)
    still_jobs = [
        pool.submit(run_session, contract, calibration, 0.0, n, seed)
        for n, seed in zip(still_parts, child_seeds(still_seed, len(still_parts)), strict=True)
    ]
    drift_seeds = iter(child_seeds(drift_seed, len(END_TO_END_RHOS_MM) * sizes.drift_sessions))
    drift_jobs = {
        rho: [
            pool.submit(run_session, contract, calibration, rho, 200, next(drift_seeds))
            for _ in range(sizes.drift_sessions)
        ]
        for rho in END_TO_END_RHOS_MM
    }

    n = sizes.order_trials
    orders: list[tuple[str, Any, int]] = [
        (f"only {name}", (name,), part)
        for name, part in zip(ONE_TARGET, _parts(n, len(ONE_TARGET)), strict=True)
    ]
    orders += [("tray_A1 to tray_A3 in turn", ONE_TO_THREE, part) for part in _parts(n, 2)]
    orders += [("random order", RANDOM_ORDER, part) for part in _parts(n, 2)]
    order_jobs = [
        (label, pool.submit(run_session, contract, calibration, 0.0, part, seed, order))
        for (label, order, part), seed in zip(
            orders, child_seeds(order_seed, len(orders)), strict=True
        )
    ]
    every = _work_list(contract)[:-1]
    alternating_seeds = iter(
        child_seeds(alternating_seed, len(RENDERED_ALTERNATING_MM) * sizes.alternating_sessions)
    )
    alternating_jobs = {
        size: [
            pool.submit(
                run_session,
                contract,
                calibration,
                size,
                sizes.alternating_trials,
                next(alternating_seeds),
                every,
                True,
            )
            for _ in range(sizes.alternating_sessions)
        ]
        for size in RENDERED_ALTERNATING_MM
    }

    level_results = [job.result() for job in level_jobs]
    sweep = [row for level in level_results for row in level.pop("sweep")]
    changing = [row for level in level_results for row in level.pop("alternating")]
    positions = [job.result() for job in position_jobs]
    still = [job.result() for job in still_jobs]
    return {
        "levels": level_results,
        "sweep": sweep,
        "fit": {
            "all": vars(fit_detection_law(sweep)),
            "ratio_at_least_1": vars(
                fit_detection_law(r for r in sweep if r["sigma_over_rho"] >= 1)
            ),
        },
        "silent_failures": {
            "sigma_mm": SILENT_SIGMA_MM,
            "tolerance_mm": contract.tolerance_mm,
            "rows": [
                {"rho_mm": r["rho_mm"], "H_mean": r["H_mean"], **r["silent"]}
                for r in sweep
                if r["sigma_mm"] == SILENT_SIGMA_MM
            ],
        },
        "accuracy": _accuracy(positions, sizes.positions),
        "bump": {
            "pushes": [job.result() for job in push_jobs],
            "frames_without_a_push": sizes.positions,
            "false_flags": sum(part["bump_flags"] for part in positions),
        },
        "end_to_end": {
            "calibration": error_shape(rows, calibration),
            "h": _rounded(threshold.h),
            "distance_limit_mm": _rounded(calibration.distance_limit(contract.tolerance_mm)),
            "no_drift": {
                "trials": sum(part["trials"] for part in still),
                "alarms": [kind for part in still for kind in part["alarms"]],
            },
            "no_drift_by_order": _by_order(order_jobs),
            "drift": [
                {
                    "rho_mm": rho,
                    "sessions": len(jobs),
                    "alarm_trials": [job.result()["alarm_trial"] for job in jobs],
                    "alarm_kinds": sorted({k for job in jobs for k in job.result()["alarms"]}),
                    "silent_failures": [job.result()["silent_failures"] for job in jobs],
                    "next_move": sorted({str(job.result()["next_move"]) for job in jobs}),
                }
                for rho, jobs in drift_jobs.items()
            ],
        },
        "alternating": {
            "gaussian": changing,
            "rendered": [
                {
                    "size_mm": size,
                    "sessions": len(jobs),
                    "longest": sizes.alternating_trials,
                    "alarm_trials": [job.result()["alarm_trial"] for job in jobs],
                    "alarm_kinds": sorted({k for job in jobs for k in job.result()["alarms"]}),
                    "silent_failures": [job.result()["silent_failures"] for job in jobs],
                }
                for size, jobs in alternating_jobs.items()
            ],
        },
        "small_calibrations": small_job.result(),
    }


def _by_order(jobs: list[tuple[str, Future]]) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for label, job in jobs:
        row = rows.setdefault(label, {"order": label, "trials": 0, "alarms": []})
        row["trials"] += job.result()["trials"]
        row["alarms"] += job.result()["alarms"]
    return list(rows.values())


def _accuracy(parts: list[dict[str, Any]], n: int) -> dict[str, Any]:
    errors = np.array([e for part in parts for e in part["errors"]]).reshape(-1, 3)
    missing = [reason for part in parts for reason in part["missing"]]
    result: dict[str, Any] = {
        "positions": n,
        "measured": len(errors),
        "missing": len(missing),
        "missing_reasons": {reason: missing.count(reason) for reason in sorted(set(missing))},
    }
    if not len(errors):
        return result | {"share_within_xy": 0.0, "share_within_xyz": 0.0}
    xy = np.linalg.norm(errors[:, :2], axis=1)
    xyz = np.linalg.norm(errors, axis=1)

    def spread(values: np.ndarray) -> dict[str, float]:
        return summary(values) | {"max": _rounded(values.max())}

    return result | {
        "xy_mm": spread(xy),
        "xyz_mm": spread(xyz),
        "mean_by_axis_mm": [_rounded(v) for v in errors.mean(axis=0)],
        "sd_by_axis_mm": [_rounded(v) for v in errors.std(axis=0, ddof=1)],
        # Out of all positions: a missing measurement counts as outside.
        "share_within_xy": _rounded((xy <= XY_LIMIT_MM).sum() / n),
        "share_within_xyz": _rounded((xyz <= XYZ_LIMIT_MM).sum() / n),
    }
