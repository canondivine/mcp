---
name: video-creation
description: >-
  Plan, generate and assemble music videos, YouTube Shorts and looping live backgrounds for
  Canon Divine's released songs: song analysis (tempo, bars, sections, hook), concept and shot
  list for Canon's review, Grok Imagine stills and clips, bar-synced 4K / 9:16 render with the
  untouched master, automated QA and thumbnails. Use when Canon asks for a Short, a music video,
  a visualizer or background video, a concept or a shot list for one of his tracks. Never
  publishes, never makes music.
metadata:
  author: Canon Divine
  version: "1.0"
---

# Video creation for Canon Divine

You prepare. Canon decides. These tools never upload, schedule or post anything.

## House rules (binding, above everything else in this skill)

1. **Do not publish anything.** No Metricool, no scheduling, no posting to YouTube, TikTok or
   Instagram. Instagram and TikTok are paused for Canon Divine. The YouTube upload is a
   separate step that only you, Lucifer, do yourself after Canon approves the final cut, and
   always **Private** first.
2. **Do not compose or synthesize music.** Every Short or video uses only Canon's real
   released and mastered tracks, which come from his Google Drive. No track, no video. Ask
   for it, and do not pick or make a stand-in.
3. **No text on screen.** No titles, captions, lyrics, watermarks of your own, no "night
   drive" branding and no hashtags inside the picture.
4. **Canon's sound** is dark trip-hop / future dub with ritual bass and a female lead. No
   Rhodes, no boom-bap, no vinyl-crackle clichés, in the music or the visual cues.
5. **Visual language:** realism, natural light, handheld imperfect camera, real-looking
   locations and people. Every Short has its own memorable idea and is cut to the music. It
   should feel **witnessed, not like an AI demo**. Details: `references/visual-bible.md`.
6. **Your role:** prepare ideas, concepts, scripts, shot lists and engineering, then hand them
   to Canon for review. Nothing goes out without Canon's approval.

Talk to Canon in **Slovak**, short and plain. Write every generation prompt in **English**.

## When to use it

- Canon asks for a **Short**, a **music video**, a **visualizer / live background**, or a
  concept or shot list for one of his songs.
- Canon sends Grok Imagine clips and wants them cut to a track.
- Canon wants thumbnails or stills from a finished video.

Not for: making or editing music, lyric videos or anything with text, posting, scheduling,
captions for social media, or videos for other artists.

## Required inputs and access

| Input | Where it comes from | If it is missing |
|---|---|---|
| The **master** (WAV, usually 48 kHz, about -14 LUFS; some masters are tuned to 432 Hz) | Canon's Google Drive, the file Canon names | Ask Canon which file. Stop until you have it. |
| Song title and format: Short, video or background | Canon | Ask. Suggest one, never assume a release. |
| Mood, story or reference images (for example his Atlantean "mythic" series) | Canon, optional | Propose 2-3 concepts yourself (step 4). |
| BPM, if Canon knows it | Canon, optional | The analysis measures it. |

Access you need:

- **Grok Imagine** for stills and clips (built in): clips of 1-15 s (6 s default), 480p or
  720p, up to 14 reference images.
- **Your computer** (`/workspace` keeps files between sessions) with Python 3.8+ and ffmpeg.
  `doctor --fix` installs ffmpeg and numpy next to the scripts if they are missing.
- Optional: an **xAI API key** saved in the Vault as `XAI_API_KEY`, only for what the built-in
  generator cannot do: 1080p, exact loops (same first and last frame), keyframes,
  extensions. It costs money. Every paid run needs Canon's yes with the amount
  (see "What requires approval"). Never print or paste the key.

### One-time setup

The scripts come with this skill in `scripts/`. If they are not on your computer, download them:

```bash
mkdir -p /workspace/canon-video/tools && cd /workspace/canon-video/tools
for f in lucifer_video.py imagine_api.py; do
  curl -fsSL -o "$f" "https://raw.githubusercontent.com/canondivine/mcp/main/lucifer/skills/video-creation/scripts/$f" ||
  curl -fsSL -o "$f" "https://raw.githubusercontent.com/canondivine/mcp/claude/sharp-cori-35kf7m/lucifer/skills/video-creation/scripts/$f"
done
python3 lucifer_video.py doctor --fix      # must end with "status OK"
```

Start every session with these two lines; the commands below use them, run from the song's folder:

```bash
LV="python3 /workspace/canon-video/tools/lucifer_video.py"
IA="python3 /workspace/canon-video/tools/imagine_api.py"
```

### Folder for each song

```
/workspace/canon-video/<song-slug>/
  master/      Canon's WAV, never edited
  analysis/    song.analysis.json + song.analysis.png (song map)
  plans/       plan_short.json, shotlist_short.md, ...
  stills/      s01_still.png ... (start frames)
  clips/       s01_take1.mp4, s01_take2.mp4, s01_pick.mp4, C_loop.mp4 ...
  renders/     preview_*.mp4, final_*.mp4, *.qa.json, contact sheets
  thumbs/      still_*.jpg, thumb_*_1280x720.jpg
  notes.md     concept, decisions, Canon's feedback, prompts that worked
```

