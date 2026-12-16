"""Synthetic test media with known ground truth: songs (tempo, downbeat, sections,
bass drop-outs) and Grok-like clips. Deterministic; needs numpy + ffmpeg."""
from __future__ import annotations

import subprocess
import wave
from pathlib import Path

import numpy as np

SR = 48000
DEFAULT_FORM = [("intro", 8), ("verse", 8), ("build", 4), ("hook", 8), ("break", 4),
                ("verse", 8), ("hook", 8), ("outro", 4)]
# A minor: Am F C G (bass roots, Hz) and chord qualities
ROOTS = [55.0, 43.65, 65.41, 49.0]
MINOR = [True, False, False, False]


def _env(n, attack, decay, sr=SR):
    t = np.arange(n) / sr
    a = np.minimum(1.0, t / max(attack, 1e-4))
    return _fade(a * np.exp(-t / decay))


def _bright(rng, n):
    """Noise for cymbals and snares: a band around 6-18 kHz, like real ones (not up to Nyquist)."""
    x = rng.standard_normal(n + 2)
    return (x[2:] - x[:-2]) / 2.0


def _fade(sig, ms=15.0):
    """Release ramp: real instruments do not stop with a click (a click is an onset)."""
    k = min(len(sig), int(ms / 1000.0 * SR))
    if k > 1:
        sig = sig.copy()
        sig[-k:] *= np.linspace(1.0, 0.0, k)
    return sig


def _kick(rng):
    n = int(0.6 * SR)
    t = np.arange(n) / SR
    f = 48 + 80 * np.exp(-t / 0.035)
    body = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t / 0.2)
    click = rng.standard_normal(n) * np.exp(-t / 0.002) * 0.3
    return _fade(0.9 * (body + click), 60)


def _snare(rng):
    n = int(0.35 * SR)
    t = np.arange(n) / SR
    nz = _bright(rng, n) * 0.5
    return _fade(0.45 * (nz * np.exp(-t / 0.11) + 0.6 * np.sin(2 * np.pi * 185 * t) * np.exp(-t / 0.06)), 40)


def _hat(rng, amp=0.12):
    n = int(0.08 * SR)
    t = np.arange(n) / SR
    nz = 1.4 * _bright(rng, n)
    return _fade(amp * nz * np.exp(-t / 0.025) / 2.0, 20)


def _crash(rng):
    n = int(2.5 * SR)
    t = np.arange(n) / SR
    return _fade(0.22 * _bright(rng, n) * np.exp(-t / 0.9), 400)


def _add(buf, start_s, sig, gain=1.0):
    i = int(round(start_s * SR))
    if i >= len(buf) or i + len(sig) <= 0:
        return
    j = min(len(buf), i + len(sig))
    k0 = max(0, -i)
    buf[max(0, i):j] += gain * sig[k0:j - i]


