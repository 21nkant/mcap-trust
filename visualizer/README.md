# mcap-trust visualizer

Replays an `mcap-trust` JSON report as a real-time 3D scene (three.js). It runs entirely in the browser: files you open are not uploaded.

```bash
npm install
npm run dev        # http://localhost:5173
npm run build      # type-checks, then writes dist/ (static files for any host)
npm test
```

Get a report and drop it on the page:

```bash
mcap-trust audit run.mcap --json report.json
mcap-trust diff base.mcap run.mcap --config trust.toml --json diff.json
```

## Recording the demo

Open `/?demo=1&hide=1`, or press `D` then `H`. The showcase runs for 25 seconds and loops. With controls hidden, a click or tap anywhere brings them back.

If your system asks for reduced motion, nothing moves by itself: step through the chapters with Back and Next, or `←` and `→`.

| Key | Action |
|---|---|
| `D` | start or stop the demo |
| `H` | hide or show controls |
| `F` | full screen |
| drag, scroll wheel | orbit and zoom the camera; **Reset camera** gives it back |
| `Esc` | leave the demo, show controls |
| `Space`, `←`, `→` | play or pause, step (`Shift` for larger steps) |
| `↑`, `↓`, `PgUp`, `PgDn` | scroll the topics, with the timeline focused |
| `1` to `6` | switch view |

Add `&quality=high` when recording. Without it, resolution and floor reflections step down if frames take longer than 30 ms.

## The six scenes

| View | What the report drives |
|---|---|
| Byte stream | one block per chunk (grouped above 64), coloured by CRC result, and a wall at the last valid byte |
| Timeline | a ring per topic, worst first, with gaps cut out; the LiDAR drops out when its own topic does |
| Frozen sensors | two projected frames; a `STALE001` stream locks inside a red crystal while the robot drives on |
| Clocks and TF | the frames and lag that findings name, and the curve each timing finding implies |
| Aligned diff | two ghost robots that snap together on a shared event; each stops at its own measured time |
| Verdict | one marker per check around the robot, and the exit code |

`src/lib/story.ts` decides what each scene may claim and has no three.js in it, so it can be tested. `src/stage/` draws it. The page keeps one WebGL context; if WebGL is missing, cannot draw to half-float targets, or fails later, `src/stage/lifeline.ts` frees it and the panels still show the report.

## What is measured and what is drawn

Reports hold findings and totals, not messages. Offsets, times, rates, limits, durations and verdicts come from the report. These do not, and the page says so where they appear:

- blocks are equal in size, because chunk sizes are not reported; a corrupt block marks the approximate place, and its byte offset is exact
- chunks read `? unsure` when only some CRCs were verified, because the report does not say which
- timeline and ring ticks are spaced by average rate
- the LiDAR scenery, the robot and its driving speed
- where coordinate frames float; only their names and lag are reported
- camera and lidar pictures are stand-ins for payloads; `NOT FLAGGED` means no finding, not proof that the sensor kept changing
- curve shapes between measured points, and their jitter
- the 33 MiB memory line is the peak from the project's 10 GB benchmark, and appears on the sample scenarios only
- the offset between two runs before they snap together, and the distance and braking curve after it

## Sample scenarios

`src/samples/*.json` is real CLI output for synthetic recordings. Regenerate it after a schema change, using a Python that has mcap-trust's dependencies:

```bash
python scripts/generate_samples.py
```
