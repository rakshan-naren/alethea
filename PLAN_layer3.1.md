# Plan: Layer 3.1, local dashboard and visual proof

Baseline before this layer: 674 tests passed, ruff clean.

## Files
| File | Purpose |
|---|---|
| `blindspot/dashboard/__init__.py`, `__main__.py` | `python -m blindspot.dashboard [--port N] [--contract PATH]` |
| `blindspot/dashboard/session.py` | Holds the live robots and performs actions. No HTML |
| `blindspot/dashboard/pages.py` | Turns session data into HTML. No robot access |
| `blindspot/dashboard/server.py` | stdlib `ThreadingHTTPServer` on 127.0.0.1, routes, request checks |
| `blindspot/dashboard/suite.py` | Runs the Layer 3 tests in subprocesses and reads the counts |
| `scripts/visual_proof.py` | Drives Chromium, asserts, screenshots, writes `proof/layer3/PROOF.md` |
| `tests/test_dashboard_*.py`, `tests/test_visual_proof.py` | Tests |
| `pyproject.toml` | new `proof` extra: playwright |
| `README.md`, `DECISIONS.md` | Docs |

Layers 1-5 code and existing tests are not changed.

## Design choices
1. **Stdlib server, server-rendered HTML.** No new runtime dependency, no JavaScript needed, nothing fetched from the internet. Actions are POST forms, followed by a redirect to the page.
2. **127.0.0.1 is a constant, not an option.** There is no `--host`. Because any web page open in the user's browser can send requests to localhost, the server also refuses a wrong `Host` header and cross-site POSTs.
3. **One fake SDK.** The mocked PiPER uses `tests/fake_piper.py`, loaded by path, so the dashboard shows the same mock the Layer 3 tests use (and whose signatures they compare with the real SDK). The dashboard therefore needs a repo checkout, as does its Tests page. A missing file gives a clear error.
4. **No path to hardware.** The dashboard never calls `connect()` on a PiperBackend without the fake `sdk_factory`. The "no hardware" demo only calls `make_robot("piper")`, which never opens CAN. If a CAN interface does exist on the machine, the page says the call did not fail; it does not invent an error.
5. **Unknown target.** The Layer 3 drivers check only physical limits; target names were left to higher layers. The button sends the name through the real Layer 5 `Gateway` wrapped round the same robot, and the page says that Layer 5 refused it. The page also states that the driver alone does not check names. No driver behaviour is changed or faked.
6. **Live state shows both backends.** SimBackend has no joint, current or temperature model, so all of those are `MISSING (None)`. Unreliable-current flags come from the mocked PiPER (raw 0 on joints 4-6). A present-but-invalid value shows its raw number plus a flag.
7. **Fault injection.** The faults are the Layer 2 injectors, switched through `SimBackend.set_injector_enabled`. The spoof injector has one mode per instance, so changing mode uses a new SimBackend/injector as needed; the page must say when state was reset. True position comes from `robot.arm`, claimed from `read_state()`.
8. **Tests page.** Fixed list of Layer 3 test files, no user input in the command. Counts come from pytest's JUnit XML, not from expected numbers. Split into parallel parts, since the virtual-bus file is slow.
9. **Proof script.** Fails on the first false assertion, exits non-zero, and does not leave a PROOF.md that claims success. Assertions read the visible page text, scoped to the relevant element. Where possible the expected value is taken from the contract or a Layer 3 call made by the script, not typed in.

## How each acceptance criterion is tested
| Criterion | Test |
|---|---|
| Script runs end to end, 12+ screenshots | Run `python scripts/visual_proof.py`; exit 0; count PNG files; test that a failing assertion fails the script |
| No hard-coded values | Tests that change the contract, drift, fake SDK readings or driver result and check the page changes. Reviewer reads the code |
| Only 127.0.0.1 | Test the bound address, that the LAN address refuses connections, and that a foreign Host or Origin is rejected |
| Screenshots match PROOF.md | Verifier opens every one |
| PiPER labelled as mocked | Tests for the banner wherever mocked data is shown; asserted before each PiPER screenshot |
| Earlier tests pass, ruff clean | Full suite and ruff |
