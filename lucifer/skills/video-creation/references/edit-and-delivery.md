# Edit and delivery: tool reference

`lucifer_video.py` (here `$LV`) runs on Python 3.8+ with ffmpeg. numpy makes the analysis
accurate. Without numpy it still runs in a basic mode, and `doctor` says so. Nothing in it
uploads or publishes.

## Commands

| Command | What it does | Example |
|---|---|---|
| `doctor [--fix] [--json]` | checks Python, ffmpeg, ffprobe, encoders and numpy. `--fix` installs a static ffmpeg and numpy into `scripts/pylib/`, which survives on `/workspace` | `$LV doctor --fix` |
| `analyze song [--png] [--bpm N] [--downbeat S]` | tempo, bar grid, sections, hook, bass drop-outs, Short window -> `*.analysis.json`, with `--png` a song map | `$LV analyze master/song.wav --png` |
| `plan analysis --mode short\|video\|background` | bar-aligned edit plan (JSON) | `$LV plan a.json --mode short --title "Tajný svet"` |
| `shotlist plan [--takes 2]` | Markdown shot list + generation budget for Canon | `$LV shotlist plan.json --out shotlist.md` |
| `assign plan [s03=clip] [C=loop] [--from-dir dir] [--in-order]` | puts clips into slots | `$LV assign plan.json --from-dir clips/` |
| `loop clip [--method crossfade\|pingpong] [--xfade 1.0]` | seamless loop, prints the seam SSIM | `$LV loop clips/C_take1.mp4 --out clips/C_loop.mp4` |
| `frame clip --at first\|last\|<s>` | grabs a frame (continuity, loops) | `$LV frame clips/s02_pick.mp4 --at last --out stills/s03_still.png` |
| `render plan --out file [--preview]` | the video | `$LV render plan.json --out renders/final.mp4` |
| `qa video [--plan] [--loop] [--preview]` | automated checks + contact sheet, exit 1 on FAIL | `$LV qa renders/final.mp4 --plan plan.json` |
| `stills video --count 6 --out dir` | sharpest frames: `still_*.jpg`, plus `thumb_*_1280x720.jpg` for 16:9 videos | `$LV stills renders/final.mp4 --out thumbs/` |
| `info file` | what ffmpeg sees in a file | `$LV info clips/s01_take1.mp4` |

### Naming clips for `assign --from-dir`

| File | Goes to |
|---|---|
| `s03.mp4`, `s03_take1.mp4`, `s03_take2.mp4` | slot s03 (the first take, unless there is a pick) |
| `s03_pick.mp4` | slot s03, wins over takes |
| `C.mp4`, `C_take1.mp4` | every slot of background scene C |
| `C_loop.mp4` | scene C, wins, and is used as a ready loop (no extra crossfade) |

Files with other names (for example `clip00.mp4` straight from a download) match nothing.
Rename them, assign them by hand (`s01=clip00.mp4`), or use `--in-order` to fill empty slots
in alphabetical order. `--overwrite` replaces clips that are already assigned.

## The plan file

Top level: `title`, `song` (absolute path to the master), `bpm`, `bar_seconds`,
`canvas {width, height, fps}`, `audio {start, end, fade_in, fade_out}`, `grade`, `grain`,
`sharpen`, `fade_in_from_black`, `fade_out_to_black`, `notes`, `slots[]`.

Each slot:

| Field | Meaning | Edit it? |
|---|---|---|
| `id`, `start`, `end`, `seconds`, `bars`, `section` | where the slot sits on the bar grid | no. Re-plan instead (`--cut-bars`, `--start/--end`) |
| `scene` | background scene letter (A, B, C, D, E, A2...) | rarely |
| `clip` | path of the assigned clip | via `assign` |
| `clip_in` | seconds into the clip where the shot starts | yes: skip a bad start |
| `speed` | 1.0 = real time, 0.8 = slower | yes |
| `fill` | when the clip is shorter than the slot: `auto` (picks trim, slow if at most 25 % short, or loop), `slow`, `loop`, `pingpong` | yes |
| `focus_x`, `focus_y` | 0-1, which part the crop keeps (9:16 from a 16:9 clip: 0 = left edge, 1 = right) | yes |
| `transition_in` | `{"type": "cut"}` or `{"type": "dissolve", "seconds": 1.2}` | yes |
| `generate_seconds` | how long to generate the clip | information |
| `accents` | bass drop-outs and hits inside the slot, in seconds from its start | information: put the visual event there |
| `prompt`, `note` | your shot description, which the shot list prints | yes |
| `loop_xfade` | crossfade length for automatic loops (background) | rarely |

