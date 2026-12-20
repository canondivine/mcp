#!/usr/bin/env python3
"""
lucifer_video.py - Canon Divine's video toolkit for Lucifer (Grok Bot).

Turns Grok Imagine clips plus one of Canon's master tracks into a finished,
bar-synced video. Runs on Lucifer's cloud computer, or anywhere with
Python 3.8+ and ffmpeg (`doctor --fix` installs both helpers if missing).

  doctor    check the toolchain; --fix installs a static ffmpeg + numpy next to this script
  analyze   song -> tempo, bar grid, sections, hook, bass drop-outs   (analysis.json, --png map)
  plan      analysis -> bar-aligned edit plan: background | video | short
  shotlist  plan -> Markdown shot list + generation budget, for Canon's review
  assign    put clips into plan slots (slot id, scene letter, or a folder of named takes)
  loop      clip -> seamless loop (crossfade or ping-pong)
  frame     grab the first / last / any frame of a clip (continuity, loops, thumbnails)
  render    plan + clips + song -> video (4K 16:9 or 1080x1920 9:16), or a quick --preview
  qa        automated checks + contact sheet for the visual review
  stills    sharpest frames for thumbnails and covers
  info      what ffmpeg sees in a file

House rules built in:
  * Canon's master is never altered on full-length renders: it is muxed as-is
    (AAC 384 kbps, or bit-exact PCM in .mov with --audio pcm). Shorts get only
    a short fade at the cut points.
  * Audio that Grok generates inside clips is always discarded.
  * Nothing here uploads, posts or publishes anything.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

VERSION = "1.0.0"
ARTIST = "Canon Divine"
AI_NOTE = "Visuals created with AI (Grok Imagine). Music: Canon Divine."

HERE = Path(__file__).resolve().parent
# Durable private libraries (Grok Bot keeps /workspace, not system installs).
PYLIB = HERE / "pylib" / f"py{sys.version_info[0]}{sys.version_info[1]}"
if PYLIB.is_dir() and str(PYLIB) not in sys.path:
    sys.path.insert(0, str(PYLIB))

# ---- analysis constants
SR = 22050
HOP = 512
NFFT = 2048
# Onset-envelope frame i is reported at i*HOP/SR + ONSET_LAG_S. Log (dB) spectral flux
# peaks when a hit is about 1.25 hops inside the Hann window's leading edge;
# calibrated on click-free synthetic drums at 80-114 BPM (see tests/synth.py).
ONSET_LAG_S = (NFFT - 1.25 * HOP) / SR

# Section label -> scene letter for live backgrounds (outro bookends the intro).
SCENE_BY_LABEL = {"intro": "A", "verse": "B", "build": "E", "hook": "C", "break": "D", "outro": "A"}
# Target shot length (s) per section for music videos; converted to 1/2/4/8 bars by tempo.
SHOT_TARGET_S = {"intro": 10.0, "verse": 5.5, "build": 3.0, "hook": 3.0, "break": 9.0, "outro": 10.0}
SHORT_SHOT_TARGET_S = 4.5

GRADES = {
    "none": "",
    # warm inside, dark around: warm highlights, faintly cool shadows, soft vignette
    "witnessed": "eq=contrast=1.04:saturation=0.90:gamma=0.98,"
                 "colorbalance=rs=-0.01:bs=0.03:rh=0.04:bh=-0.03,vignette=angle=0.35",
    # deeper night, amber practicals
    "amber-night": "eq=contrast=1.06:saturation=0.85:gamma=0.95,"
                   "colorbalance=rs=-0.02:bs=0.05:rm=0.03:bm=-0.02:rh=0.06:bh=-0.05,vignette=angle=0.45",
    # dawn / blue hour
    "blue-hour": "eq=contrast=1.02:saturation=0.88,"
                 "colorbalance=rs=-0.02:bs=0.04:rm=-0.01:bm=0.03:rh=0.02,vignette=angle=0.3",
}

# Grok Imagine API list prices, USD per generated second (check docs.x.ai before quoting).
API_PRICE_PER_S = {"grok-imagine-video": 0.05, "grok-imagine-video-1.5": 0.08, "grok-imagine-video-1.5-lite": 0.02}


# ============================================================================ utilities

def die(msg: str, code: int = 2):
    print(f"ERROR: {msg}", file=sys.stderr, flush=True)
    sys.exit(code)


def warn(msg: str):
    print(f"WARN: {msg}", file=sys.stderr, flush=True)


def say(msg: str = ""):
    print(msg, flush=True)


def fmt_t(t: float) -> str:
    t = max(0.0, float(t))
    m, s = divmod(t, 60)
    return f"{int(m)}:{s:06.3f}"


def write_json(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    tmp = str(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def read_json(path):
    if not os.path.exists(path):
        die(f"file not found: {path}")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def have_numpy() -> bool:
    if os.environ.get("LUCIFER_NO_NUMPY"):
        return False
    try:
        import numpy  # noqa: F401
        return True
    except Exception:
        return False


class Tools:
    ffmpeg = None
    ffprobe = None
    version = ""
    filters = None
    encoders = None


T = Tools()


def find_tools(require: bool = True) -> Tools:
    if T.ffmpeg:
        return T
    ff = os.environ.get("LUCIFER_FFMPEG") or shutil.which("ffmpeg")
    if not ff:
        try:
            import imageio_ffmpeg  # type: ignore
            ff = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            ff = None
    if not ff:
        if require:
            die("ffmpeg not found. Run:  python3 lucifer_video.py doctor --fix")
        return T
    T.ffmpeg = ff
    fp = os.environ.get("LUCIFER_FFPROBE")
    if fp is None:
        fp = shutil.which("ffprobe")
        if fp and os.environ.get("LUCIFER_FFMPEG"):
            fp = None  # keep ffmpeg/ffprobe from the same build
    T.ffprobe = fp or None
    out = subprocess.run([ff, "-hide_banner", "-version"], capture_output=True, text=True).stdout
    m = re.search(r"ffmpeg version (\S+)", out)
    T.version = m.group(1) if m else "?"
    return T


def _ff_list(kind: str) -> set:
    find_tools()
    out = subprocess.run([T.ffmpeg, "-hide_banner", f"-{kind}"], capture_output=True, text=True).stdout
    names = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and re.match(r"^[A-Z.|]{2,}$", parts[0]):
            names.add(parts[1])
    return names


def has_filter(name: str) -> bool:
    if T.filters is None:
        T.filters = _ff_list("filters")
    return name in T.filters


def has_encoder(name: str) -> bool:
    if T.encoders is None:
        T.encoders = _ff_list("encoders")
    return name in T.encoders


def _cmdline(cmd) -> str:
    return " ".join(shlex.quote(str(c)) for c in cmd)


def run(cmd, check=True, binary=False):
    if os.environ.get("LUCIFER_DEBUG"):
        print("+ " + _cmdline(cmd), file=sys.stderr)
    p = subprocess.run([str(c) for c in cmd], capture_output=True, text=not binary)
    if check and p.returncode != 0:
        err = p.stderr if not binary else p.stderr.decode("utf-8", "replace")
        die(f"command failed (exit {p.returncode}):\n  {_cmdline(cmd)[:800]}\n{(err or '')[-2500:]}")
    return p


def run_progress(cmd, total_s: float, label: str):
    """Run ffmpeg, printing progress every ~10% (renders can take many minutes)."""
    cmd = [str(c) for c in cmd]
    cmd = cmd[:1] + ["-progress", "pipe:1", "-nostats"] + cmd[1:]
    if os.environ.get("LUCIFER_DEBUG"):
        print("+ " + _cmdline(cmd), file=sys.stderr)
    t_start = time.time()
    with tempfile.TemporaryFile() as errf:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errf, text=True)
        last = -100.0
        for line in p.stdout:
            if line.startswith(("out_time_us=", "out_time_ms=")):
                try:
                    us = int(line.split("=", 1)[1])
                except ValueError:
                    continue
                pct = min(100.0, 100.0 * us / 1e6 / max(total_s, 1e-6))
                if pct - last >= 10.0:
                    el = time.time() - t_start
                    eta = el / max(pct, 0.5) * (100.0 - pct)
                    say(f"  {label} {pct:5.1f}%   elapsed {el:5.0f}s   eta {eta:5.0f}s")
                    last = pct
        rc = p.wait()
        errf.seek(0)
        err = errf.read().decode("utf-8", "replace")
    if rc != 0:
        die(f"{label} failed (exit {rc}):\n  {_cmdline(cmd)[:800]}\n{err[-3000:]}")
    return time.time() - t_start


def ffbase(loglevel="error"):
    find_tools()
    return [T.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", loglevel, "-y"]


def _rate(r) -> float:
    if not r or r in ("0/0", "N/A"):
        return 0.0
    try:
        if "/" in str(r):
            a, b = str(r).split("/", 1)
            return float(a) / float(b) if float(b) else 0.0
        return float(r)
    except ValueError:
        return 0.0


def _num(v):
    try:
        return None if v in (None, "N/A", "") else float(v)
    except (TypeError, ValueError):
        return None


def probe(path) -> dict:
    """Duration and stream facts. Uses ffprobe when present, else parses `ffmpeg -i`."""
    path = str(path)
    if not os.path.exists(path):
        die(f"file not found: {path}")
    find_tools()
    if T.ffprobe:
        p = run([T.ffprobe, "-v", "error", "-show_entries",
                 "format=duration:stream=codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,"
                 "sample_rate,channels,pix_fmt,nb_frames,duration:stream_disposition=attached_pic",
                 "-of", "json", path])
        j = json.loads(p.stdout or "{}")
        v = a = None
        for s in j.get("streams", []):
            if s.get("codec_type") == "video" and v is None and not (s.get("disposition") or {}).get("attached_pic"):
                nbf = str(s.get("nb_frames") or "")
                v = {"codec": s.get("codec_name"), "width": int(s.get("width") or 0),
                     "height": int(s.get("height") or 0),
                     "fps": _rate(s.get("avg_frame_rate")) or _rate(s.get("r_frame_rate")),
                     "pix_fmt": s.get("pix_fmt"), "duration": _num(s.get("duration")),
                     "frames": int(nbf) if nbf.isdigit() else None}
            elif s.get("codec_type") == "audio" and a is None:
                a = {"codec": s.get("codec_name"), "sample_rate": int(s.get("sample_rate") or 0),
                     "channels": int(s.get("channels") or 0), "duration": _num(s.get("duration"))}
        dur = _num(j.get("format", {}).get("duration")) or (v or {}).get("duration") or (a or {}).get("duration") or 0.0
        return {"path": path, "duration": float(dur), "video": v, "audio": a}
    # fallback: parse `ffmpeg -i` (static builds ship without ffprobe)
    err = subprocess.run([T.ffmpeg, "-hide_banner", "-nostdin", "-i", path], capture_output=True, text=True).stderr
    dur = 0.0
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", err)
    if m:
        dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    v = a = None
    for line in err.splitlines():
        if "Stream #" not in line:
            continue
        if " Video:" in line and v is None and "attached pic" not in line:
            mm = re.search(r"Video:\s*(\w+).*?\b(\d{2,5})x(\d{2,5})\b", line)
            fm = re.search(r"([\d.]+)\s*fps", line) or re.search(r"([\d.]+)\s*tbr", line)
            pm = re.search(r"Video:\s*\w+[^,]*,\s*([a-z0-9_]+)", line)
            if mm:
                v = {"codec": mm.group(1), "width": int(mm.group(2)), "height": int(mm.group(3)),
                     "fps": float(fm.group(1)) if fm else 0.0, "pix_fmt": pm.group(1) if pm else None,
                     "duration": None, "frames": None}
        elif " Audio:" in line and a is None:
            mm = re.search(r"Audio:\s*(\w+)[^,]*,\s*(\d+)\s*Hz,\s*([^,]+)", line)
            if mm:
                lay = mm.group(3).strip()
                ch = {"mono": 1, "stereo": 2, "2.1": 3, "quad": 4, "5.1": 6, "5.1(side)": 6, "7.1": 8}.get(lay)
                if ch is None:
                    cm = re.search(r"(\d+)\s*channels", lay)
                    ch = int(cm.group(1)) if cm else 2
                a = {"codec": mm.group(1), "sample_rate": int(mm.group(2)), "channels": ch, "duration": None}
    return {"path": path, "duration": dur, "video": v, "audio": a}


def video_duration(info: dict) -> float:
    v = info.get("video") or {}
    if v.get("duration"):
        return float(v["duration"])
    if v.get("frames") and v.get("fps"):
        return v["frames"] / v["fps"]
    return float(info.get("duration") or 0.0)


def count_frames(path):
    p = run([T.ffmpeg, "-hide_banner", "-nostdin", "-i", str(path), "-map", "0:v:0", "-c", "copy",
             "-f", "null", "-"], check=False)
    m = re.findall(r"frame=\s*(\d+)", p.stderr or "")
    return int(m[-1]) if m else None


def ebur128(path, start=None, dur=None) -> dict:
    """Integrated loudness / LRA / true peak via ffmpeg's ebur128 filter."""
    find_tools()
    cmd = [T.ffmpeg, "-hide_banner", "-nostdin", "-nostats"]
    if start:
        cmd += ["-ss", f"{start:.6f}"]
    if dur:
        cmd += ["-t", f"{dur:.6f}"]
    cmd += ["-i", str(path), "-map", "0:a:0", "-af", "ebur128=peak=true", "-f", "null", "-"]
    txt = subprocess.run(cmd, capture_output=True, text=True).stderr
    out = {}
    for key, rx in (("integrated_lufs", r"I:\s+(-?[\d.]+|-inf)\s+LUFS"),
                    ("lra_lu", r"LRA:\s+(-?[\d.]+)\s+LU"),
                    ("true_peak_dbtp", r"Peak:\s+(-?[\d.]+|-inf)\s+dBFS")):
        ms = re.findall(rx, txt)
        if ms:
            out[key] = float("-inf") if ms[-1] == "-inf" else float(ms[-1])
    return out


