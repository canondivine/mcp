"""End-to-end tests for lucifer_video.py on synthetic media with known ground truth.

Run:  python3 -m pytest -q lucifer/tests            (about 4 minutes on 4 cores)
      LUCIFER_TESTS_QUICK=1 python3 -m pytest -q ...  (skips the 4K render)
Needs ffmpeg (+ffprobe) and numpy. LUCIFER_TEST_ALT_FFMPEG=/path/to/ffmpeg also runs the
toolkit against a second ffmpeg build (for example the static one `doctor --fix` installs).
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

import synth

TOOL = Path(__file__).resolve().parents[1] / "skills" / "video-creation" / "scripts" / "lucifer_video.py"
FFMPEG = shutil.which("ffmpeg")
QUICK = bool(os.environ.get("LUCIFER_TESTS_QUICK"))

pytestmark = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg is not installed")


def lv(*args, env=None, check=True, cwd=None):
    e = dict(os.environ)
    for k in ("LUCIFER_FFMPEG", "LUCIFER_FFPROBE", "LUCIFER_NO_NUMPY"):
        e.pop(k, None)
    e.update(env or {})
    p = subprocess.run([sys.executable, str(TOOL), *map(str, args)], capture_output=True, text=True, env=e, cwd=cwd)
    if check and p.returncode != 0:
        raise AssertionError(f"exit {p.returncode}: {' '.join(map(str, args))}\n{p.stdout}\n{p.stderr}")
    return p


def ff(*args):
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *map(str, args)], check=True)


def pcm(path, sr=48000, extra=()):
    raw = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), *extra, "-map", "0:a:0", "-ac", "1", "-ar", str(sr),
                          "-f", "f32le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, "<f4")


def packets(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
                          "stream=nb_read_packets", "-of", "csv=p=0", str(path)], capture_output=True, text=True).stdout
    return int(out.strip())


def cut_times(path, thr=0.12):  # real cuts score 0.22+, the noise floor is ~0.05
    err = subprocess.run([FFMPEG, "-hide_banner", "-nostats", "-i", str(path), "-an", "-vf",
                          f"select='gt(scene,{thr})',showinfo", "-f", "null", "-"], capture_output=True, text=True).stderr
    return [float(x) for x in re.findall(r"pts_time:([\d.]+)", err)]


# ---------------------------------------------------------------- fixtures

SONGS = {
    "song80": dict(bpm=80.0),
    "song86swing": dict(bpm=86.0, swing=0.62, pickup_beats=2, seed=11),
    "song114half": dict(bpm=114.0, form=[("intro", 4), ("verse", 4), ("hook", 8)], pickup_beats=0, halftime=True,
                        seed=5),
    "song432": dict(bpm=85 * 432 / 440, pickup_beats=0, seed=7),  # an 85 BPM master slowed to 432 Hz
}


@pytest.fixture(scope="session")
def work(tmp_path_factory):
    return tmp_path_factory.mktemp("lucifer")


@pytest.fixture(scope="session")
def songs(work):
    out = {}
    for name, kw in SONGS.items():
        path = work / f"{name}.wav"
        out[name] = (path, synth.make_song(path, **kw))
    return out


@pytest.fixture(scope="session")
def analyses(work, songs):
    res = {}
    for name, (path, _t) in songs.items():
        js = work / f"{name}.analysis.json"
        lv("analyze", path, "--out", js, "--png")
        res[name] = json.loads(js.read_text())
    return res


@pytest.fixture(scope="session")
def clips(work):
    kinds = ["testsrc2", "gradients", "mandelbrot"]
    h, v = work / "clips_h", work / "clips_v"
    h.mkdir()
    v.mkdir()
    for i in range(1, 8):
        synth.make_clip(h / f"s{i:02d}_take1.mp4", FFMPEG, 1280, 720, 24, 6.0, kinds[i % 3], hue=35 * i)
    for i in range(1, 7):
        synth.make_clip(v / f"s{i:02d}.mp4", FFMPEG, 720, 1280, 24, 6.0, kinds[i % 3], hue=50 * i)
    return h, v


@pytest.fixture(scope="session")
def hd_render(work, songs, analyses, clips):
    """Full-quality 1080p render of the half-time song, every slot filled."""
    plan = work / "plan_video.json"
    lv("plan", work / "song114half.analysis.json", "--mode", "video", "--hd", "--title", "Test", "--out", plan)
    lv("assign", plan, "--from-dir", clips[0])
    out = work / "video_hd.mp4"
    lv("render", plan, "--out", out, "--speed", "fast")
    return plan, out


# ---------------------------------------------------------------- toolchain

def test_doctor():
    p = lv("doctor")
    assert "status" in p.stdout and "OK" in p.stdout
    d = json.loads(lv("doctor", "--json").stdout)
    assert d["status"] == "OK" and d["encoder:libx264"] and d["numpy"]


def test_version_and_help():
    assert lv("--version").stdout.strip()
    assert "render" in lv("--help").stdout


# ---------------------------------------------------------------- analysis accuracy

@pytest.mark.parametrize("name", list(SONGS))
def test_analysis_matches_ground_truth(name, songs, analyses, work):
    _path, t = songs[name]
    r = analyses[name]
    assert abs(r["tempo"]["bpm"] / t["bpm"] - 1) < 0.001, r["tempo"]
    err = (r["first_downbeat"] - t["first_downbeat"]) % t["bar"]
    err = err - t["bar"] if err > t["bar"] / 2 else err
    assert abs(err) < 0.015, f"downbeat off by {err * 1000:.1f} ms"
    last = r["beats"][-1]
    k = round((last - t["first_downbeat"]) / t["beat"])
    assert abs(last - (t["first_downbeat"] + k * t["beat"])) < 0.015, "beat grid drifts by the end of the song"
    off = 1 if t["pickup"] else 0
    assert [s["bar_start"] for s in r["sections"]][1:] == [off + s["bar_start"] for s in t["sections"]][1:]
    assert [s["label"] for s in r["sections"]] == [s["label"] for s in t["sections"]]
    found = [a["t"] for a in r["accents"] if a["type"] == "hole"]
    for h in t["holes"]:
        assert any(abs(h - f) < 0.05 for f in found), f"bass hole at {h} not found ({found})"
    sw = r["short_window"]
    assert 15.0 <= sw["seconds"] <= 45.0
    hook_start = next(s["start"] for s in r["sections"] if s["label"] == "hook")
    assert abs((hook_start - sw["start"]) - 2 * r["bar_seconds"]) < 0.01, "Short should open 2 bars before the hook"
    assert (work / f"{name}.analysis.png").stat().st_size > 1000


def test_432_master_is_recognised(analyses):
    t = analyses["song432"]["tempo"]
    assert t["snapped_to"] == "432 Hz"
    assert any("432" in n for n in analyses["song432"]["notes"])


def test_bpm_and_downbeat_hints(work, songs):
    path, t = songs["song114half"]
    js = work / "hint.json"
    lv("analyze", path, "--bpm", "114", "--downbeat", f"{t['first_downbeat'] + 4 * t['bar']:.4f}", "--out", js)
    r = json.loads(js.read_text())
    assert r["tempo"]["bpm"] == 114.0
    assert abs(r["first_downbeat"] - t["first_downbeat"]) < 0.015
    assert r["downbeat_confidence"] == 1.0


def test_basic_mode_without_numpy(work, songs):
    path, t = songs["song80"]
    p = lv("analyze", path, env={"LUCIFER_NO_NUMPY": "1"}, check=False)
    assert p.returncode != 0 and "--bpm" in (p.stdout + p.stderr)
    js = work / "basic.json"
    lv("analyze", path, "--bpm", "80", "--downbeat", "0.75", "--out", js, env={"LUCIFER_NO_NUMPY": "1"})
    r = json.loads(js.read_text())
    assert r["first_downbeat"] == 0.75 and abs(r["bar_seconds"] - 3.0) < 1e-6
    assert all(s["bars"] >= 8 for s in r["sections"][:-1])
    assert "basic mode" in r["tool"]
    # the plan works from a basic analysis too
    lv("plan", js, "--mode", "video", "--hd", "--out", work / "basic_plan.json")


# ---------------------------------------------------------------- plans

def _bar_starts(an):
    return [b["start"] for b in an["bars"]]


@pytest.mark.parametrize("mode", ["video", "short", "background"])
def test_plan_is_contiguous_and_on_the_bar(mode, work, analyses):
    an = analyses["song80"]
    out = work / f"plan80_{mode}.json"
    lv("plan", work / "song80.analysis.json", "--mode", mode, "--hd", "--out", out)
    plan = json.loads(out.read_text())
    slots = plan["slots"]
    assert abs(slots[0]["start"] - plan["audio"]["start"]) < 1e-3
    assert abs(slots[-1]["end"] - plan["audio"]["end"]) < 1e-3
    for a, b in zip(slots, slots[1:]):
        assert abs(a["end"] - b["start"]) < 1e-3
        assert any(abs(b["start"] - x) < 1e-3 for x in _bar_starts(an)), f"{b['id']} does not start on a bar line"
    if mode == "short":
        assert (plan["canvas"]["width"], plan["canvas"]["height"]) == (1080, 1920)
        assert 15.0 <= plan["audio"]["end"] - plan["audio"]["start"] <= 45.0
    if mode == "background":
        assert all(s["fill"] == "loop" and s.get("scene") for s in slots)
        for s in slots[1:]:
            assert s["transition_in"]["type"] == "dissolve"
            assert s["transition_in"]["seconds"] <= 0.34 * s["seconds"]
    if mode == "video":
        assert all(s["generate_seconds"] <= 15 for s in slots)
        assert all(s["transition_in"]["type"] == "cut" for s in slots)


def test_shotlist_is_a_draft_for_canon(work, analyses):
    plan = work / "plan80_video.json"
    if not plan.exists():
        lv("plan", work / "song80.analysis.json", "--mode", "video", "--hd", "--out", plan)
    lv("shotlist", plan, "--out", work / "shots.md")
    md = (work / "shots.md").read_text()
    assert "DRAFT - waiting for Canon's approval" in md and "Nothing is published" in md
    for s in json.loads(plan.read_text())["slots"]:
        assert f"| {s['id']} |" in md


def test_assign_by_name_pick_and_in_order(work, analyses, clips):
    plan = work / "assign_plan.json"
    lv("plan", work / "song114half.analysis.json", "--mode", "video", "--hd", "--out", plan)
    d = work / "assign_clips"
    d.mkdir()
    shutil.copy(clips[0] / "s01_take1.mp4", d / "s01_take1.mp4")
    shutil.copy(clips[0] / "s02_take1.mp4", d / "s01_pick.mp4")
    lv("assign", plan, "--from-dir", d)
    slots = json.loads(plan.read_text())["slots"]
    assert Path(slots[0]["clip"]).name == "s01_pick.mp4"
    assert not slots[1]["clip"]
    e = work / "ordered"
    e.mkdir()
    for i, f in enumerate(sorted(clips[0].iterdir())):
        shutil.copy(f, e / f"grok_{i:02d}.mp4")
    lv("assign", plan, "--from-dir", e, "--in-order")
    slots = json.loads(plan.read_text())["slots"]
    assert all(s["clip"] for s in slots)
    assert Path(slots[0]["clip"]).name == "s01_pick.mp4"  # filled slots are kept
    assert Path(slots[1]["clip"]).name == "grok_00.mp4"


# ---------------------------------------------------------------- loops, frames, stills

@pytest.mark.parametrize("method", ["crossfade", "pingpong"])
def test_loop_seam_is_invisible(method, work, clips):
    out = work / f"loop_{method}.mp4"
    p = lv("loop", clips[0] / "s02_take1.mp4", "--method", method, "--out", out)
    ssim = float(re.search(r"seam SSIM ([\d.]+)", p.stdout).group(1))
    assert ssim >= 0.9, p.stdout


def test_frame_grabs(work, clips):
    for at in ("first", "last", "2.5"):
        out = work / f"frame_{at}.png"
        lv("frame", clips[0] / "s01_take1.mp4", "--at", at, "--out", out)
        assert out.stat().st_size > 1000


def test_stills_are_text_free_candidates(work, hd_render):
    out = work / "stills"
    lv("stills", hd_render[1], "--count", "4", "--out", out)
    assert len(list(out.glob("still_*.jpg"))) == 4
    assert len(list(out.glob("thumb_*_1280x720.jpg"))) == 4


# ---------------------------------------------------------------- renders + QA

def test_hd_render_is_exact(work, hd_render, songs):
    plan_path, out = hd_render
    plan = json.loads(plan_path.read_text())
    side = json.loads(Path(str(out) + ".render.json").read_text())
    total = plan["audio"]["end"] - plan["audio"]["start"]
    assert packets(out) == side["frames"] == round(total * 24)
    # every cut lands on its bar line (within one frame)
    cuts = cut_times(out)
    starts = [s["start"] for s in plan["slots"][1:]]
    assert len(cuts) == len(starts)
    for c, s in zip(cuts, starts):
        assert abs(c - s) <= 1 / 24 + 1e-3, (c, s)
    # the clips' own audio (a 1 kHz tone) never reaches the render
    song = songs["song114half"][0]
    a, b = pcm(song), pcm(out)

    def band(x):
        X = np.abs(np.fft.rfft(x[: 48000 * 20]))
        f = np.fft.rfftfreq(min(len(x), 48000 * 20), 1 / 48000)
        return float((X[(f > 990) & (f < 1010)] ** 2).sum())
    assert band(b) < 2.0 * band(a) + 1e-6
    meta = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags=comment", "-of", "csv=p=0",
                           str(out)], capture_output=True, text=True).stdout
    assert "AI" in meta


def test_qa_passes_good_render(work, hd_render):
    p = lv("qa", hd_render[1], check=False)
    assert p.returncode == 0, p.stdout
    rep = json.loads((work / "video_hd_qa.json").read_text())
    assert rep["result"] == "PASS"
    assert (work / "video_hd_contact.jpg").stat().st_size > 10000


def test_qa_catches_audio_offset_and_black_gap(work, hd_render):
    plan, good = hd_render
    late = work / "bad_offset.mp4"
    ff("-i", good, "-itsoffset", "0.12", "-i", good, "-map", "0:v", "-map", "1:a", "-c", "copy", "-t", "36", late)
    p = lv("qa", late, "--plan", plan, "--no-sheet", check=False)
    assert p.returncode == 1 and re.search(r"FAIL\]\s+audio is the master, in sync", p.stdout), p.stdout
    black = work / "bad_black.mp4"
    ff("-i", good, "-vf", "drawbox=x=0:y=0:w=iw:h=ih:color=black:t=fill:enable='between(t,10,11.5)'",
       "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "copy", black)
    p = lv("qa", black, "--plan", plan, "--no-sheet", check=False)
    assert p.returncode == 1 and re.search(r"FAIL\]\s+black gaps", p.stdout), p.stdout


def test_short_render_vertical(work, analyses, clips):
    plan = work / "plan_short.json"
    lv("plan", work / "song80.analysis.json", "--mode", "short", "--out", plan)
    lv("assign", plan, "--from-dir", clips[1])
    out = work / "short.mp4"
    lv("render", plan, "--out", out, "--preview")
    p = lv("qa", out, "--no-sheet", check=False)
    assert p.returncode == 0, p.stdout
    assert "720x1280" in p.stdout


def test_background_draft_with_missing_clips(work, analyses):
    plan = work / "plan_bg.json"
    lv("plan", work / "song114half.analysis.json", "--mode", "background", "--hd", "--out", plan)
    p = lv("render", plan, "--out", work / "bg.mp4", check=False)
    assert p.returncode != 0 and "allow-missing" in (p.stdout + p.stderr)
    lv("render", plan, "--out", work / "bg.mp4", "--preview", "--allow-missing")
    assert packets(work / "bg.mp4") == round(json.loads(plan.read_text())["audio"]["end"] * 24)


def test_dry_run_prints_the_command(work, hd_render):
    p = lv("render", hd_render[0], "--out", work / "dry.mp4", "--dry-run")
    # the final mux: Canon's master, AAC 384k, the AI note; and nothing is written
    for part in ("song114half.wav", "-c:a aac", "-b:a 384k", "comment=Visuals created with AI"):
        assert part in p.stdout, part
    assert not (work / "dry.mp4").exists()


@pytest.mark.skipif(QUICK, reason="LUCIFER_TESTS_QUICK")
def test_4k_render_with_bit_exact_master(work, clips):
    path = work / "mini.wav"
    synth.make_song(path, 114.0, form=[("intro", 2), ("verse", 2), ("hook", 4)], pickup_beats=0, halftime=True,
                    seed=9, tail_s=1.0)
    lv("analyze", path, "--bpm", "114", "--out", work / "mini.analysis.json")
    plan = work / "plan_mini4k.json"
    lv("plan", work / "mini.analysis.json", "--mode", "video", "--out", plan)
    lv("assign", plan, "--from-dir", clips[0])
    out = work / "mini4k.mov"
    lv("render", plan, "--out", out, "--audio", "pcm", "--speed", "fast")
    p = lv("qa", out, "--no-sheet", check=False)
    assert p.returncode == 0 and "3840x2160" in p.stdout and "pcm_s24le" in p.stdout, p.stdout

    def s32(f):
        return subprocess.run([FFMPEG, "-v", "error", "-i", str(f), "-map", "0:a:0", "-f", "s32le", "-acodec",
                               "pcm_s32le", "-"], capture_output=True, check=True).stdout
    assert s32(path) == s32(out), "the master must be carried bit for bit"


# ---------------------------------------------------------------- portability

def test_without_ffprobe(work, hd_render):
    p = lv("info", hd_render[1], env={"LUCIFER_FFPROBE": ""})
    info = json.loads(p.stdout)
    assert abs(info["duration"] - 36.18) < 0.1 and info["video"]["width"] == 1920
    p = lv("qa", hd_render[1], "--no-sheet", "--out", work / "qa_noprobe.json", env={"LUCIFER_FFPROBE": ""},
           check=False)
    assert p.returncode == 0, p.stdout


ALT = os.environ.get("LUCIFER_TEST_ALT_FFMPEG")


@pytest.mark.skipif(not ALT, reason="set LUCIFER_TEST_ALT_FFMPEG to test a second ffmpeg build")
def test_alternative_ffmpeg_build(work, hd_render):
    env = {"LUCIFER_FFMPEG": ALT}
    d = json.loads(lv("doctor", "--json", env=env).stdout)
    assert d["status"] == "OK" and d["ffmpeg"] == ALT
    out = work / "alt_preview.mp4"
    lv("render", hd_render[0], "--out", out, "--preview", "--cache", work / "alt_cache", env=env)
    p = lv("qa", out, "--no-sheet", "--out", work / "alt_qa.json", env=env, check=False)
    assert p.returncode == 0, p.stdout
