# Grok Imagine prompting for Canon Divine

Prompts are in English. Talk to Canon about them in Slovak.

## The method: still first, then motion

1. **Make the still**, the start frame, with an image prompt. Pick the best of 2-4 images.
   That is where composition, person, place and light get decided, and stills are cheap.
2. **Animate the still** with a **motion-only** prompt. The image already says what is there.
   The motion prompt says only what moves and how the camera behaves.
3. Make **2 takes** per shot and keep the one with clean hands and faces and no text.

## Still prompt formula

```
[shot size + lens feel] of [one specific ordinary subject] [doing one small thing]
in [a real, specific place], [time of day + the real light source], [weather / texture],
[photographic qualities], [palette]
```

Example:

```
Medium shot on a 35mm lens of a woman in her thirties in a grey wool coat, waiting at
an empty tram stop, outskirts of a Central European city at dawn, light from a single
sodium street lamp mixing with blue daylight, thin fog, wet asphalt, handheld photograph,
natural film grain, slightly imperfect framing, muted colours, plain walls behind her
```

Rules:

- Be specific about ordinary things: a "grey wool coat", a "panel-block stairwell", a
  "fluorescent kitchen light".
- Name the light source: "a single bare bulb", "overcast window light".
- Ask for imperfection: "handheld", "natural grain", "slightly soft focus".
- Describe clean places positively ("plain concrete wall", "fog", "empty field") instead of
  writing "no text".
- Leave out "cinematic", "epic", "masterpiece", "ultra-detailed", "8K", "hyperrealistic". They
  pull toward the glossy AI look.
- No celebrity or artist names, no brand names, nothing written.
- Frame for the target: 9:16 for Shorts (subject in the centre third, headroom), 16:9 for
  videos and backgrounds.

## Motion prompt formula

```
[one subject action, slow], [one camera move], [ambient motion]. Sound: [the room's sound].
```

Examples:

```
She lifts her head slowly and looks down the empty street. The handheld camera drifts a
little closer. Fog moves past the lamp. Sound: distant traffic, a light wind.
```
```
Still water, a boat rocking gently. Slow push in, almost imperceptible. Mist drifts
across the surface. Sound: low wind, water lapping.
```

Rules:

- **One** action and **one** camera move per clip. Two actions make morphing.
- Prefer slow: "slowly", "gently", "barely". Fast action breaks realism and anatomy.
- Good camera moves: "handheld, slight sway", "slow push in", "drifts left", "static
  tripod, slight breathing". Avoid orbits, crane-ups, fly-throughs and dolly zooms.
- The "Sound:" cue helps the generator picture a real moment. The generated audio itself is
  always discarded by the renderer.
- Hands: keep them still, in pockets, out of frame, or doing big simple things (pressing a
  palm to glass). Avoid fingers doing fine work.
- Faces: three-quarter or profile, at a distance. Close-ups of talking or singing faces fail.

## Duration

Use each slot's `generate_seconds` from the plan (slot length + 1 s). The maximum is 15 s.
Long clips tend to drift, so for slots over 10 s it is often better to generate 6-8 s and
let the renderer fill the slot with `fill: slow` (slowed motion), `loop` or `pingpong`.

## Consistency across shots

- Reuse the best still as a **reference image** for the next stills (the built-in tool
  takes up to 14).
- Keep the wardrobe, the place and the light words identical in every prompt. Copy them.
- **Continuity:** start the next shot from the last frame of the previous one:
  `$LV frame clips/s02_pick.mp4 --at last --out stills/s03_still.png`.
- Wide shots, backs and silhouettes hold identity better than close-ups.

## Background loops

- Built-in generator: animate a nearly still scene (water, fog, smoke, leaves) with a very
  slow camera, then make it seamless:
  `$LV loop clips/C_take1.mp4 --out clips/C_loop.mp4` (crossfade), or
  `--method pingpong` for shots with almost no direction of motion.
- API, exact loop (paid, Canon approves first):
  `$IA video --image stills/C_still.png --loop --duration 10 --resolution 1080p --prompt "..." --out clips/C_loop.mp4 --yes`.
  The clip starts and ends on the same frame.
- Check a loop: `$LV qa clips/C_loop.mp4 --loop`. The seam check passes from SSIM 0.85, and good loops score 0.95 or more.

## Troubleshooting

| Problem | Fix |
|---|---|
| Letters or signs appear | Move the scene to a plainer place (fog, field, plain wall); remove anything that usually carries text (shops, buses, screens) |
| Face or hands melt | Slower action, wider shot, hands out of frame; take 2 or 3 |
| Too glossy or "AI" | Add "handheld photograph, natural grain, overcast light"; remove "cinematic" and adjectives about beauty |
| Character changes between shots | Same still as reference, identical wardrobe words, wider framing |
| The camera does too much | Write the move explicitly: "static camera, slight handheld breathing" |
| Nothing happens | One clear verb near the start: "She turns...", "The light goes out..." |

## xAI API helper (optional, paid)

`imagine_api.py` uses the xAI video API for what the built-in tool cannot do: native 1080p,
exact loops, keyframes, more reference images, and extending a clip. Every call costs money
on Canon's xAI account.

```bash
$IA estimate --duration 8 --count 14            # cost of 14 clips of 8 s (no key needed)
$IA video --image stills/s01_still.png --duration 8 --resolution 1080p --silent \
    --prompt "She lifts her head slowly... Sound: light wind." --out clips/s01_take1.mp4 --dry-run
```

- Without `--yes` it only prints the estimate and exits. Add `--yes` only after Canon has
  approved the amount.
- `--dry-run` prints the exact request (images shortened) and sends nothing.
- The default model is `grok-imagine-video-1.5`. `--model grok-imagine-video-1.5-lite` is
  cheaper. The classic `grok-imagine-video` model cannot do `--loop`, `--last-frame` or
  `--keyframe`.
- `--keyframe 4=stills/mid.png` pins an image at 4 s (up to 4 keyframes, inside the clip).
  `--ref img.png` (repeatable) adds reference images, named `<IMAGE_1>`, `<IMAGE_2>` in the
  prompt (up to 720p).
- `--aspect 9:16` applies only to text-to-video. With a start image, the image's shape wins.
- `extend --video clips/s04_take1.mp4 --duration 6 --prompt "..."` continues a clip made by
  this tool (720p, 2-10 s).
- xAI's download links expire, so the tool downloads the clip immediately. It writes
  `<clip>.mp4.json` next to it with the prompt, settings, request id and cost.
- If polling times out: `$IA status <request_id> --out clips/<name>.mp4`.
- List prices per generated second (estimates; check docs.x.ai before quoting Canon):
  grok-imagine-video $0.05, grok-imagine-video-1.5 $0.08, grok-imagine-video-1.5-lite $0.02.
