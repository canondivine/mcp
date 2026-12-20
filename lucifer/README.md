# Lucifer: video-creation skill for Canon Divine

A skill for **Lucifer**, Canon Divine's Grok Bot (xAI). It turns Canon's released songs into
music videos, YouTube Shorts and looping backgrounds: song analysis, concept and shot
list, Grok Imagine stills and clips, a bar-synced 4K / 9:16 render with the untouched master,
automated QA and thumbnails. **It never publishes and never makes music.** Every step
ends with Canon's approval.

```
lucifer/
  skills/video-creation/
    SKILL.md                         the skill: house rules, workflow, approval gates
    references/
      visual-bible.md                Canon's look: witnessed realism, concepts, what to avoid
      grok-imagine-prompting.md      still and motion prompt formulas, loops, xAI API helper
      edit-and-delivery.md           every command, plan fields, render, QA, delivery specs
    scripts/
      lucifer_video.py               analysis, plan, render, QA (Python + ffmpeg)
      imagine_api.py                 optional paid xAI API helper (1080p, exact loops, extend)
  tests/                             pytest suite with synthetic songs and clips
```

---

## Slovensky: rýchly štart

### 1. Daj skill Luciferovi

Napíš Luciferovi do chatu:

> Prečítaj si tento skill aj s jeho tromi podkladmi a ulož ho ako skill s názvom
> **video-creation**:
> https://raw.githubusercontent.com/canondivine/mcp/main/lucifer/skills/video-creation/SKILL.md
> Podklady sú v rovnakom priečinku v `references/` a nástroje v `scripts/`.
> Potom spusti jednorazové nastavenie zo sekcie „One-time setup“.

(Kým zmeny nie sú zlúčené do `main`, nahraď v odkaze `main` za `claude/sharp-cori-35kf7m`.)

Ak tvoja aplikácia Grok vie importovať priečinok so skillom, môžeš nahrať celý priečinok
`skills/video-creation/`.

### 2. Ako ho používať

Stačí Luciferovi napísať napríklad:

> Použi skill video-creation. Sprav Short k piesni „Pod kožou“, master je na Drive
> v priečinku Masters.

Lucifer potom:

1. zanalyzuje pieseň (tempo, takty, refrén, miesta, kde vypadne basa);
2. navrhne 2-3 nápady a zoznam záberov a **čaká na tvoj súhlas**;
3. vytvorí fotky a klipy v Grok Imagine a zostaví náhľad. **Ty vyberieš** zábery;
4. vyrenderuje finálne video, automaticky ho skontroluje a pošle ti ho s miniatúrami.
   **Nič nezverejní.** Na YouTube ho nahrá až po tvojom súhlase, najprv ako Private.

### 3. Pravidlá, ktoré má Lucifer napevno v skille

- nič nezverejňuje ani neplánuje (Instagram a TikTok sú pozastavené);
- používa iba tvoje hotové masterované skladby, nikdy si nevymýšľa vlastnú hudbu;
- v obraze nie je žiadny text, titulky ani „night drive“;
- tvoj zvuk: dark trip-hop / future dub, rituálne basy, ženský spev;
- obraz: realizmus, prirodzené svetlo, kamera z ruky, skutočné miesta a ľudia. Má to
  pôsobiť ako niečo, čo niekto naozaj videl, nie ako ukážka AI;
- platené volania xAI API len s tvojím súhlasom a so sumou vopred.

---

## English: quick start

### Install (on Lucifer's computer, or any Linux/macOS machine)

```bash
mkdir -p /workspace/canon-video/tools && cd /workspace/canon-video/tools
for f in lucifer_video.py imagine_api.py; do
  curl -fsSL -o "$f" "https://raw.githubusercontent.com/canondivine/mcp/main/lucifer/skills/video-creation/scripts/$f" ||
  curl -fsSL -o "$f" "https://raw.githubusercontent.com/canondivine/mcp/claude/sharp-cori-35kf7m/lucifer/skills/video-creation/scripts/$f"
done
python3 lucifer_video.py doctor --fix     # installs a static ffmpeg + numpy next to the script if needed
```

Requirements: Python 3.8+, and ffmpeg plus numpy (installed by `doctor --fix`). The API helper
uses only the standard library.

### A Short in seven commands

```bash
LV="python3 /workspace/canon-video/tools/lucifer_video.py"
$LV analyze master/song.wav --out analysis/song.analysis.json --png
$LV plan analysis/song.analysis.json --mode short --title "Pod kožou" --out plans/plan_short.json
$LV shotlist plans/plan_short.json --out plans/shotlist_short.md       # -> Canon's review
# ... generate stills and clips in Grok Imagine, save them as clips/s01_take1.mp4, ...
$LV assign plans/plan_short.json --from-dir clips/
$LV render plans/plan_short.json --preview --out renders/preview_short.mp4   # -> Canon picks
$LV render plans/plan_short.json --out renders/final_short.mp4
$LV qa renders/final_short.mp4 --plan plans/plan_short.json                  # must PASS
```

`--mode video` gives a full-length 4K music video, `--mode background` a 4K visualizer made of
looping scenes. See `skills/video-creation/SKILL.md` for the whole workflow.

### Optional: xAI API (paid)

```bash
export XAI_API_KEY=...          # on Lucifer: store it in the Vault, never in a file
python3 imagine_api.py estimate --duration 8 --count 14
python3 imagine_api.py video --image stills/C.png --loop --duration 10 --resolution 1080p \
    --prompt "Slow push in. Mist drifts across the water. Sound: low wind." --out clips/C_loop.mp4 --yes
```

Without `--yes` it only prints the cost and sends nothing.

## What has been verified

On synthetic songs with known answers (80, 86 swing, 114 half-time and a 432 Hz-tuned master),
plus a random sweep of 34 songs (76-118 BPM, swing, pickups, half-time):

- tempo is exact (within 0.1 %), downbeat within ±2 ms, section boundaries and labels correct,
  bass drop-outs found;
- every cut lands on its bar line (within one frame), and the audio is the master: bit-exact
  in PCM, within 0.1 LU in AAC, 0 ms offset;
- loops are seamless (seam SSIM 0.97-0.998), Shorts open 2 bars before the hook;
- QA catches a 0.12 s audio offset and black gaps;
- the API helper sends nothing without `--yes`, never prints the key, and handles failures
  (checked against a local mock server, no network).

## Running the tests

```bash
pip install pytest numpy
python3 -m pytest -q lucifer/tests                        # about 5 minutes, ffmpeg needed
LUCIFER_TESTS_QUICK=1 python3 -m pytest -q lucifer/tests  # skips the 4K render
LUCIFER_TEST_ALT_FFMPEG=/path/to/other/ffmpeg python3 -m pytest -q lucifer/tests   # a second ffmpeg build
```

## Sources

- Grok skills: https://grok.com/news/grok-skills, https://docs.grok.com/grok-bot/skills-routines-and-automations
- xAI video generation API: https://docs.x.ai (video generation)
- YouTube altered or synthetic content disclosure: https://support.google.com/youtube/answer/14328491
