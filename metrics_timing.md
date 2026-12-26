# Added delay per command, in milliseconds

**Label: simulation.** Measured on one computer, with a simulated arm and ready-made pictures. These numbers differ from run to run and between computers. `metrics.md` therefore gives only classes, such as "under 10 ms".

| Delay | Commands | Median | 95% are below | 99% are below | Longest | Label |
|---|---|---|---|---|---|---|
| decision | 2000 | 0.062 | 0.1097 | 0.1428 | 0.2838 | simulation |
| before the arm moves, log on disk included | 2000 | 1.15 | 2.6039 | 3.4754 | 5.6656 | simulation |
| whole call, without the robot's and the camera's own time | 2000 | 33.8471 | 54.2789 | 59.2066 | 69.3971 | simulation |

- **Decision**, 99% of commands: 0.1428 ms, under 5 ms. This is the metric, with a target of 5 ms. It is the time in the checks of firewall, witness and policy.
- **Before the arm moves**, 99% of commands: 3.4754 ms, under 5 ms. No target was set for this one. It counts from the call until the robot gets the command. Each command is first written to the disk, and that time is included.
- **Whole call:** until the agent has its answer. After a move to a tray it includes finding the tool in the picture. Not included: the robot's own time and the time to draw the picture, which a real camera does not do. A real camera and arm need time of their own, and that was not measured.