def make_song(path, bpm=80.0, form=None, pickup_beats=1, swing=0.5, halftime=False, tail_s=2.5,
              holes=True, seed=7):
    """Write a 48 kHz 24-bit stereo WAV. Returns ground truth."""
    rng = np.random.default_rng(seed)
    form = form or DEFAULT_FORM
    beat = 60.0 / bpm
    bar = 4 * beat
    d0 = pickup_beats * beat
    nbars = sum(n for _, n in form)
    dur = d0 + nbars * bar + tail_s
    mix = np.zeros(int(dur * SR) + SR)
    kick, snare, crash = _kick(rng), _snare(rng), _crash(rng)
    truth = {"bpm": bpm, "beat": beat, "bar": bar, "first_downbeat": d0, "sections": [], "holes": [],
             "duration": None, "pickup": pickup_beats > 0}
    b = 0
    if pickup_beats:  # pickup: a hat and a soft pad swell
        _add(mix, 0.0, _hat(rng, 0.06))
    for label, n in form:
        truth["sections"].append({"label": label, "bar_start": b, "bars": n, "start": d0 + b * bar})
        for k in range(n):
            bi = b + k
            t_bar = d0 + bi * bar
            root = ROOTS[bi % 4]
            minor = MINOR[bi % 4]
            loud = {"intro": 0.5, "verse": 0.8, "build": 0.85, "hook": 1.0, "break": 0.45, "outro": 0.5}[label]
            # pad: chord a few octaves up, slow attack
            n_bar = int(bar * SR)
            t = np.arange(n_bar + int(1.2 * SR)) / SR
            envp = np.minimum(1, t / 0.4) * np.where(t < bar, 1.0, np.exp(-(t - bar) / 0.25))
            third = 2 ** (3 / 12) if minor else 2 ** (4 / 12)
            pad = sum(np.sin(2 * np.pi * root * 4 * r * (1 + det) * t)
                      for r in (1, third, 2 ** (7 / 12)) for det in (-0.003, 0.003))
            _add(mix, t_bar, _fade(0.035 * loud * pad * envp, 50))
            has_drums = label in ("verse", "build", "hook")
            has_bass = label in ("verse", "build", "hook")
            if k == 0 and label in ("verse", "hook", "outro"):
                _add(mix, t_bar, crash, 1.0 if label == "hook" else 0.6)
            for bt in range(4):
                tb = t_bar + bt * beat
                hole = holes and label == "hook" and k in (3, 7) and bt == 3
                if hole:
                    truth["holes"].append(round(tb, 4))
                if has_bass and not hole:
                    nb_ = int(beat * SR)
                    tt = np.arange(nb_) / SR
                    env = (1 - 0.4 * np.minimum(1, tt / beat)) * np.minimum(1, tt / 0.005)
                    bass = np.sin(2 * np.pi * root * tt) + 0.35 * np.sin(2 * np.pi * 2 * root * tt)
                    _add(mix, tb, _fade(0.42 * loud * bass * env, 8))
                if has_drums and not hole:
                    if halftime:
                        if bt == 0:
                            _add(mix, tb, kick, loud)
                        if bt == 2:
                            _add(mix, tb, snare, loud)
                    else:
                        if bt in (0, 2):
                            _add(mix, tb, kick, loud)
                        if bt == 1:
                            _add(mix, tb + 0.5 * beat, kick, 0.6 * loud)
                        if bt in (1, 3):
                            _add(mix, tb, snare, loud)
                if label != "break":
                    hat_amp = 0.10 if label in ("intro", "outro") else 0.13
                    _add(mix, tb, _hat(rng, hat_amp))
                    _add(mix, tb + swing * beat, _hat(rng, 0.7 * hat_amp))
                if label == "build" and k == n - 1:
                    _add(mix, tb + 0.5 * beat, snare, 0.5 * loud)
                if label == "hook":  # lead line
                    nl = int(0.9 * beat * SR)
                    tt = np.arange(nl) / SR
                    f = root * 8 * [1, 2 ** (3 / 12), 2 ** (7 / 12), 2 ** (10 / 12)][(bi + bt) % 4]
                    lead = np.sin(2 * np.pi * f * tt * (1 + 0.003 * np.sin(2 * np.pi * 5 * tt)))
                    _add(mix, tb, 0.09 * lead * _env(nl, 0.01, 0.4))
            if label == "build":  # riser
                nr = int(bar * SR)
                tt = np.arange(nr) / SR
                ramp = (k + tt / bar) / n
                _add(mix, t_bar, 0.12 * ramp * _bright(rng, nr))
        b += n
    mix = mix[: int(dur * SR)]
    # room tone: a real master is never digital silence between the notes
    white = rng.standard_normal(len(mix))
    warm = np.convolve(white, np.exp(-np.arange(64) / 8.0), "same")
    hiss = 0.5 * white + warm / np.std(warm)
    mix = mix / (np.abs(mix).max() + 1e-9)
    mix = (mix + 10 ** (-66 / 20) * hiss / np.std(hiss)) * 10 ** (-1 / 20)
    left = mix
    right = np.concatenate([np.zeros(12), mix[:-12]]) * 0.97 + 0.03 * mix  # a little width
    st = np.stack([left, right], axis=1)
    _write_wav24(path, st)
    truth["duration"] = len(mix) / SR
    return truth


def _write_wav24(path, st):
    x = np.clip(st, -1, 1)
    ints = np.round(x * 8388607).astype("<i4")
    b = ints.reshape(-1).view(np.uint8).reshape(-1, 4)[:, :3].tobytes()
    with wave.open(str(path), "wb") as w:
        w.setnchannels(st.shape[1])
        w.setsampwidth(3)
        w.setframerate(SR)
        w.writeframes(b)


def make_clip(path, ffmpeg="ffmpeg", w=1280, h=720, fps=24, dur=6.0, kind="testsrc2", hue=0, audio=True):
    """A Grok-like clip: lavfi picture + a 1 kHz tone that must never reach the final render."""
    src = {"testsrc2": f"testsrc2=size={w}x{h}:rate={fps}",
           "gradients": f"gradients=size={w}x{h}:rate={fps}:speed=0.015:seed=3",
           "mandelbrot": f"mandelbrot=size={w}x{h}:rate={fps}"}[kind]
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", src]
    if audio:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000"]
    vf = f"hue=h={hue}" if hue else "null"
    cmd += ["-t", f"{dur}", "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-pix_fmt", "yuv420p"]
    if audio:
        cmd += ["-c:a", "aac", "-b:a", "128k", "-shortest"]
    cmd += [str(path)]
    subprocess.run(cmd, check=True)
    return path


if __name__ == "__main__":
    import json
    import sys
    out = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    out.mkdir(parents=True, exist_ok=True)
    tr = make_song(out / "song80.wav", 80.0)
    print(json.dumps({k: v for k, v in tr.items() if k != "sections"}, indent=1))