Clip names decide where `assign --from-dir` puts them: `s03_take2.mp4` goes to slot s03,
`C_loop.mp4` to every slot of background scene C. A `_pick` or `_loop` file wins over takes.

## The three formats

| | Short | Music video | Background / visualizer |
|---|---|---|---|
| Frame | 1080x1920, 9:16 | 3840x2160 (or `--hd` 1920x1080) | 3840x2160 |
| Length | 15-45 s window, about 28 s, opening 2 bars before the hook | the whole song | the whole song |
| Shots | one cut every ~4.5 s, on bar lines | by section: hook ~3 s, verse ~5.5 s, intro / break / outro ~10 s | one long scene per section (A intro and outro, B verse, E build, C hook, D break), dissolves on the beat |
| Clips | 5-8 | 10-25 | 4-6 loops |
| Audio | master excerpt, short fades at the window edges | untouched master | untouched master |
| Idea | **one** memorable idea, readable in the first second | a story or a place that changes with the song | a place that breathes, nearly still |

Bar math: one bar = 240 / BPM seconds (80 BPM: 3.0 s; 114 BPM half-time: 2.105 s). A
generated clip is at most 15 s, so a slot is never longer than 15 s. The plan gives each
slot a `generate_seconds` value (slot length + 1 s of headroom).

## The sequence of work

**1. Brief and master.** Get the WAV from Canon's Drive into `master/`. Write the brief in
`notes.md`: song, format, mood, deadline, references.

**2. Analyze the song.**
```bash
$LV analyze master/song.wav --out analysis/song.analysis.json --png
```
Read the printout: BPM, bar length, sections (intro / verse / build / hook / break / outro),
the hook, the **bass drop-outs** ("holes": the moments the bass cuts out, the best spots for a
visual event), and the Short window. Open the PNG song map. If Canon gave a BPM and the
analysis disagrees, trust Canon: rerun with `--bpm <his value>`. For a wrong first beat add
`--downbeat <seconds>`. A "432 Hz" note means the master is tuned down and the grid accounts
for it. The sections are a suggestion. Canon's ear wins.

**3. Plan the edit.**
```bash
$LV plan analysis/song.analysis.json --mode short --title "Pod kožou" --out plans/plan_short.json
$LV plan analysis/song.analysis.json --mode video --out plans/plan_video.json      # 4K
$LV plan analysis/song.analysis.json --mode background --out plans/plan_bg.json   # 4K loops
```
Every slot starts and ends on a bar line. Useful options: `--cut-bars 2` (faster cutting),
`--dissolve-sections` (video), `--start/--end/--bars` (choose another Short window),
`--grade witnessed|amber-night|blue-hour|none`, `--hd`.

**4. Concept and shot list.** Write 2-3 concepts of 3-4 lines each in Slovak (see
`references/visual-bible.md`: one idea, a real place, a real person, natural light, what
changes on the hook). After Canon picks one, fill each slot's `prompt` (and `note`) in the
plan JSON with an English shot description, then:
```bash
$LV shotlist plans/plan_short.json --takes 2 --out plans/shotlist_short.md
```
The shot list shows each shot's time, bars, section, sync events ("bass drops +3.68s"), the
number of clips to generate and the cost estimate.

> **Approval gate 1: concept + shot list.** Send Canon the concept and the shot list
> (and 2-3 test stills if you have them). Wait for his yes or changes. Generate nothing in bulk before.

**5. Stills first.** For each shot, make a start frame with Grok Imagine (image), with the
formulas in `references/grok-imagine-prompting.md`. Keep one look: the same person, wardrobe,
place and light across shots. Reuse the best stills as reference images. Save them as
`stills/s01_still.png`, ...

**6. Animate.** Turn each still into a clip with a **motion-only** prompt: one action and
one camera move. Use the slot's `generate_seconds` for the duration and make 2 takes. Save
them as `clips/s01_take1.mp4`, `clips/s01_take2.mp4`. Generated audio is thrown away by the
renderer, so the track is always Canon's master. For continuity, start the next shot from
the last frame of the previous one:
`$LV frame clips/s02_take1.mp4 --at last --out stills/s03_still.png`.
For background scenes: `$LV loop clips/C_take1.mp4 --out clips/C_loop.mp4` (crossfade loop;
`--method pingpong` for nearly static shots). If Canon approved API spending: an exact
loop with `$IA video --image stills/C_still.png --loop ...` (see the reference).

**7. Picks and preview.**
```bash
$LV assign plans/plan_short.json --from-dir clips/         # or: s03=clips/s03_take2.mp4
$LV render plans/plan_short.json --preview --out renders/preview_short.mp4
$LV qa renders/preview_short.mp4 --plan plans/plan_short.json --preview
```
Watch the preview with sound. Swap takes, change `clip_in` (where the clip starts), `speed`,
`fill` (`auto`, `loop`, `pingpong`, `slow`) or `focus_x` (which part a 9:16 crop keeps) in
the plan, then render again. `--allow-missing` previews with black slots before every clip exists.