def decode_mono(path, sr=SR, start=None, dur=None):
    import numpy as np
    cmd = ffbase()
    if start:
        cmd += ["-ss", f"{start:.6f}"]
    if dur:
        cmd += ["-t", f"{dur:.6f}"]
    cmd += ["-i", str(path), "-map", "0:a:0", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    return np.frombuffer(run(cmd, binary=True).stdout, dtype=np.float32).copy()


def file_sig(path) -> str:
    st = os.stat(path)
    return f"{os.path.abspath(path)}|{st.st_size}|{int(st.st_mtime)}"


def sha(obj) -> str:
    return hashlib.sha1(json.dumps(obj, sort_keys=True).encode()).hexdigest()[:16]


# ============================================================================ doctor

def _pip(args) -> tuple:
    p = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check"] + args,
                       capture_output=True, text=True)
    return p.returncode == 0, (p.stderr or p.stdout)[-600:]


def install_private(pkgs) -> bool:
    """Install into ./pylib/pyXY next to this script: survives on Grok Bot's durable /workspace."""
    PYLIB.mkdir(parents=True, exist_ok=True)
    ok, msg = _pip(["--target", str(PYLIB), "--upgrade"] + pkgs)
    if not ok:
        ok, _ = _pip(["--user"] + pkgs)
        if not ok:
            ok, _ = _pip(["--user", "--break-system-packages"] + pkgs)
        if not ok:
            warn(f"pip install {' '.join(pkgs)} failed: {msg.strip()[-300:]}")
            return False
        import site
        us = site.getusersitepackages()
        if us not in sys.path:
            sys.path.insert(0, us)
    elif str(PYLIB) not in sys.path:
        sys.path.insert(0, str(PYLIB))
    importlib.invalidate_caches()
    return True


def cmd_doctor(a):
    find_tools(require=False)
    if a.fix:
        need = []
        if not T.ffmpeg:
            need.append("imageio-ffmpeg")
        if not have_numpy():
            need.append("numpy")
        if need:
            say(f"installing {', '.join(need)} into {PYLIB} ...")
            install_private(need)
            find_tools(require=False)
    rep = {"tool_version": VERSION, "python": sys.version.split()[0], "script_dir": str(HERE),
           "ffmpeg": T.ffmpeg, "ffmpeg_version": T.version or None,
           "ffprobe": T.ffprobe or "(none - built-in fallback parser is used)"}
    ok = bool(T.ffmpeg)
    if T.ffmpeg:
        for enc in ("libx264", "aac", "pcm_s24le"):
            rep[f"encoder:{enc}"] = has_encoder(enc)
        for flt in ("xfade", "ebur128", "blackdetect", "freezedetect", "tpad", "tile", "framerate", "noise",
                    "unsharp", "colorbalance", "vignette", "showwavespic"):
            rep[f"filter:{flt}"] = has_filter(flt)
        ok = ok and rep["encoder:libx264"] and rep["encoder:aac"] and rep["filter:xfade"] and rep["filter:tpad"]
    rep["numpy"] = have_numpy()
    if ok and rep["numpy"]:
        rep["status"] = "OK"
    elif ok:
        rep["status"] = "OK without numpy (analyze needs --bpm; run doctor --fix)"
    else:
        rep["status"] = "BROKEN - run: python3 lucifer_video.py doctor --fix"
    if a.json:
        print(json.dumps(rep, indent=2))
    else:
        for k, v in rep.items():
            say(f"  {k:24s} {v}")
    sys.exit(0 if ok else 1)


# ============================================================================ analysis

def _mel_bank(n_mels, fmin, fmax, freqs):
    import numpy as np

    def hz2mel(f):
        return 2595.0 * np.log10(1.0 + np.asarray(f) / 700.0)

    pts = 700.0 * (10 ** (np.linspace(hz2mel(fmin), hz2mel(fmax), n_mels + 2) / 2595.0) - 1.0)
    W = np.zeros((n_mels, len(freqs)))
    for m in range(n_mels):
        lo_, c, hi_ = pts[m], pts[m + 1], pts[m + 2]
        up = (freqs - lo_) / max(c - lo_, 1e-9)
        down = (hi_ - freqs) / max(hi_ - c, 1e-9)
        W[m] = np.maximum(0.0, np.minimum(up, down))
        if W[m].sum() == 0:  # narrower than one FFT bin: take the nearest bin
            W[m, int(np.argmin(np.abs(freqs - c)))] = 1.0
        W[m] /= W[m].sum()
    return W


def _frame_features(x):
    """Spectral-flux onsets, band energies and coarse spectral shape, frame by frame."""
    import numpy as np
    if len(x) < NFFT:
        x = np.pad(x, (0, NFFT - len(x)))
    n = 1 + (len(x) - NFFT) // HOP
    win = np.hanning(NFFT).astype(np.float32)
    freqs = np.fft.rfftfreq(NFFT, 1.0 / SR)
    low = freqs <= 150.0
    high = freqs >= 4000.0
    b_lo, b_hi = int(np.searchsorted(freqs, 40.0)), int(np.searchsorted(freqs, 4000.0))
    edges = np.unique(np.round(np.geomspace(b_lo, b_hi, 33)).astype(int))
    melW = _mel_bank(64, 30.0, 10000.0, freqs)
    mc = (melW * freqs[None, :]).sum(1)  # band centres (Hz)
    groups = [mc < 200.0, (mc >= 200.0) & (mc < 2000.0), mc >= 2000.0]  # bass / body / air
    bflux = np.zeros((n, 3), np.float32)
    flux = np.zeros(n, np.float32)
    lflux = np.zeros(n, np.float32)
    e_all = np.zeros(n, np.float64)
    e_low = np.zeros(n, np.float64)
    e_high = np.zeros(n, np.float64)
    bands = np.zeros((n, len(edges) - 1), np.float32)
    prev = prevl = None
    base = np.arange(NFFT)
    CH = 1024
    for s in range(0, n, CH):
        e = min(n, s + CH)
        idx = base[None, :] + HOP * np.arange(s, e)[:, None]
        S = np.abs(np.fft.rfft(x[idx] * win, axis=1)).astype(np.float32)
        Pw = S.astype(np.float64) ** 2
        e_all[s:e] = Pw.sum(1)
        e_low[s:e] = Pw[:, low].sum(1)
        e_high[s:e] = Pw[:, high].sum(1)
        bands[s:e] = np.log10(np.add.reduceat(Pw[:, edges[0]:edges[-1]], edges[:-1] - edges[0], axis=1) + 1e-10)
        # onset strength on a mel scale (as librosa does): hi-hats must not drown the kick and snare
        M = 10.0 * np.log10(Pw @ melW.T + 1e-10)
        first = M[:1] if prev is None else prev[None, :]
        D = np.maximum(np.diff(np.vstack([first, M]), axis=0), 0)
        flux[s:e] = D.mean(1)
        for gi, gm in enumerate(groups):
            bflux[s:e, gi] = D[:, gm].mean(1)
        prev = M[-1]
        Ll = np.log1p(100.0 * S[:, low])
        firstl = Ll[:1] if prevl is None else prevl[None, :]
        lflux[s:e] = np.maximum(np.diff(np.vstack([firstl, Ll]), axis=0), 0).sum(1)
        prevl = Ll[-1]
    return {"n": n, "flux": flux, "bflux": bflux, "lflux": lflux, "e_all": e_all, "e_low": e_low, "e_high": e_high,
            "bands": bands}


def _onset(flux, fr):
    import numpy as np
    w = max(1, int(round(0.4 * fr)))
    m = np.convolve(flux, np.ones(w) / w, mode="same")
    o = np.maximum(flux - m, 0)
    sd = float(o.std()) or 1.0
    return o / sd


def _tempo(envs, fr, bpm_min, bpm_max, hint=None):
    """Tempo from the autocorrelation of each band's onsets, summed. Hats alone fit 2/3 of the
    tempo as well as the tempo (both are multiples of an eighth note); the bass band does not."""
    import numpy as np
    n = len(envs[0])
    xs = np.arange(n)
    bpms = np.arange(hint * 0.97, hint * 1.03, 0.01) if hint else np.arange(bpm_min, bpm_max + 1e-9, 0.05)
    lags = 60.0 * fr / bpms
    score = np.zeros_like(bpms)
    for o in envs:
        oc = o - o.mean()
        if not oc.any():
            continue
        F = np.fft.rfft(oc, 2 * n)
        ac = np.fft.irfft(F * np.conj(F))[:n]
        ac = ac / (ac[0] + 1e-9)
        for k, w in ((1, 1.0), (2, 0.5), (3, 0.33), (4, 0.25)):
            score += w * np.interp(k * lags, xs, ac, right=0.0)
    score = np.maximum(score, 0)
    prior = np.ones_like(bpms) if hint else np.exp(-0.5 * (np.log2(bpms / 95.0) / 0.9) ** 2)
    total = score * prior
    if total.max() <= 0:
        return (hint or 90.0), 0.0, []
    peaks = [j for j in range(1, len(total) - 1) if total[j] >= total[j - 1] and total[j] >= total[j + 1]
             and total[j] > 0.25 * total.max()]
    peaks.sort(key=lambda j: -total[j])
    cands = []
    for j in peaks:
        b = float(bpms[j])
        if all(abs(b / c["bpm"] - 1) > 0.02 for c in cands):
            cands.append({"bpm": round(b, 2), "score": round(float(total[j] / total.max()), 3)})
        if len(cands) >= 5:
            break
    best = cands[0]["bpm"] if cands else float(bpms[int(np.argmax(total))])
    conf = round(1.0 - (cands[1]["score"] if len(cands) > 1 else 0.0), 3)
    return best, conf, cands


def _grid_phase(os_, P):
    """Best phase (frames) of a grid with period P, and its mean onset strength."""
    import numpy as np
    n = len(os_)
    K = max(4, int((n - 1) / P) - 1)
    phases = np.arange(0, P, 0.1)
    pos = phases[:, None] + P * np.arange(K)[None, :]
    vals = np.interp(pos.ravel(), np.arange(n), os_).reshape(pos.shape).mean(1)
    j = int(np.argmax(vals))
    return float(phases[j]), float(vals[j])


