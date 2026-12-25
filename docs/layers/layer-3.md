# Layer 3: Driver interface
Goal: one Robot interface, two backends. All higher layers talk only to the Robot ABC.
Build:
- SimBackend: adapter making SimulatedArm usable as a driver, with the Layer 2 fault injectors switchable.
- PiperBackend(Robot) for the AgileX PiPER X using piper_sdk over CAN. No arm is connected. Install piper_sdk with pip and read its installed source to learn the real API. Do not guess method names. Mark anything unconfirmed UNVERIFIED.
  - Importing never opens CAN. Connection only in an explicit connect().
  - Hard speed cap (default 30%). Refuse commands outside the loaded TaskContract workspace. Never enable motors implicitly: require explicit enable(). Provide a disable/rest path. Docstring notes the arm may drop at power-off.
  - SDK-unavailable readings become None. Some joints report bus current as zero: keep the raw value and flag current as unreliable per field.
  - Every state reading is timestamped.
- make_robot(backend="sim" | "piper", ...). Selecting piper with no hardware or CAN fails fast with a clear error, never hangs.
Acceptance criteria:
- One shared behavioral test suite passes against SimBackend and a mocked PiperBackend: read_state shape, move returns a Decision, out-of-contract move refused, speed cap enforced, missing reading is None.
- No test touches real CAN or hardware.
- Every UNVERIFIED piper_sdk assumption is listed in DECISIONS.md.