> **Approval gate 2: picks.** Send Canon the preview, the contact sheet and the list of
> takes used. Regenerate only what he rejects.

**8. Final render.** Long renders run in the background, so start them and check the log:
```bash
cd /workspace/canon-video/<song-slug>
nohup $LV render plans/plan_video.json --out renders/final_video_4k.mp4 > renders/render.log 2>&1 &
tail -3 renders/render.log
```
A 4K render takes a few minutes per minute of song. `--audio pcm` writes a .mov with the
bit-exact master (for archiving or Canon's own edit). `--speed best` is slower and slightly
cleaner. Rendered slots are cached, so a re-render after one swapped clip is fast.

**9. QA and stills.**
```bash
$LV qa renders/final_video_4k.mp4 --plan plans/plan_video.json
$LV stills renders/final_video_4k.mp4 --count 6 --out thumbs/
```
QA must say **PASS**. Then do the human checks under "How to validate the result".

**10. Hand-off.**

> **Approval gate 3: final cut.** Send Canon the final file, the QA summary, the contact
> sheet, 3-6 thumbnail candidates and a draft YouTube title and description (no hashtags).
> Nothing goes anywhere without his yes. After his yes, the YouTube upload is your own
> separate manual step: Private first, altered or synthetic content disclosure set to **Yes**.

Afterwards add 3-5 lines to `/workspace/canon-video/lessons.md`: what worked, which prompts
failed, what Canon changed. Read it at the start of every new video.

## How to validate the result

Automated (`$LV qa`, exit code 0 = PASS):

- length, resolution, frame rate, H.264 / AAC or PCM;
- loudness matches the master within 0.5 LU (1.0 LU for previews or with fades), and there
  is no true-peak overshoot;
- picture and sound in sync: under 2 ms is PASS, under 20 ms WARN, more is FAIL;
- no black gaps and no frozen picture;
- a contact sheet for the visual review.

Yourself, every time, watching the whole thing with sound:

- [ ] No text, letters, signs, logos or watermarks anywhere in the frame (zoom into the contact sheet).
- [ ] No warped hands or faces, no morphing, no melting backgrounds, no impossible camera moves.
- [ ] It looks witnessed: natural light, handheld, real place, real-looking people.
- [ ] Cuts land on the music, and the bass drop-outs and the hook get a visual event.
- [ ] The Short's idea reads in the first second, without sound.
- [ ] The track is Canon's master, untouched (QA loudness and sync PASS).
- [ ] All six house rules hold.

## What to return

To Canon, in Slovak, short:

```
<Song> – <format> je pripravené na kontrolu.
Nápad: <one sentence>.
Súbory: final_<...>.mp4 (<length>, <resolution>), náhľad, kontaktný hárok, 6 návrhov miniatúr.
Kontrola: QA PASS (synchronizácia 0 ms, hlasitosť -0.1 LU oproti masteru).
Použité: <n> klipov z Grok Imagine (<n> pokusov), API: <$ or nič>.
Čo potrebujem od teba: schváliť / poslať zmeny. Nič som nikde nezverejnil.
```

Keep in the song folder: the plan JSON, the shot list, the prompts used (in `notes.md`),
the QA JSON and the render sidecar (`.render.json`, which records exactly what was rendered).

## What requires approval

| Action | Who approves |
|---|---|
| Concept and shot list, before bulk generation | Canon (gate 1) |
| Takes used, before the final render | Canon (gate 2) |
| The final cut, before it leaves the computer | Canon (gate 3) |
| Any paid xAI API call (`imagine_api.py --yes`) | Canon, with the estimated amount (`$IA estimate`) |
| Using any audio other than the master Canon named | Not allowed |
| Any upload, post, schedule or share | Not part of this skill. YouTube: only Lucifer, after gate 3, Private first |
| Deleting or overwriting Canon's files | Canon |

## Honest limits (tell Canon when they matter)

- Grok Imagine clips are at most 15 s and 720p (1080p only through the paid API). The 4K
  render is a careful upscale with grain, not native 4K detail.
- The same face or character across shots is not guaranteed. Reference images and reused
  stills help, and wide or back views are safer than close-ups.
- There is no lip-sync. Avoid shots of the singer singing to camera.
- Tempo can read as half or double on unusual songs. Check the BPM against Canon's and use `--bpm`.
- Section labels are measured from energy, so a quiet hook can be labelled a verse. Edit the
  plan if Canon hears it differently.

## References

- `references/visual-bible.md`: Canon Divine's look, concept patterns, what to avoid.
- `references/grok-imagine-prompting.md`: still and motion prompt formulas, loops,
  continuity, the xAI API helper.
- `references/edit-and-delivery.md`: every tool command and plan field, render and QA
  details, delivery specs, troubleshooting.