def _fit_grid(o, fr, bpm, given=None):
    """One constant-tempo grid for the whole song.

    The period comes from the autocorrelation peaks at 1..64 beats (least squares), which is
    immune to different onset latencies of different instruments; the phase comes from
    maximising the onset strength on the grid. Songs made in a DAW sit on a round tempo
    (or on a round tempo slowed to 432 Hz), so the period snaps to one when that fits as well."""
    import numpy as np
    n = len(o)
    P = 60.0 * fr / bpm
    g1 = np.exp(-0.5 * (np.arange(-3, 4) / 1.0) ** 2)
    oc = np.convolve(o, g1 / g1.sum(), mode="same")  # smooth peaks interpolate better
    oc = oc - oc.mean()
    Fq = np.fft.rfft(oc, 2 * n)
    ac = np.fft.irfft(Fq * np.conj(Fq))[:n]
    for kmax in (4, 16, 64):
        num = den = 0.0
        for k in range(1, kmax + 1):
            L0 = k * P
            if L0 > 0.6 * n:
                break
            lo_, hi_ = max(1, int(L0 - 0.25 * P)), min(n - 2, int(L0 + 0.25 * P) + 1)
            i = lo_ + int(np.argmax(ac[lo_:hi_ + 1]))
            if i <= lo_ or i >= hi_ or ac[i] <= 0:
                continue
            y0, y1, y2 = ac[i - 1], ac[i], ac[i + 1]
            c = y0 - 2 * y1 + y2
            pk = i + (0.5 * (y0 - y2) / c if c < 0 else 0.0)
            num += y1 * k * pk
            den += y1 * k * k
        if den > 0:
            P = num / den
    g = np.exp(-0.5 * (np.arange(-4, 5) / 1.5) ** 2)
    os_ = np.convolve(o, g / g.sum(), mode="same")
    ph, sc = _grid_phase(os_, P)
    b = 60.0 * fr / P
    nbeats = n / P
    cands = [("given", float(given))] if given else []
    if nbeats >= 48:  # a short excerpt cannot tell 90.0 from 90.3 BPM
        cands += [("integer", float(round(b))), ("half", round(b * 2) / 2.0)]
    if nbeats >= 96:
        cands.append(("432 Hz", round(b * 440.0 / 432.0) * 432.0 / 440.0))
    snapped, best = None, None
    for label, c in cands:
        if abs(c / b - 1.0) > 0.002 or (best and abs(c - best[1]) < 1e-6):
            continue
        ph_c, sc_c = _grid_phase(os_, 60.0 * fr / c)
        if sc_c >= 0.99 * sc and (best is None or sc_c > best[3] + 1e-3 * sc):
            best = (label, c, ph_c, sc_c)
    if best:
        snapped, P, ph, sc = best[0], 60.0 * fr / best[1], best[2], best[3]
    xs = np.arange(n)
    K = max(4, int((n - 1) / P) - 1)
    # drift: best local offset per 16-beat window, judged only where the rhythm is strong
    offs, strengths = [], []
    for w0 in range(0, max(0, K - 16), 8):
        kk = np.arange(w0, w0 + 16)
        cands = np.arange(-P / 4, P / 4 + 1e-9, 0.25)
        pos = ph + P * kk[None, :] + cands[:, None]
        v = np.interp(pos.ravel(), xs, os_).reshape(pos.shape).mean(1)
        strengths.append(float(v.max()))
        offs.append(float(cands[int(np.argmax(v))]) / fr * 1000.0)
    drift = 0.0
    if strengths:
        thr = float(np.median(strengths))
        rel = [abs(off) for off, st in zip(offs, strengths) if st >= thr]
        drift = max(rel) if rel else 0.0
    return P, ph, sc, drift, snapped


def _segment_sections(Fm, floors, first_full):
    """Section boundaries from bar features. Each feature is scaled by its typical bar-to-bar
    change, so a 1.5 dB verse->chorus step counts as much as it sounds, and a 20 dB break
    does not hide it."""
    import numpy as np
    nb = len(Fm)
    if nb < 8:
        return []
    # 3-bar median: drops one-bar events (a crash on the "1", a fill, a bass hole) but keeps steps
    Fp = np.vstack([Fm[:1], Fm, Fm[-1:]])
    Fm = np.median(np.stack([Fp[:-2], Fp[1:-1], Fp[2:]]), axis=0)
    scale = np.maximum(np.median(np.abs(np.diff(Fm, axis=0)), axis=0), floors)
    Z = (Fm - np.median(Fm, 0)) / scale
    Z[:, 4:] *= 0.5  # timbre counts, but less than loudness and rhythm

    def novelty(a, b, w=4):
        nov = np.zeros(b - a)
        for j in range(a + 1, b):
            L_, R_ = Z[max(a, j - w):j], Z[j:min(b, j + w)]
            nov[j - a] = float(np.linalg.norm(np.median(L_, 0) - np.median(R_, 0))) * math.sqrt(min(len(L_), len(R_)) / w)
        return nov

    def peaks(nov):
        m, out = len(nov), []
        for j in range(1, m):
            if nov[j] < 4.0 or nov[j] < nov[max(1, j - 2):min(m, j + 3)].max():
                continue
            left, right = nov[max(1, j - 4):j], nov[j + 1:min(m, j + 5)]
            drop = max(nov[j] - (left.min() if len(left) else nov[j]), nov[j] - (right.min() if len(right) else nov[j]))
            if drop >= 0.4 * nov[j]:  # a real peak falls away on at least one side
                out.append(j)
        return sorted(out, key=lambda j: -nov[j])

    def snap(j):  # +-1 bar onto the 4-bar phrase grid
        r = (j - first_full) % 4
        return j - 1 if r == 1 else (j + 1 if r == 3 else j)

    chosen = []
    for j in peaks(novelty(0, nb)):
        jj = snap(j)
        if 2 <= jj <= nb - 2 and all(abs(jj - c) >= 4 for c in chosen):
            chosen.append(jj)
    # A big change (intro -> verse) can hide a smaller one a few bars later (verse -> chorus):
    # look again inside every long section, with windows that stay inside it.
    added = True
    while added:
        added = False
        edges = [0] + sorted(chosen) + [nb]
        for a, b in zip(edges[:-1], edges[1:]):
            if b - a < 8:
                continue
            for j in peaks(novelty(a, b)):
                jj = snap(a + j)
                if a + 4 <= jj <= b - 4 and 2 <= jj <= nb - 2:
                    chosen.append(jj)
                    added = True
                    break
            if added:
                break
    return sorted(chosen)


def _label_sections(secs):
    if not secs:
        return
    E = [s["energy_db"] for s in secs]
    Hh = [s.get("high_db", 0.0) if s.get("high_db") is not None else 0.0 for s in secs]
    top = max(E)
    n = len(secs)
    for s in secs:
        s["rel_db"] = round(s["energy_db"] - top, 2)
    # the body of the song = the loudness most of its bars sit at; quiet parts are well below it
    acc, body = 0, top
    total = sum(s["bars"] for s in secs)
    for i in sorted(range(n), key=lambda i: -E[i]):
        acc += secs[i]["bars"]
        if acc >= 0.5 * total:
            body = E[i]
            break
    low = [e <= body - 6.0 and e <= top - 8.0 for e in E]
    act = [i for i in range(n) if not low[i]] or list(range(n))
    mh = sum(Hh[i] for i in act) / len(act)
    sc = {i: E[i] + 0.5 * (Hh[i] - mh) for i in act}  # louder and brighter = more chorus-like
    srt = sorted(act, key=lambda i: -sc[i])
    gap, k = 0.0, 0
    for j in range(1, len(srt)):
        g = sc[srt[j - 1]] - sc[srt[j]]
        if g > gap:
            gap, k = g, j
    hooks = set(srt[:k]) if k and gap >= 0.75 else {i for i in act if sc[i] >= sc[srt[0]] - 0.5}
    # a short loud part that leads into a louder chorus is its build-up (risers are bright, so
    # compare loudness only)
    builds = {i for i in hooks if secs[i]["bars"] <= 4 and (i + 1) in hooks and E[i + 1] > E[i] + 0.5}
    hooks -= builds
    for i, s in enumerate(secs):
        e = E[i]
        if i in hooks:
            lab = "hook"
        elif i in builds:
            lab = "build"
        elif low[i]:
            lab = "intro" if i == 0 else ("outro" if i == n - 1 else "break")
        elif i == 0 and e < top - 3.0:
            lab = "intro"
        elif i == n - 1 and n > 2 and e < top - 3.0:
            lab = "outro"
        elif i + 1 < n and (i + 1) in hooks and s.get("rising"):
            lab = "build"
        else:
            lab = "verse"
        s["label"] = lab


def _span(n, ta, tb):
    """Energy frames whose centres fall inside [ta, tb)."""
    a = int(math.ceil((ta * SR - NFFT / 2) / HOP))
    b = int(math.ceil((tb * SR - NFFT / 2) / HOP))
    a = max(0, min(n - 1, a))
    return a, max(a + 1, min(n, b))