## How the render works

1. Each slot is rendered on its own at working resolution (720p for `--preview`,
   otherwise 1080p, or 1080x1920 for Shorts) and cached in `.lucifer_cache/`. A re-render
   after one clip swap only redoes that slot.
2. Hard cuts are joined losslessly. Dissolves use `xfade`.
3. Post chain: grade (`witnessed`, `amber-night`, `blue-hour` or `none`), Lanczos upscale to
   4K, light sharpening (`--sharpen`, default 0.5), film grain (`--grain`, default 3), and
   fades from and to black (0.5 s in, 2 s out; `--no-fades` turns them off).
4. Video: H.264 High, `tune film`, CRF 18 (`--crf`), 24 fps, yuv420p. `--speed fast|balanced|best`
   trades time for slightly smaller and cleaner files.
5. Audio: Canon's master, not re-mixed: AAC 384 kbps (48 kHz) in .mp4, or `--audio pcm` for
   the bit-exact master in .mov. Shorts get only short fades at the window edges.
   Audio inside the clips is never used.
6. The file gets the title, the artist and the comment "Visuals created with AI (Grok
   Imagine). Music: Canon Divine." A `<file>.render.json` sidecar records the exact plan,
   clips and settings.

`--dry-run` prints the ffmpeg commands without running them. `--allow-missing` renders dark
frames for empty slots, for drafts only.

Long renders: start them with `nohup ... > renders/render.log 2>&1 &` and check
`tail -3 renders/render.log`. As a rough guide on a small cloud computer, a 1080p render takes
about 1.5x the song's length and 4K about 3x. Previews are much faster.

## QA checks

| Check | PASS | Otherwise |
|---|---|---|
| length | equals the plan (within 1 frame or 50 ms) | FAIL |
| resolution, frame rate, codec, 48 kHz stereo audio | as planned | FAIL / WARN |
| loudness = master | within 0.5 LU (1.0 LU with fades, or for `--preview`) | FAIL |
| true peak | at most 0.0 dBTP | WARN |
| audio is the master, in sync | offset under 2 ms | under 20 ms WARN, else FAIL |
| black gaps | none (except planned fades) | FAIL |
| frozen picture | nothing frozen for more than 4 s | WARN |
| loop seam (`--loop`) | SSIM 0.85 or more | WARN |
| contact sheet | written next to the video | look at it yourself |

`--out report.json` saves the results. The exit code is 1 when anything FAILs.

## Delivery specs

| Output | Spec |
|---|---|
| YouTube music video / visualizer | `final_*_4k.mp4`: 3840x2160, 24 fps, H.264 CRF 18, AAC 384 kbps 48 kHz. YouTube re-encodes 4K uploads with its better codec, so 4K looks better than 1080p even from 720p sources |
| YouTube Short | `final_short.mp4`: 1080x1920, 24 fps. The plan keeps it at 15-45 s |
| Archive or Canon's own edit | `--audio pcm` -> .mov with the bit-exact master |
| Thumbnails | `thumbs/thumb_*_1280x720.jpg`: 16:9, no text added. Canon chooses |

YouTube settings for when Lucifer uploads after Canon's final yes (never part of this toolkit):

- Visibility **Private** first. Canon checks it on YouTube before anything changes.
- "Altered or synthetic content": **Yes**, because the scenes are realistic and AI-generated.
- Never crop or hide watermarks that the generator adds.
- Title and description: plain, no hashtags. The music credit is Canon Divine.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `doctor` reports ffmpeg missing | `$LV doctor --fix`. Or point `LUCIFER_FFMPEG` / `LUCIFER_FFPROBE` at your binaries |
| BPM is half or double | `analyze --bpm <Canon's BPM>`, or narrow it with `--bpm-min 70 --bpm-max 100` |
| The first beat is off | `analyze --downbeat <seconds of the first downbeat>` |
| Section boundaries feel wrong | Edit the plan or use `--cut-bars`; the analysis is a starting point |
| "frozen picture" WARN | the clip is shorter than its slot: set `"fill": "loop"` or `"slow"`, or generate longer |
| QA sync or loudness FAIL | do not ship. Re-render without changing the audio settings, and check that the plan's `song` is the master |
| The 9:16 crop cuts off the subject | set `focus_x` (0 = left, 1 = right) on that slot |
| Disk full | delete `.lucifer_cache/` and old previews. Masters and picks stay |
| Debug output | `LUCIFER_DEBUG=1 $LV ...` prints every ffmpeg command |