def analyze_numpy(path, bpm_hint=None, bpm_min=60.0, bpm_max=180.0, downbeat_hint=None):
    import numpy as np
    x = decode_mono(path, SR)
    duration = len(x) / SR
    if duration < 4:
        die("song is shorter than 4 seconds")
    F = _frame_features(x)
    n = F["n"]
    fr = SR / HOP

    o = _onset(F["flux"], fr)
    bpm0, conf, cands = _tempo([_onset(F["bflux"][:, g], fr) for g in range(3)], fr, bpm_min, bpm_max, bpm_hint)
    P, ph, grid_score, drift_ms, snapped = _fit_grid(o, fr, bpm0, given=bpm_hint)
    bpm = 60.0 * fr / P
    beat_s = P / fr
    bar_s = 4 * beat_s

    t_first = ph / fr + ONSET_LAG_S
    k = -int(math.floor(t_first / beat_s))
    beats = []
    while True:
        t = t_first + k * beat_s
        if t > duration - 1e-3:
            break
        if t >= -1e-9:
            beats.append(float(max(0.0, t)))
        k += 1
    nbt = len(beats)
    if nbt < 8:
        die("could not find a beat grid (is this a song?)")

    def edb(arr, ta, tb):
        a_, b_ = _span(n, ta, tb)
        return 10 * math.log10(float(arr[a_:b_].mean()) + 1e-12)

    beat_all = np.array([edb(F["e_all"], t, t + beat_s) for t in beats])
    # bass level per beat, measured inside the beat so a neighbour's attack does not leak in
    beat_low = np.array([edb(F["e_low"], t + 0.1 * beat_s, t + 0.85 * beat_s) for t in beats])
    shape = np.array([F["bands"][slice(*_span(n, t, t + beat_s))].mean(0) for t in beats])
    shape = shape - shape.mean(1, keepdims=True)

    # downbeat: kick onsets + loudness jumps + harmonic change (chords move on the "1")
    lo = _onset(F["lflux"], fr)
    bfr = np.clip(np.round((np.array(beats) - ONSET_LAG_S) * fr).astype(int), 0, n - 1)
    kick = np.array([lo[max(0, f - 1):f + 2].max() for f in bfr])
    jumps = np.maximum(np.diff(np.concatenate([[beat_all[0]], beat_all])), 0)
    harm = np.concatenate([[0.0], np.linalg.norm(np.diff(shape, axis=0), axis=1)])

    def z(v):
        sd = v.std()
        return (v - v.mean()) / sd if sd > 1e-9 else v * 0

    def per_phase(v):
        return np.array([v[m::4].mean() if len(v[m::4]) else 0.0 for m in range(4)])

    dscore = z(per_phase(kick)) + 0.7 * z(per_phase(jumps)) + 1.0 * z(per_phase(harm))
    if downbeat_hint is not None:
        m = int(np.argmin(np.abs(np.array(beats) - downbeat_hint))) % 4
        db_conf = 1.0
    else:
        m = int(np.argmax(dscore))
        srt = np.sort(dscore)
        db_conf = round(float((srt[-1] - srt[-2]) / (abs(srt[-1]) + 1e-6)), 3)
    downbeats = [beats[i] for i in range(m, nbt, 4)]

    bounds = [0.0] + [d for d in downbeats if 0.2 * bar_s < d < duration - 0.2 * bar_s] + [duration]
    bars = []
    nbands = F["bands"].shape[1]
    grp = np.array_split(np.arange(nbands), 8)
    for i in range(len(bounds) - 1):
        a_, b_ = bounds[i], bounds[i + 1]
        fa, fb = _span(n, a_, b_)
        sh = F["bands"][fa:fb].mean(0)
        sh = sh - sh.mean()
        bars.append({
            "i": i, "start": round(a_, 4), "end": round(b_, 4),
            "pickup": bool(i == 0 and (b_ - a_) < 0.9 * bar_s),
            "partial": bool(i == len(bounds) - 2 and (b_ - a_) < 0.9 * bar_s),
            "energy_db": 10 * math.log10(float(F["e_all"][fa:fb].mean()) + 1e-12),
            "low_db": 10 * math.log10(float(F["e_low"][fa:fb].mean()) + 1e-12),
            "high_db": 10 * math.log10(float(F["e_high"][fa:fb].mean()) + 1e-12),
            "onset": float(o[fa:fb].mean()),
            "_shape": [float(sh[g].mean()) for g in grp],
        })
    top_bar = max(b["energy_db"] for b in bars)
    for b in bars:
        for key in ("energy_db", "low_db", "high_db"):
            b[key] = round(b[key] - top_bar, 2)
        b["onset"] = round(b["onset"], 3)

    nb = len(bars)
    Fm = np.array([[b["energy_db"], b["low_db"], b["high_db"], b["onset"]] + b["_shape"] for b in bars])
    floors = np.array([0.3, 0.3, 0.3, 0.02] + [0.03] * len(grp))
    first_full = 1 if bars[0]["pickup"] else 0
    cuts = _segment_sections(Fm, floors, first_full)
    while cuts and nb - cuts[-1] <= 2:  # a reverb tail or the last hit ringing out is not a section
        cuts.pop()
    for b in bars:
        b.pop("_shape", None)
    edges = [0] + cuts + [nb]
    sections = []
    for i in range(len(edges) - 1):
        b0, b1 = edges[i], edges[i + 1]
        seg = bars[b0:b1]
        wsum = sum(b["end"] - b["start"] for b in seg) or 1.0
        e = sum((b["end"] - b["start"]) * (10 ** (b["energy_db"] / 10)) for b in seg) / wsum
        half = max(1, len(seg) // 2)

        def mean_db(key, part):
            return 10 * math.log10(sum(10 ** (b[key] / 10) for b in part) / max(1, len(part)) + 1e-12)

        rise_e = mean_db("energy_db", seg[half:]) - mean_db("energy_db", seg[:half])
        rise_h = mean_db("high_db", seg[half:]) - mean_db("high_db", seg[:half])  # risers, opening filters
        hi = sum((b["end"] - b["start"]) * (10 ** (b["high_db"] / 10)) for b in seg) / wsum
        sections.append({"i": i, "bar_start": b0, "bar_end": b1, "bars": b1 - b0,
                         "start": seg[0]["start"], "end": seg[-1]["end"],
                         "energy_db": round(10 * math.log10(e + 1e-12), 2),
                         "high_db": round(10 * math.log10(hi + 1e-12), 2),
                         "rising": bool(len(seg) >= 2 and (rise_e > 2.0 or rise_h > 3.0))})
    _label_sections(sections)
    for s in sections:
        s.pop("rising", None)

    hooks = [s for s in sections if s["label"] == "hook"]
    hook = None
    if hooks:
        hook = {"start": hooks[0]["start"], "end": hooks[0]["end"], "section": hooks[0]["i"],
                "strongest_section": max(hooks, key=lambda s: s["energy_db"])["i"]}

    # accents: bass drop-outs ("hole": a sync point for a visual event) and sudden hits
    accents = []
    loud_floor = float(beat_low.max()) - 25.0
    in_hole = False
    sec_starts = [s_["start"] for s_ in sections[1:]]
    for i, t in enumerate(beats):
        neigh = beat_low[max(0, i - 8):i]
        hole = False
        if len(neigh) >= 4:
            med = float(np.median(neigh))
            hole = med > loud_floor and beat_low[i] <= med - 10.0
            if hole and not in_hole and all(abs(t - st) > 0.1 for st in sec_starts):
                accents.append({"t": round(t, 3), "type": "hole", "strength_db": round(med - float(beat_low[i]), 1)})
        in_hole = hole
        if i > 0 and beat_all[i] - beat_all[i - 1] >= 6.0:
            accents.append({"t": round(t, 3), "type": "hit", "strength_db": round(float(beat_all[i] - beat_all[i - 1]), 1)})
    accents.sort(key=lambda a_: -a_["strength_db"])
    accents = sorted(accents[:48], key=lambda a_: a_["t"])

    notes = []
    if bpm_hint and abs(bpm / bpm_hint - 1) > 0.003:
        notes.append(f"measured {bpm:.2f} BPM, not the given {bpm_hint:g} - a 432 Hz (slowed) master? "
                     f"Using the measured tempo")
    if snapped == "432 Hz":
        notes.append(f"tempo {bpm:.3f} BPM = {round(bpm * 440 / 432)} BPM slowed to 432 Hz tuning")
    if conf < 0.25 and not bpm_hint:
        notes.append("tempo may be half/double - confirm the BPM with Canon or pass --bpm")
    if drift_ms > 35:
        notes.append(f"grid drifts up to {drift_ms:.0f} ms - tempo may not be constant; check the cuts by eye")
    if db_conf < 0.15 and downbeat_hint is None:
        notes.append("downbeat is uncertain - if cuts land a beat off, pass --downbeat <time of any bar '1'>")

    res = {
        "tool": f"lucifer_video {VERSION}", "file": os.path.abspath(path), "duration": round(duration, 4),
        "tempo": {"bpm": round(bpm, 4), "snapped_to": snapped, "confidence": conf, "candidates": cands,
                  "grid_score": round(grid_score, 3), "max_drift_ms": round(drift_ms, 1)},
        "beat_seconds": round(beat_s, 5), "bar_seconds": round(bar_s, 5),
        "first_downbeat": round(downbeats[0], 4) if downbeats else 0.0, "downbeat_confidence": db_conf,
        "beats": [round(b, 4) for b in beats], "bars": bars, "sections": sections, "hook": hook,
        "accents": accents, "notes": notes,
    }
    res["short_window"] = short_window(res)
    return res


def analyze_basic(path, bpm, downbeat=0.0):
    """No-numpy fallback: BPM (and downbeat) come from the caller; energy from ebur128."""
    duration = probe(path)["duration"]
    beat_s = 60.0 / bpm
    bar_s = 4 * beat_s
    txt = subprocess.run([T.ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-i", str(path), "-map", "0:a:0",
                          "-af", "ebur128=framelog=verbose", "-f", "null", "-"], capture_output=True, text=True).stderr
    mom = [(float(m.group(1)), -120.0 if m.group(2) == "-inf" else float(m.group(2)))
           for m in re.finditer(r"t:\s*([\d.]+)\s+TARGET:.*?M:\s*(-?[\d.]+|-inf)", txt)]
    d0 = downbeat % bar_s
    bounds = [0.0]
    t = d0
    while t < duration - 0.2 * bar_s:
        if t > 0.2 * bar_s:
            bounds.append(t)
        t += bar_s
    bounds.append(duration)
    bars = []
    for i in range(len(bounds) - 1):
        a_, b_ = bounds[i], bounds[i + 1]
        vals = [v for (tt, v) in mom if a_ <= tt - 0.2 < b_]
        e = 10 * math.log10(sum(10 ** (v / 10) for v in vals) / len(vals)) if vals else -70.0
        bars.append({"i": i, "start": round(a_, 4), "end": round(b_, 4),
                     "pickup": bool(i == 0 and (b_ - a_) < 0.9 * bar_s),
                     "partial": bool(i == len(bounds) - 2 and (b_ - a_) < 0.9 * bar_s),
                     "energy_db": e, "low_db": None, "high_db": None, "onset": None})
    top = max(b["energy_db"] for b in bars)
    for b in bars:
        b["energy_db"] = round(b["energy_db"] - top, 2)
    first_full = 1 if bars[0]["pickup"] else 0
    edges = [0] + list(range(first_full + 8, len(bars) - 2, 8)) + [len(bars)]
    sections = []
    for i in range(len(edges) - 1):
        seg = bars[edges[i]:edges[i + 1]]
        e = 10 * math.log10(sum(10 ** (b["energy_db"] / 10) for b in seg) / len(seg))
        sections.append({"i": i, "bar_start": edges[i], "bar_end": edges[i + 1], "bars": len(seg),
                         "start": seg[0]["start"], "end": seg[-1]["end"], "energy_db": round(e, 2)})
    _label_sections(sections)
    hooks = [s for s in sections if s["label"] == "hook"]
    beats = []
    t = d0 % beat_s
    while t <= duration:
        beats.append(round(t, 4))
        t += beat_s
    res = {
        "tool": f"lucifer_video {VERSION} (basic mode, no numpy)", "file": os.path.abspath(path),
        "duration": round(duration, 4),
        "tempo": {"bpm": bpm, "confidence": 1.0, "candidates": [{"bpm": bpm, "score": 1.0}],
                  "grid_score": None, "max_drift_ms": None},
        "beat_seconds": round(beat_s, 5), "bar_seconds": round(bar_s, 5),
        "first_downbeat": round(d0, 4), "downbeat_confidence": 1.0, "beats": beats,
        "bars": bars, "sections": sections,
        "hook": ({"start": hooks[0]["start"], "end": hooks[0]["end"], "section": hooks[0]["i"],
                  "strongest_section": max(hooks, key=lambda s: s["energy_db"])["i"]} if hooks else None),
        "accents": [], "notes": ["basic mode: BPM and downbeat came from you; sections are plain 8-bar phrases"],
    }
    res["short_window"] = short_window(res)
    return res


def short_window(an, target=28.0, lo=15.0, hi=45.0):
    """A Short: two bars of lead-in, then whole 4-bar phrases of the first hook."""
    bars = an["bars"]
    B = an["bar_seconds"]
    if not bars:
        return None
    hook = an.get("hook")
    if hook:
        hb = next((b["i"] for b in bars if abs(b["start"] - hook["start"]) < 1e-3), 0)
    else:
        hb = max(range(len(bars)), key=lambda i: bars[i]["energy_db"])
    lead = min(2, hb)
    b0 = hb - lead
    options = [lead + 4 * k for k in range(1, 16) if lo <= (lead + 4 * k) * B <= hi]
    fit = [nn for nn in options if b0 + nn <= len(bars)]  # prefer windows that need no backing up
    if fit or options:
        nbars = min(fit or options[:1], key=lambda nn: abs(nn * B - target))
    else:
        nbars = max(1, int(round(target / B)))
    b1 = min(len(bars), b0 + nbars)
    b0 = max(0, b1 - nbars)
    return {"start": bars[b0]["start"], "end": bars[b1 - 1]["end"], "bars": b1 - b0,
            "seconds": round(bars[b1 - 1]["end"] - bars[b0]["start"], 3)}


SECTION_COLORS = {"intro": "0x4a6fa5", "verse": "0x5f8f6a", "build": "0xc9a227", "hook": "0xc0392b",
                  "break": "0x7f8c8d", "outro": "0x4a6fa5"}


def song_map_png(song, res, out, W=1800, H=240):
    """Waveform with sections shaded (red hook, amber build, green verse, blue intro/outro, grey break)."""
    dur = res["duration"]
    vf = [f"aformat=channel_layouts=mono,showwavespic=s={W}x{H}:colors=0xdedede"]
    for s in res["sections"]:
        x0 = int(s["start"] / dur * W)
        x1 = max(x0 + 1, int(s["end"] / dur * W))
        col = SECTION_COLORS.get(s["label"], "0x888888")
        vf.append(f"drawbox=x={x0}:y=0:w={x1 - x0}:h={H}:color={col}@0.30:t=fill")
        vf.append(f"drawbox=x={x0}:y=0:w=2:h={H}:color=white@0.85:t=fill")
    for b in res["bars"]:
        vf.append(f"drawbox=x={int(b['start'] / dur * W)}:y={H - 10}:w=1:h=10:color=white@0.6:t=fill")
    for acc in res.get("accents", []):
        if acc["type"] == "hole":
            vf.append(f"drawbox=x={int(acc['t'] / dur * W)}:y=0:w=2:h=14:color=0x00e5ff@0.95:t=fill")
    run(ffbase() + ["-i", str(song), "-filter_complex", "[0:a]" + ",".join(vf) + "[v]", "-map", "[v]",
                    "-frames:v", "1", str(out)])


def cmd_analyze(a):
    find_tools()
    info = probe(a.song)
    if not info.get("audio"):
        die(f"no audio stream in {a.song}")
    if have_numpy():
        res = analyze_numpy(a.song, a.bpm, a.bpm_min, a.bpm_max, a.downbeat)
    else:
        if not a.bpm:
            die("numpy is missing. Run `doctor --fix`, or pass --bpm (and --downbeat) for basic mode.")
        res = analyze_basic(a.song, a.bpm, a.downbeat or 0.0)
    res["audio"] = {"sample_rate": info["audio"]["sample_rate"], "channels": info["audio"]["channels"],
                    "codec": info["audio"]["codec"]}
    res["loudness"] = ebur128(a.song)
    out = a.out or str(Path(a.song).with_suffix("")) + ".analysis.json"
    write_json(out, res)
    t = res["tempo"]
    lo = res["loudness"]
    say(f"song      {Path(a.song).name}  {fmt_t(res['duration'])}  {res['audio']['sample_rate']} Hz  "
        f"{lo.get('integrated_lufs', '?')} LUFS  TP {lo.get('true_peak_dbtp', '?')} dBTP")
    alts = ", ".join(str(c["bpm"]) for c in t["candidates"][1:4]) or "-"
    say(f"tempo     {t['bpm']:.2f} BPM  (confidence {t['confidence']}, drift {t['max_drift_ms']} ms)  alternatives: {alts}")
    say(f"grid      beat {res['beat_seconds']:.4f} s   bar {res['bar_seconds']:.4f} s   "
        f"first downbeat {res['first_downbeat']:.3f} s   bars {len(res['bars'])}")
    say("sections")
    for s in res["sections"]:
        say(f"  {s['i']:2d} {s['label']:6s} {fmt_t(s['start'])} - {fmt_t(s['end'])}  "
            f"bars {s['bar_start']:3d}-{s['bar_end']:3d} ({s['bars']:2d})  {s['energy_db']:6.1f} dB")
    if res.get("hook"):
        say(f"hook      {fmt_t(res['hook']['start'])} - {fmt_t(res['hook']['end'])}")
    sw = res.get("short_window")
    if sw:
        say(f"short     {fmt_t(sw['start'])} - {fmt_t(sw['end'])}  ({sw['bars']} bars, {sw['seconds']} s)")
    holes = [x for x in res["accents"] if x["type"] == "hole"]
    if holes:
        say("holes     " + ", ".join(fmt_t(x["t"]) for x in holes[:12]) + ("  ..." if len(holes) > 12 else ""))
    for nt in res["notes"]:
        warn(nt)
    if a.png:
        png = str(Path(out).with_suffix("")) + ".png"
        song_map_png(a.song, res, png)
        say(f"map       {png}")
    say(f"-> {out}")


# ============================================================================ plan

def _chunk(n, size, bar_s=None, max_s=15.0):
    """Split n bars into runs of `size`; a short remainder (under half a run, or a single bar)
    joins the last run, unless that run would get longer than one generated clip can be."""
    if n <= 0:
        return []
    size = max(1, size)
    out = []
    i = 0
    while i < n:
        j = min(n, i + size)
        rem = n - j
        if 0 < rem and (2 * rem < size or rem == 1) and (bar_s is None or (n - i) * bar_s <= max_s):
            j = n
        out.append((i, j))
        i = j
    return out


def _split_scene(n, max_bars):
    if n <= max_bars:
        return [(0, n)]
    parts = []
    i = 0
    while i < n:
        j = min(n, i + max_bars)
        if 0 < n - j < 8:
            j = n
        parts.append((i, j))
        i = j
    return parts


def bars_for(target_s, bar_s):
    return min((1, 2, 4, 8), key=lambda nb: abs(math.log(nb * bar_s / target_s)))


def build_plan(an, mode, song, title, opts):
    bars = an["bars"]
    beat = an["beat_seconds"]
    B = an["bar_seconds"]
    fps = opts.fps
    if mode == "short":
        W, H = 1080, 1920
        sw = an.get("short_window") or {"start": bars[0]["start"], "end": bars[-1]["end"], "bars": len(bars)}
        if opts.start is not None or opts.end is not None:
            s0 = opts.start if opts.start is not None else sw["start"]
            s1 = opts.end if opts.end is not None else s0 + 28.0
            b0 = min(range(len(bars)), key=lambda i: abs(bars[i]["start"] - s0))
            b1 = min(range(len(bars)), key=lambda i: abs(bars[i]["end"] - s1)) + 1
        else:
            b0 = next((i for i, b in enumerate(bars) if abs(b["start"] - sw["start"]) < 1e-3), 0)
            b1 = b0 + sw["bars"]
        if opts.bars:
            b1 = b0 + opts.bars
        b1 = max(b0 + 1, min(len(bars), b1))
        t0, t1 = bars[b0]["start"], bars[b1 - 1]["end"]
        size = opts.cut_bars or bars_for(SHORT_SHOT_TARGET_S, B)
        groups = [(b0 + i, b0 + j, "short") for i, j in _chunk(b1 - b0, size, B)]
    else:
        W, H = (1920, 1080) if opts.hd else (3840, 2160)
        t0, t1 = 0.0, an["duration"]
        groups = []
        for s in an["sections"]:
            nn = s["bar_end"] - s["bar_start"]
            if mode == "background":
                for k, (i, j) in enumerate(_split_scene(nn, opts.max_scene_bars)):
                    letter = SCENE_BY_LABEL.get(s["label"], "B") + ("2" if k % 2 == 1 else "")
                    groups.append([s["bar_start"] + i, s["bar_start"] + j, s["label"], letter])
            else:
                size = opts.cut_bars or bars_for(SHOT_TARGET_S.get(s["label"], 5.5), B)
                for i, j in _chunk(nn, size, B):
                    groups.append((s["bar_start"] + i, s["bar_start"] + j, s["label"]))
        if mode == "background":  # neighbours with the same scene become one long scene
            merged = []
            for g in groups:
                if merged and merged[-1][3] == g[3]:
                    merged[-1][1] = g[1]
                else:
                    merged.append(list(g))
            groups = merged

    accents = an.get("accents", [])
    slots = []
    for idx, g in enumerate(groups):
        b0, b1, label = g[0], g[1], g[2]
        start = t0 if idx == 0 else bars[b0]["start"]
        end = t1 if idx == len(groups) - 1 else bars[b1 - 1]["end"]
        dur = end - start
        slot = {"id": f"s{idx + 1:02d}", "start": round(start, 4), "end": round(end, 4), "seconds": round(dur, 3),
                "bars": b1 - b0, "section": label, "clip": None, "clip_in": 0.0, "speed": 1.0, "fill": "auto",
                "focus_x": 0.5, "focus_y": 0.5, "transition_in": {"type": "cut"},
                "generate_seconds": int(min(15, math.ceil(dur + 1.0))),
                "accents": [{"at": round(x["t"] - start, 3), "type": x["type"]} for x in accents
                            if start + 0.05 <= x["t"] < end - 0.05],  # accents on a cut need no shot event
                "prompt": "", "note": ""}
        if mode == "background":
            slot["scene"] = g[3]
            slot["fill"] = "loop"
            slot["loop_xfade"] = 1.0
            slot["generate_seconds"] = 15 if dur > 15 else int(min(15, math.ceil(dur + 1.0)))
        slots.append(slot)

    for i in range(1, len(slots)):
        prev, cur = slots[i - 1], slots[i]
        if mode == "background":
            d = min(opts.xfade_beats * beat, 0.33 * prev["seconds"], 0.33 * cur["seconds"])
            cur["transition_in"] = {"type": "dissolve", "seconds": round(d, 3)}
        elif mode == "video" and opts.dissolve_sections and prev["section"] != cur["section"]:
            d = min(2 * beat, 0.33 * prev["seconds"], 0.33 * cur["seconds"])
            cur["transition_in"] = {"type": "dissolve", "seconds": round(d, 3)}

    if mode == "background":
        notes = ("One world, one night. Make one 10-15 s clip per scene letter, turn each into a seamless loop "
                 "(`loop`), `assign` by letter. Dissolves only.")
        fade_in, fade_out = 1.5, min(3.0, slots[-1]["seconds"] / 2)
        audio = {"start": t0, "end": t1, "fade_in": 0.0, "fade_out": 0.0}
        grain = 3
    elif mode == "video":
        notes = ("One action per shot. Cuts land on bar lines; put each shot's visual event on its accents "
                 "('hole' = the bass drops out). The hooks carry the strongest images.")
        fade_in, fade_out = 0.5, min(2.0, slots[-1]["seconds"] / 2)
        audio = {"start": t0, "end": t1, "fade_in": 0.0, "fade_out": 0.0}
        grain = 3
    else:
        notes = ("One memorable idea with a turn on the musical lock. The first frame is already in motion; "
                 "the last shot returns to the first image so the Short loops.")
        fade_in, fade_out = 0.0, 0.0
        audio = {"start": t0, "end": t1, "fade_in": 0.15 if t0 > 0.5 else 0.0, "fade_out": 1.0}
        grain = 2

    return {
        "tool": f"lucifer_video {VERSION}", "version": 1, "mode": mode, "artist": ARTIST,
        "title": title or Path(song).stem, "song": os.path.abspath(song),
        "canvas": {"width": W, "height": H, "fps": fps},
        "audio": {k: round(v, 4) for k, v in audio.items()},
        "bpm": an["tempo"]["bpm"], "beat_seconds": beat, "bar_seconds": B,
        "fade_in_from_black": fade_in, "fade_out_to_black": round(fade_out, 3),
        "grade": opts.grade, "grain": grain, "sharpen": 0.5, "notes": notes, "slots": slots,
    }


def cmd_plan(a):
    an = read_json(a.analysis)
    song = a.song or an.get("file")
    if not song or not os.path.exists(song):
        die("song file not found - pass --song")
    if a.grade not in GRADES:
        die(f"unknown grade '{a.grade}'. Options: {', '.join(GRADES)}")
    plan = build_plan(an, a.mode, song, a.title, a)
    out = a.out or str(Path(a.analysis).with_name(f"plan_{a.mode}.json"))
    write_json(out, plan)
    say(f"{a.mode} plan: {len(plan['slots'])} slots, {fmt_t(plan['audio']['start'])} - {fmt_t(plan['audio']['end'])}, "
        f"{plan['canvas']['width']}x{plan['canvas']['height']} @ {plan['canvas']['fps']} fps")
    for s in plan["slots"]:
        tr = s["transition_in"]
        trs = "cut" if tr["type"] == "cut" else f"{tr['type']} {tr['seconds']}s"
        acc = ("  sync " + ", ".join(f"{x['type']} +{x['at']:.2f}s" for x in s["accents"][:4])) if s["accents"] else ""
        sc = f" scene {s['scene']:<3s}" if "scene" in s else ""
        say(f"  {s['id']} {s['section']:6s}{sc} {fmt_t(s['start'])}-{fmt_t(s['end'])} {s['seconds']:6.2f}s "
            f"{s['bars']:2d} bars  gen {s['generate_seconds']:2d}s  in:{trs}{acc}")
    if a.mode == "background":
        say(f"scenes to make: {', '.join(sorted({s['scene'] for s in plan['slots']}))}")
    say(f"-> {out}")


# ============================================================================ shot list

def cmd_shotlist(a):
    plan = read_json(a.plan)
    mode = plan["mode"]
    cv = plan["canvas"]
    slots = plan["slots"]
    L = []
    L.append(f"# {plan.get('artist', ARTIST)} - {plan.get('title', '')}: {mode} shot list")
    L.append("")
    L.append(f"Song `{Path(plan['song']).name}` | {plan['bpm']:.2f} BPM | bar {plan['bar_seconds']:.3f} s | "
             f"{fmt_t(plan['audio']['start'])}-{fmt_t(plan['audio']['end'])} | {cv['width']}x{cv['height']} "
             f"@ {cv['fps']} fps | grade {plan.get('grade', 'none')}")
    L.append("")
    L.append(f"_{plan.get('notes', '')}_")
    L.append("")
    if mode == "background":
        scenes = {}
        for s in slots:
            d = scenes.setdefault(s["scene"], {"slots": [], "seconds": 0.0, "prompt": "", "gen": 0, "clip": None})
            d["slots"].append(s["id"])
            d["seconds"] += s["seconds"]
            d["prompt"] = d["prompt"] or s.get("prompt", "")
            d["gen"] = max(d["gen"], s["generate_seconds"])
            d["clip"] = d["clip"] or s.get("clip")
        L.append("| Scene | Used in | Screen time | Generate | Prompt | Clip |")
        L.append("|---|---|---|---|---|---|")
        for k in sorted(scenes):
            d = scenes[k]
            L.append(f"| {k} | {', '.join(d['slots'])} | {d['seconds']:.0f} s | {d['gen']} s, loop | "
                     f"{d['prompt'] or '_to write_'} | {Path(d['clip']).name if d['clip'] else '-'} |")
        clips = [(k, scenes[k]["gen"]) for k in scenes]
        L.append("")
        L.append("| # | Time | Bars | Section | Scene | Transition in |")
        L.append("|---|---|---|---|---|---|")
        for s in slots:
            tr = s["transition_in"]
            L.append(f"| {s['id']} | {fmt_t(s['start'])}-{fmt_t(s['end'])} | {s['bars']} | {s['section']} | "
                     f"{s['scene']} | {'cut' if tr['type'] == 'cut' else tr['type'] + ' ' + str(tr['seconds']) + ' s'} |")
    else:
        L.append("| # | Time | Length | Bars | Section | Shot (prompt) | Sync | Clip |")
        L.append("|---|---|---|---|---|---|---|---|")
        for s in slots:
            sync = "; ".join(f"{'bass drops' if x['type'] == 'hole' else 'hit'} +{x['at']:.2f}s" for x in s["accents"][:3])
            L.append(f"| {s['id']} | {fmt_t(s['start'])} | {s['seconds']:.2f} s | {s['bars']} | {s['section']} | "
                     f"{s.get('prompt') or '_to write_'} | {sync or '-'} | "
                     f"{Path(s['clip']).name if s.get('clip') else '-'} |")
        clips = [(s["id"], s["generate_seconds"]) for s in slots]
    takes = a.takes
    gen_s = sum(g for _, g in clips) * takes
    L.append("")
    L.append("## Generation budget")
    L.append("")
    L.append(f"- Clips to generate: {len(clips)} x {takes} takes = {len(clips) * takes} generations, "
             f"about {gen_s} s of footage (720p).")
    L.append("- Grok Bot built-in generation: within the plan's limits, no per-clip cost.")
    est = ", ".join(f"{m} ~${gen_s * p:.2f}" for m, p in API_PRICE_PER_S.items())
    L.append(f"- xAI API instead (estimate, check docs.x.ai pricing first): {est}. Needs Canon's approval.")
    L.append("")
    L.append("Status: DRAFT - waiting for Canon's approval. Nothing is published.")
    out = a.out or str(Path(a.plan).with_suffix("")) + "_shotlist.md"
    Path(out).write_text("\n".join(L) + "\n", encoding="utf-8")
    say(f"-> {out}")


# ============================================================================ assign

VIDEO_EXT = (".mp4", ".mov", ".webm", ".mkv", ".m4v")


def cmd_assign(a):
    plan = read_json(a.plan)
    slots = plan["slots"]
    changed = 0
    for pair in a.pairs:
        if "=" not in pair:
            die(f"use KEY=path, got: {pair}")
        key, path = pair.split("=", 1)
        if not os.path.exists(path):
            die(f"clip not found: {path}")
        hit = [s for s in slots if s["id"] == key or s.get("scene") == key]
        if not hit:
            die(f"no slot or scene called '{key}'")
        for s in hit:
            s["clip"] = os.path.abspath(path)
            changed += 1
    if a.from_dir:
        files = sorted(p for p in Path(a.from_dir).iterdir() if p.suffix.lower() in VIDEO_EXT)
        for s in slots:
            if s.get("clip") and not a.overwrite:
                continue
            keys = [s["id"]] + ([s["scene"], f"scene_{s['scene']}"] if s.get("scene") else [])
            matches = [p for p in files if any(p.stem == k or p.stem.startswith(k + "_") for k in keys)]
            if not matches:
                continue
            pref = [p for p in matches if re.search(r"(pick|best|final)", p.stem, re.I)]
            loops = [p for p in (pref or matches) if p.stem.endswith("_loop")]
            choice = (loops or pref or matches)[-1]
            s["clip"] = str(choice.resolve())
            changed += 1
        if a.in_order:  # files sorted by name fill the still-empty slots (or scenes) in order
            used = {s["clip"] for s in slots if s.get("clip")}
            rest = [p for p in files if str(p.resolve()) not in used]
            keys = []
            for s in slots:
                k = s.get("scene") or s["id"]
                if not s.get("clip") and k not in keys:
                    keys.append(k)
            for k, p in zip(keys, rest):
                for s in slots:
                    if (s.get("scene") or s["id"]) == k and not s.get("clip"):
                        s["clip"] = str(p.resolve())
                        changed += 1
    write_json(a.plan, plan)
    missing = [s["id"] for s in slots if not s.get("clip")]
    say(f"assigned {changed} slot(s); missing: {', '.join(missing) if missing else 'none'}")
    if a.from_dir and not changed and missing:
        warn("no file matched: name clips s01.mp4 / s01_take2.mp4 / s01_pick.mp4 (or C.mp4, C_loop.mp4 "
             "for scenes), or pass --in-order to fill the slots with the files sorted by name")
    for s in slots:
        say(f"  {s['id']} {(s.get('scene') or ''):3s} {Path(s['clip']).name if s.get('clip') else '-'}")


# ============================================================================ loop / frame

def make_loop(clip, out, xfade=1.0, method="crossfade"):
    info = probe(clip)
    v = info.get("video") or die(f"no video stream in {clip}")
    fps = v.get("fps") or 24.0
    L = video_duration(info)
    if L < 1.0:
        die(f"clip too short to loop: {L:.2f}s")
    if method == "crossfade":
        x = max(1.0 / fps, min(float(xfade), L / 3.0))
        x = round(x * fps) / fps
        graph = (f"[0:v]fps={fps:.6f},setpts=PTS-STARTPTS,split[a][b];"
                 f"[a]trim=start={x:.6f},setpts=PTS-STARTPTS[A];"
                 f"[b]trim=end={x:.6f},setpts=PTS-STARTPTS[B];"
                 f"[A][B]xfade=transition=fade:duration={x:.6f}:offset={L - 2 * x:.6f},format=yuv420p[v]")
        out_len = L - x
    elif method == "pingpong":
        nfr = v.get("frames") or count_frames(clip) or int(round(L * fps))
        if L > 12:
            warn("ping-pong holds the whole clip in memory; prefer --method crossfade for long clips")
        graph = (f"[0:v]fps={fps:.6f},setpts=PTS-STARTPTS,split[a][b];"
                 f"[b]reverse,trim=start_frame=1:end_frame={max(2, nfr - 1)},setpts=PTS-STARTPTS[r];"
                 f"[a][r]concat=n=2:v=1:a=0,format=yuv420p[v]")
        out_len = (2 * nfr - 2) / fps
    else:
        die(f"unknown loop method {method}")
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    run(ffbase() + ["-i", str(clip), "-filter_complex", graph, "-map", "[v]", "-an",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "12", "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart", str(out)])
    return out_len


def seam_ssim(path):
    """SSIM between the last and the first frame: how invisible a loop seam is (1.0 = identical)."""
    info = probe(path)
    L = video_duration(info)
    fps = (info.get("video") or {}).get("fps") or 24.0
    p = subprocess.run([T.ffmpeg, "-hide_banner", "-nostdin", "-ss", f"{max(0.0, L - 1.5 / fps):.6f}", "-i", str(path),
                        "-i", str(path), "-filter_complex",
                        "[0:v]trim=end_frame=1,setpts=PTS-STARTPTS[l];[1:v]trim=end_frame=1,setpts=PTS-STARTPTS[f];"
                        "[l][f]ssim", "-f", "null", "-"], capture_output=True, text=True)
    m = re.findall(r"All:\s*([\d.]+)", p.stderr)
    return float(m[-1]) if m else None


def cmd_loop(a):
    find_tools()
    out = a.out or str(Path(a.clip).with_name(Path(a.clip).stem + "_loop.mp4"))
    L = make_loop(a.clip, out, a.xfade, a.method)
    s = seam_ssim(out)
    say(f"loop ({a.method}): {Path(out).name}  {L:.2f} s  seam SSIM {s if s is not None else '?'}")
    if s is not None and s < 0.85:
        warn("the seam may show - try a longer --xfade, --method pingpong, or a calmer clip")
    say(f"-> {out}")


def grab_frame(clip, at, out):
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    if at == "last":
        run(ffbase() + ["-sseof", "-1", "-i", str(clip), "-map", "0:v:0", "-update", "1", "-q:v", "1", str(out)])
    else:
        t = 0.0 if at == "first" else float(at)
        run(ffbase() + ["-ss", f"{t:.6f}", "-i", str(clip), "-map", "0:v:0", "-frames:v", "1", "-q:v", "1", str(out)])
    if not os.path.exists(out):
        die(f"no frame written for {clip} at {at}")
    return out


def cmd_frame(a):
    find_tools()
    out = a.out or str(Path(a.clip).with_name(f"{Path(a.clip).stem}_{a.at}.png"))
    grab_frame(a.clip, a.at, out)
    say(f"-> {out}")


# ============================================================================ render

def _q(t, fps):
    return int(round(t * fps))


def work_res(W, H, preview):
    if preview:
        return (1280, 720) if W >= H else (720, 1280)
    if W >= H:
        return (min(W, 1920), min(H, 1080)) if abs(W / H - 16 / 9) < 0.05 else (W, H)
    return (min(W, 1080), min(H, 1920)) if abs(H / W - 16 / 9) < 0.05 else (W, H)


def _segment(slot, frames, W, H, fps, cache_dir, preview, allow_missing):
    clip = slot.get("clip")
    preset = "ultrafast" if preview else "veryfast"
    crf = "18" if preview else "12"
    enc = ["-c:v", "libx264", "-preset", preset, "-crf", crf, "-pix_fmt", "yuv420p", "-g", str(int(fps)),
           "-video_track_timescale", str(int(fps) * 1000)]
    key_base = {"v": VERSION, "frames": frames, "W": W, "H": H, "fps": fps, "preview": preview}
    if not clip:
        if not allow_missing:
            die(f"slot {slot['id']} has no clip (run `assign`, or render --preview --allow-missing)")
        out = cache_dir / f"blank_{sha(key_base)}.mp4"
        if not out.exists():
            run(ffbase() + ["-f", "lavfi", "-i", f"color=c=0x161616:s={W}x{H}:r={fps}", "-frames:v", str(frames)]
                + enc + [str(out)])
        return out
    if not os.path.exists(clip):
        die(f"slot {slot['id']}: clip not found: {clip}")
    info = probe(clip)
    if not info.get("video"):
        die(f"slot {slot['id']}: no video stream in {clip}")
    cin = max(0.0, float(slot.get("clip_in") or 0.0))
    speed = float(slot.get("speed") or 1.0)
    if speed <= 0:
        die(f"slot {slot['id']}: speed must be > 0")
    need = frames / fps
    L = video_duration(info)
    avail = max(0.0, (L - cin) / speed)
    fill = slot.get("fill") or "auto"
    if fill == "auto":
        if avail >= need - 0.5 / fps:
            fill = "trim"
        elif avail > 0 and need / avail <= 1.25:
            fill = "slow"
        else:
            fill = "loop"
    src = clip
    pre = []
    if fill == "loop":
        xf = float(slot.get("loop_xfade", 1.0) or 0.0)
        if xf > 0 and not Path(clip).stem.endswith("_loop"):
            lp = cache_dir / f"loop_{sha({'c': file_sig(clip), 'x': xf, 'v': VERSION})}.mp4"
            if not lp.exists():
                make_loop(clip, str(lp), xf, "crossfade")
            src = str(lp)
        pre = ["-stream_loop", "-1"]
        cin = cin % max(0.04, video_duration(probe(src)))
    elif fill == "pingpong":
        lp = cache_dir / f"pp_{sha({'c': file_sig(clip), 'v': VERSION})}.mp4"
        if not lp.exists():
            make_loop(clip, str(lp), 0, "pingpong")
        src = str(lp)
        pre = ["-stream_loop", "-1"]
        cin = 0.0
    elif fill == "slow":
        speed = speed * (avail / need) * 0.995 if avail > 0 else speed
    fx = min(1.0, max(0.0, float(slot.get("focus_x", 0.5))))
    fy = min(1.0, max(0.0, float(slot.get("focus_y", 0.5))))
    key = dict(key_base, clip=file_sig(clip), cin=round(cin, 4), speed=round(speed, 6), fill=fill, fx=fx, fy=fy)
    out = cache_dir / f"seg_{sha(key)}.mp4"
    if out.exists():
        return out
    vf = [f"setpts=(PTS-STARTPTS)/{speed:.6f}" if abs(speed - 1.0) > 1e-4 else "setpts=PTS-STARTPTS",
          f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos",
          f"crop={W}:{H}:(iw-ow)*{fx:.4f}:(ih-oh)*{fy:.4f}",
          f"framerate=fps={fps}" if fill == "slow" else f"fps={fps}",
          "tpad=stop_mode=clone:stop_duration=30", "setsar=1", "format=yuv420p"]
    cmd = ffbase() + pre
    if cin > 0:
        cmd += ["-ss", f"{cin:.6f}"]
    cmd += ["-i", src, "-map", "0:v:0", "-vf", ",".join(vf), "-frames:v", str(frames), "-an"] + enc + [str(out)]
    run(cmd)
    return out


def _concat_escape(p) -> str:
    return str(Path(p).resolve()).replace("'", "'\\''")


def cmd_render(a):
    find_tools()
    plan_path = Path(a.plan).resolve()
    plan = read_json(a.plan)
    mode = plan.get("mode", "video")
    fps = int(plan["canvas"].get("fps", 24))
    W, H = int(plan["canvas"]["width"]), int(plan["canvas"]["height"])
    preview = bool(a.preview)
    if preview:
        W, H = work_res(W, H, True)
    wW, wH = work_res(W, H, preview)
    song = plan["song"]
    if not os.path.isabs(song):
        song = str((plan_path.parent / song).resolve())
    if not os.path.exists(song):
        die(f"song not found: {song}")
    t0 = float(plan["audio"]["start"])
    t1 = float(plan["audio"]["end"])
    total = t1 - t0
    total_f = _q(total, fps)
    slots = sorted(plan["slots"], key=lambda s: s["start"])
    if not slots:
        die("plan has no slots")
    if abs(slots[0]["start"] - t0) > 0.01 or abs(slots[-1]["end"] - t1) > 0.01:
        die("slots must cover audio.start .. audio.end exactly")
    for p_, c_ in zip(slots, slots[1:]):
        if abs(p_["end"] - c_["start"]) > 0.01:
            die(f"gap or overlap between {p_['id']} and {c_['id']}")
    for s in slots:
        if s.get("clip") and not os.path.isabs(s["clip"]):
            s["clip"] = str((plan_path.parent / s["clip"]).resolve())
    Fb = [0] + [_q(s["end"] - t0, fps) for s in slots[:-1]] + [total_f]
    d = [0] * (len(slots) + 1)  # d[i] = transition frames at boundary i (between slot i-1 and slot i)
    for i in range(1, len(slots)):
        tr = slots[i].get("transition_in") or {"type": "cut"}
        if tr.get("type") in ("dissolve", "fadeblack"):
            df = 2 * int(round(float(tr.get("seconds", 0.5)) * fps / 2))
            lim = min(Fb[i] - Fb[i - 1], Fb[i + 1] - Fb[i]) - 2
            d[i] = max(0, min(df, lim - (lim % 2)))
    out = a.out
    if a.audio == "pcm" and not out.lower().endswith(".mov"):
        out = str(Path(out).with_suffix(".mov"))
        warn(f"PCM audio needs .mov - writing {out}")
    cache = Path(a.cache or (Path(out).resolve().parent / ".lucifer_cache"))
    cache.mkdir(parents=True, exist_ok=True)
    t_start = time.time()
    say(f"render {mode}{' PREVIEW' if preview else ''} {W}x{H}@{fps} (work {wW}x{wH})  {len(slots)} slots  {fmt_t(total)}")
    segs = []
    for i, s in enumerate(slots):
        frames = (Fb[i + 1] - Fb[i]) + d[i] // 2 + d[i + 1] // 2
        if frames <= 0:
            die(f"slot {s['id']} is too short after frame rounding")
        if a.dry_run:
            segs.append((cache / f"{s['id']}.mp4", frames))
            continue
        seg = _segment(s, frames, wW, wH, fps, cache, preview, a.allow_missing)
        segs.append((seg, frames))
        say(f"  segment {i + 1}/{len(slots)} {s['id']} {frames} frames{'  (no clip: blank)' if not s.get('clip') else ''}")
    runs = []
    cur = [segs[0]]
    for i in range(1, len(slots)):
        if d[i] > 0:
            runs.append(cur)
            cur = [segs[i]]
        else:
            cur.append(segs[i])
    runs.append(cur)
    run_files = []
    for k, rr in enumerate(runs):
        exp = sum(fr for _, fr in rr)
        if len(rr) == 1 or a.dry_run:
            run_files.append((rr[0][0], exp))
            continue
        tag = sha([str(p) for p, _ in rr])
        lst = cache / f"run_{k}_{tag}.txt"
        lst.write_text("".join(f"file '{_concat_escape(p)}'\n" for p, _ in rr))
        rf = cache / f"run_{k}_{tag}.mp4"
        run(ffbase() + ["-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(rf)])
        got = count_frames(rf)
        if got is not None and got != exp:
            warn(f"run {k}: stream copy gave {got} frames, expected {exp}; re-encoding that run")
            run(ffbase() + ["-f", "concat", "-safe", "0", "-i", str(lst), "-frames:v", str(exp), "-c:v", "libx264",
                            "-preset", "veryfast", "-crf", "12", "-pix_fmt", "yuv420p", str(rf)])
        run_files.append((rf, exp))
    inputs = []
    for rf, _ in run_files:
        inputs += ["-i", str(rf)]
    ai = len(run_files)
    inputs += ["-ss", f"{t0:.6f}", "-t", f"{total:.6f}", "-i", song]
    chain = []
    label = "[0:v]"
    for k, bi in enumerate([i for i in range(1, len(slots)) if d[i] > 0], start=1):
        tr = slots[bi].get("transition_in") or {}
        kind = "fadeblack" if tr.get("type") == "fadeblack" else "fade"
        off = (Fb[bi] - d[bi] // 2) / fps
        chain.append(f"{label}[{k}:v]xfade=transition={kind}:duration={d[bi] / fps:.6f}:offset={off:.6f}[x{k}]")
        label = f"[x{k}]"
    post = []
    fi = 0.0 if a.no_fades else float(plan.get("fade_in_from_black", 0) or 0)
    fo = 0.0 if a.no_fades else float(plan.get("fade_out_to_black", 0) or 0)
    if fi > 0:
        post.append(f"fade=t=in:st=0:d={fi:.3f}")
    if fo > 0:
        post.append(f"fade=t=out:st={max(0.0, total - fo):.6f}:d={fo:.3f}")
    grade = a.grade or plan.get("grade", "none")
    if grade not in GRADES:
        die(f"unknown grade '{grade}'. Options: {', '.join(GRADES)}")
    if GRADES[grade]:
        post.append(GRADES[grade])
    if (wW, wH) != (W, H):
        post.append(f"scale={W}:{H}:flags=lanczos")
        sh = float(plan.get("sharpen", 0.5) if a.sharpen is None else a.sharpen)
        if sh > 0:
            post.append(f"unsharp=lx=5:ly=5:la={sh:.2f}:cx=5:cy=5:ca=0")
    grain = int(plan.get("grain", 0) if a.grain is None else a.grain)
    if grain > 0 and not preview:
        post.append(f"noise=c0s={grain}:c0f=t")
    post += ["setsar=1", "format=yuv420p"]
    chain.append(f"{label}{','.join(post)}[vout]")
    au = plan["audio"]
    afl = []
    if float(au.get("fade_in", 0) or 0) > 0:
        afl.append(f"afade=t=in:st=0:d={float(au['fade_in']):.3f}")
    if float(au.get("fade_out", 0) or 0) > 0:
        afl.append(f"afade=t=out:st={max(0.0, total - float(au['fade_out'])):.6f}:d={float(au['fade_out']):.3f}")
    amap = f"{ai}:a:0"
    if afl:
        chain.append(f"[{ai}:a]{','.join(afl)}[aout]")
        amap = "[aout]"
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    if preview:
        venc = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "26", "-pix_fmt", "yuv420p"]
        aenc = ["-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-ac", "2"]
    else:
        big = W * H >= 3840 * 2160
        preset = {"fast": "veryfast", "balanced": "medium", "best": "slow"}[a.speed]
        venc = ["-c:v", "libx264", "-preset", preset, "-tune", "film", "-crf", str(a.crf),
                "-maxrate", "60M" if big else "16M", "-bufsize", "120M" if big else "32M",
                "-profile:v", "high", "-pix_fmt", "yuv420p", "-g", str(max(1, fps // 2)), "-bf", "2",
                "-flags", "+cgop", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
        aenc = ["-c:a", "pcm_s24le", "-ac", "2"] if a.audio == "pcm" else \
            ["-c:a", "aac", "-b:a", "384k", "-ar", "48000", "-ac", "2"]
    cmd = ffbase() + inputs + ["-filter_complex", ";".join(chain), "-map", "[vout]", "-map", amap] + venc + aenc + \
        ["-t", f"{total:.6f}", "-movflags", "+faststart",
         "-metadata", f"title={plan.get('title', '')}", "-metadata", f"artist={plan.get('artist', ARTIST)}",
         "-metadata", f"comment={AI_NOTE}", out]
    if a.dry_run:
        say(_cmdline(cmd))
        return
    took = run_progress(cmd, total, "encode")
    size_mb = os.path.getsize(out) / 1e6
    log = {"tool": VERSION, "plan": str(plan_path), "out": os.path.abspath(out), "preview": preview,
           "canvas": [W, H, fps], "work": [wW, wH], "frames": total_f, "seconds": round(total, 4),
           "audio": a.audio, "grade": grade, "transitions": {slots[i]["id"]: d[i] for i in range(1, len(slots)) if d[i]},
           "encode_seconds": round(took, 1), "total_seconds": round(time.time() - t_start, 1),
           "ffmpeg": T.version, "command": [str(c) for c in cmd]}
    write_json(str(out) + ".render.json", log)
    for f in cache.glob("run_*"):
        f.unlink(missing_ok=True)
    say(f"done in {time.time() - t_start:.0f}s: {out}  ({size_mb:.1f} MB)")


# ============================================================================ qa

def _scan_video(path, vd):
    """One decode pass: black stretches + frozen stretches."""
    err = subprocess.run([T.ffmpeg, "-hide_banner", "-nostdin", "-i", str(path), "-map", "0:v:0", "-an", "-vf",
                          "scale=480:-2,blackdetect=d=0.5:pix_th=0.10,gblur=sigma=2,freezedetect=n=0.002:d=4",
                          "-f", "null", "-"], capture_output=True, text=True).stderr
    blacks = [(float(s), float(e)) for s, e in re.findall(r"black_start:\s*([\d.]+)\s+black_end:\s*([\d.]+)", err)]
    freezes = []
    cur = None
    for kind, val in re.findall(r"freeze_(start|end):\s*([\d.]+)", err):
        if kind == "start":
            cur = float(val)
        elif cur is not None:
            freezes.append((cur, float(val)))
            cur = None
    if cur is not None:
        freezes.append((cur, vd))
    return blacks, freezes


def _xcorr_lag_ms(ref, out, sr):
    import numpy as np
    n = min(len(ref), len(out))
    if n < sr:
        return None, None
    r = ref[:n] - ref[:n].mean()
    o = out[:n] - out[:n].mean()
    N = 1 << (2 * n - 1).bit_length()
    c = np.fft.irfft(np.fft.rfft(o, N) * np.conj(np.fft.rfft(r, N)), N)
    ml = int(0.5 * sr)
    cand = np.concatenate([c[-ml:], c[:ml + 1]])
    lags = np.arange(-ml, ml + 1)
    i = int(np.argmax(cand))
    peak = float(cand[i] / (np.sqrt((r * r).sum() * (o * o).sum()) + 1e-12))
    return float(lags[i]) / sr * 1000.0, peak


def contact_sheet(path, out, dur, vertical):
    cols, rows = (8, 3) if vertical else (6, 4)
    tw = 270 if vertical else 480
    n = cols * rows
    with tempfile.TemporaryDirectory() as td:
        prev = None
        for k in range(n):
            f = os.path.join(td, f"f{k:03d}.jpg")
            run(ffbase() + ["-ss", f"{dur * (k + 0.5) / n:.3f}", "-i", str(path), "-map", "0:v:0", "-frames:v", "1",
                            "-vf", f"scale={tw}:-2", "-q:v", "3", f], check=False)
            if not os.path.exists(f) and prev:
                shutil.copy(prev, f)
            prev = f if os.path.exists(f) else prev
        run(ffbase() + ["-framerate", "1", "-i", os.path.join(td, "f%03d.jpg"), "-vf",
                        f"tile={cols}x{rows}:padding=4:margin=4:color=black", "-frames:v", "1", "-q:v", "3", str(out)])
    return out


def cmd_qa(a):
    find_tools()
    path = a.video
    info = probe(path)
    v, au = info.get("video"), info.get("audio")
    checks = []

    def add(name, status, detail):
        checks.append({"check": name, "status": status, "detail": detail})

    rlog = {}
    if os.path.exists(str(path) + ".render.json"):
        rlog = read_json(str(path) + ".render.json")
    plan_path = a.plan or rlog.get("plan")
    plan = read_json(plan_path) if plan_path and os.path.exists(plan_path) else None
    song = a.song or (plan or {}).get("song")
    preview = bool(a.preview or rlog.get("preview"))
    exp_dur, t0 = None, 0.0
    if plan:
        t0 = float(plan["audio"]["start"])
        exp_dur = float(plan["audio"]["end"]) - t0
    elif song:
        exp_dur = probe(song)["duration"]
    vd = video_duration(info) if v else 0.0
    fps = (v or {}).get("fps") or 24.0
    if exp_dur is not None:
        tol = max(1.0 / fps, 0.05)
        diff = info["duration"] - exp_dur
        add("length", "PASS" if abs(diff) <= tol else "FAIL",
            f"{info['duration']:.3f} s vs song window {exp_dur:.3f} s ({diff * 1000:+.0f} ms)")
        if v:
            dv = vd - exp_dur
            add("picture length", "PASS" if abs(dv) <= tol else "WARN", f"video stream {vd:.3f} s ({dv * 1000:+.0f} ms)")
    if not v:
        add("video stream", "FAIL", "no video stream")
    else:
        if plan:
            W, H = (rlog.get("canvas") or [plan["canvas"]["width"], plan["canvas"]["height"]])[:2]
            if preview and not rlog.get("canvas"):
                W, H = work_res(W, H, True)
            ok = (v["width"], v["height"]) == (W, H)
            add("resolution", "PASS" if ok else "FAIL",
                f"{v['width']}x{v['height']} (expected {W}x{H}{', preview' if preview else ''})")
        else:
            add("resolution", "INFO", f"{v['width']}x{v['height']}")
        exp_fps = (plan or {}).get("canvas", {}).get("fps")
        fps_ok = abs(fps - exp_fps) < 0.01 if exp_fps else abs(fps - round(fps)) < 0.01
        add("frame rate", "PASS" if fps_ok else "WARN", f"{fps:.3f} fps")
        add("video codec", "PASS" if v.get("codec") in ("h264", "hevc", "prores", "vp9", "av1") else "WARN",
            f"{v.get('codec')} {v.get('pix_fmt') or ''}")
    if not au:
        add("audio stream", "FAIL", "no audio - the song is missing")
    else:
        add("audio format", "PASS" if au["sample_rate"] == 48000 and au["channels"] == 2 else "WARN",
            f"{au['codec']} {au['sample_rate']} Hz, {au['channels']} ch")
    if au and song and os.path.exists(song):
        lo = ebur128(path)
        lr = ebur128(song, t0 if t0 > 0 else None, exp_dur if plan else None)
        if "integrated_lufs" in lo and "integrated_lufs" in lr:
            dl = lo["integrated_lufs"] - lr["integrated_lufs"]
            faded = bool(plan and (plan["audio"].get("fade_in") or plan["audio"].get("fade_out")))
            tol = 1.0 if (faded or preview) else 0.5  # fades and the preview's lighter AAC cost a little
            add("loudness = master", "PASS" if abs(dl) <= tol else "FAIL",
                f"{lo['integrated_lufs']:.2f} LUFS vs master {lr['integrated_lufs']:.2f} LUFS ({dl:+.2f} LU)")
        if "true_peak_dbtp" in lo:
            add("true peak", "PASS" if lo["true_peak_dbtp"] <= 0.0 else "WARN", f"{lo['true_peak_dbtp']:.2f} dBTP")
        if have_numpy():
            span = exp_dur or vd
            seg_start = 2.0 if span > 12 else 0.0
            seg_len = min(30.0, max(1.0, span - seg_start - 1.5))
            ref = decode_mono(song, 8000, t0 + seg_start, seg_len)
            got = decode_mono(path, 8000, seg_start, seg_len)
            lag, corr = _xcorr_lag_ms(ref, got, 8000)
            if lag is not None:
                st = "PASS" if abs(lag) <= 2.0 and corr > 0.9 else ("WARN" if abs(lag) <= 20.0 and corr > 0.5 else "FAIL")
                add("audio is the master, in sync", st, f"offset {lag:+.2f} ms, match {corr:.3f}")
    if v:
        fi = float((plan or {}).get("fade_in_from_black", 0) or 0)
        fo = float((plan or {}).get("fade_out_to_black", 0) or 0)
        blacks, frozen = _scan_video(path, vd)
        bad = [(s, e) for s, e in blacks if not ((fi > 0 and s <= fi + 0.25) or (fo > 0 and e >= vd - fo - 0.25))]
        add("black gaps", "PASS" if not bad else "FAIL",
            "none" if not bad else ", ".join(f"{fmt_t(s)}-{fmt_t(e)}" for s, e in bad[:6]))
        add("frozen picture (>4 s)", "PASS" if not frozen else "WARN",
            "none" if not frozen else ", ".join(f"{fmt_t(s)}-{fmt_t(e)}" for s, e in frozen[:6]))
    if a.loop and v:
        s = seam_ssim(path)
        add("loop seam", "PASS" if (s or 0) >= 0.85 else "WARN", f"SSIM last->first frame {s}")
    sheet = None
    if v and not a.no_sheet:
        sheet = a.sheet or str(Path(path).with_suffix("")) + "_contact.jpg"
        contact_sheet(path, sheet, vd, v["height"] > v["width"])
        add("contact sheet", "INFO", f"{sheet}  <- look at it: no text, logos, warped hands/faces, no AI-demo look")
    worst = "PASS"
    for c in checks:
        if c["status"] == "FAIL":
            worst = "FAIL"
        elif c["status"] == "WARN" and worst != "FAIL":
            worst = "WARN"
    rep = {"file": os.path.abspath(path), "result": worst, "checks": checks, "contact_sheet": sheet, "tool": VERSION}
    out = a.out or str(Path(path).with_suffix("")) + "_qa.json"
    write_json(out, rep)
    say(f"QA {Path(path).name}: {worst}")
    for c in checks:
        say(f"  [{c['status']:4s}] {c['check']:28s} {c['detail']}")
    say("  manual: watch it once at full size; every cut and event should land on the music")
    say(f"-> {out}")
    sys.exit(1 if worst == "FAIL" else 0)


# ============================================================================ stills / info

def cmd_stills(a):
    find_tools()
    info = probe(a.video)
    v = info.get("video") or die("no video stream")
    dur = video_duration(info)
    outdir = Path(a.out)
    outdir.mkdir(parents=True, exist_ok=True)
    n_cand = max(a.count * 4, 16)
    times = [dur * (0.04 + 0.92 * i / (n_cand - 1)) for i in range(n_cand)]
    scored = []
    if have_numpy():
        import numpy as np
        h = int(round(640 * v["height"] / v["width"] / 2) * 2)
        for t in times:
            raw = run(ffbase() + ["-ss", f"{t:.3f}", "-i", a.video, "-map", "0:v:0", "-frames:v", "1",
                                  "-vf", f"scale=640:{h},format=gray", "-f", "rawvideo", "-"], binary=True).stdout
            if len(raw) < 640 * h:
                continue
            img = np.frombuffer(raw, np.uint8)[: 640 * h].reshape(h, 640).astype(np.float32)
            lap = img[1:-1, 2:] + img[1:-1, :-2] + img[2:, 1:-1] + img[:-2, 1:-1] - 4 * img[1:-1, 1:-1]
            mean = float(img.mean())
            penalty = 0.3 if mean < 18 or mean > 235 else 1.0  # skip near-black or blown-out frames
            scored.append((float(lap.var()) * penalty, t))
        scored.sort(reverse=True)
    else:
        scored = [(0.0, t) for t in times]
    picks = []
    min_gap = dur / (a.count * 2.0)
    for _sc, t in scored:
        if all(abs(t - p) >= min_gap for p in picks):
            picks.append(t)
        if len(picks) >= a.count:
            break
    picks.sort()
    vertical = v["height"] > v["width"]
    for k, t in enumerate(picks, 1):
        full = outdir / f"still_{k:02d}_{t:07.2f}s.jpg"
        run(ffbase() + ["-ss", f"{t:.3f}", "-i", a.video, "-map", "0:v:0", "-frames:v", "1", "-q:v", "2", str(full)])
        if not vertical:
            run(ffbase() + ["-ss", f"{t:.3f}", "-i", a.video, "-map", "0:v:0", "-frames:v", "1", "-vf",
                            "scale=1280:720:force_original_aspect_ratio=increase:flags=lanczos,crop=1280:720",
                            "-q:v", "2", str(outdir / f"thumb_{k:02d}_1280x720.jpg")])
        say(f"  {full.name}")
    say(f"-> {outdir}   (thumbnails stay text-free: Canon's rule)")


def cmd_info(a):
    find_tools()
    print(json.dumps(probe(a.file), indent=2))


# ============================================================================ main

def main(argv=None):
    ap = argparse.ArgumentParser(prog="lucifer_video.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("doctor", help="check the toolchain; --fix installs what is missing")
    p.add_argument("--fix", action="store_true", help="pip-install imageio-ffmpeg and numpy into ./pylib")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("analyze", help="tempo, bar grid, sections, hook, drop-outs")
    p.add_argument("song")
    p.add_argument("--out")
    p.add_argument("--png", action="store_true", help="also draw a section map next to the JSON")
    p.add_argument("--bpm", type=float, help="known BPM (skips half/double-time guessing)")
    p.add_argument("--downbeat", type=float, help="time (s) of any bar '1' if the automatic downbeat is off")
    p.add_argument("--bpm-min", type=float, default=60.0)
    p.add_argument("--bpm-max", type=float, default=180.0)
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("plan", help="bar-aligned edit plan")
    p.add_argument("analysis")
    p.add_argument("--mode", choices=["background", "video", "short"], required=True)
    p.add_argument("--song", help="defaults to the file named in the analysis")
    p.add_argument("--title")
    p.add_argument("--out")
    p.add_argument("--fps", type=int, default=24)
    p.add_argument("--hd", action="store_true", help="1920x1080 canvas instead of 4K")
    p.add_argument("--grade", default="witnessed", help=f"one of: {', '.join(GRADES)}")
    p.add_argument("--cut-bars", type=int, help="bars per shot for every section (default: by tempo and section)")
    p.add_argument("--max-scene-bars", type=int, default=16, help="background: split longer sections")
    p.add_argument("--xfade-beats", type=float, default=4, help="background: dissolve length in beats")
    p.add_argument("--dissolve-sections", action="store_true", help="video: dissolve where the section changes")
    p.add_argument("--start", type=float, help="short: window start (s)")
    p.add_argument("--end", type=float, help="short: window end (s)")
    p.add_argument("--bars", type=int, help="short: window length in bars")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("shotlist", help="Markdown shot list + generation budget for Canon's review")
    p.add_argument("plan")
    p.add_argument("--takes", type=int, default=2)
    p.add_argument("--out")
    p.set_defaults(func=cmd_shotlist)

    p = sub.add_parser("assign", help="clips into slots: s03=clip.mp4  C=hook_loop.mp4  --from-dir clips/")
    p.add_argument("plan")
    p.add_argument("pairs", nargs="*")
    p.add_argument("--from-dir", help="match files named s01*.mp4 / C*.mp4 (a *_pick or *_loop file wins)")
    p.add_argument("--in-order", action="store_true", help="with --from-dir: fill empty slots with the files "
                   "sorted by name, one file per slot (per scene in background mode)")
    p.add_argument("--overwrite", action="store_true")
    p.set_defaults(func=cmd_assign)

    p = sub.add_parser("loop", help="make a seamless loop from one clip")
    p.add_argument("clip")
    p.add_argument("--out")
    p.add_argument("--xfade", type=float, default=1.0, help="crossfade seconds (default 1.0)")
    p.add_argument("--method", choices=["crossfade", "pingpong"], default="crossfade")
    p.set_defaults(func=cmd_loop)

    p = sub.add_parser("frame", help="grab a frame: --at first | last | <seconds>")
    p.add_argument("clip")
    p.add_argument("--at", default="last")
    p.add_argument("--out")
    p.set_defaults(func=cmd_frame)

    p = sub.add_parser("render", help="plan + clips + song -> video")
    p.add_argument("plan")
    p.add_argument("--out", required=True)
    p.add_argument("--preview", action="store_true", help="fast 720p check render")
    p.add_argument("--allow-missing", action="store_true", help="dark frames for empty slots (drafts)")
    p.add_argument("--audio", choices=["aac", "pcm"], default="aac", help="pcm = bit-exact master in .mov")
    p.add_argument("--speed", choices=["fast", "balanced", "best"], default="balanced")
    p.add_argument("--crf", type=int, default=18)
    p.add_argument("--grade", help="override the plan's grade")
    p.add_argument("--grain", type=int, help="override grain (0 = off)")
    p.add_argument("--sharpen", type=float, help="override sharpening after the 4K upscale (0 = off)")
    p.add_argument("--no-fades", action="store_true")
    p.add_argument("--cache")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_render)

    p = sub.add_parser("qa", help="automated checks + contact sheet")
    p.add_argument("video")
    p.add_argument("--plan")
    p.add_argument("--song")
    p.add_argument("--loop", action="store_true", help="also check the loop seam")
    p.add_argument("--preview", action="store_true")
    p.add_argument("--sheet")
    p.add_argument("--no-sheet", action="store_true")
    p.add_argument("--out")
    p.set_defaults(func=cmd_qa)

    p = sub.add_parser("stills", help="sharpest frames for thumbnails / covers")
    p.add_argument("video")
    p.add_argument("--count", type=int, default=6)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_stills)

    p = sub.add_parser("info", help="what ffmpeg sees in a file")
    p.add_argument("file")
    p.set_defaults(func=cmd_info)

    a = ap.parse_args(argv)
    a.func(a)


if __name__ == "__main__":
    main()
