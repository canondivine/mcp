#!/usr/bin/env python3
"""
imagine_api.py - optional xAI API helper for Canon Divine's videos (Lucifer, Grok Bot).

Use it only when the Grok Bot's built-in video tool is not enough: native 1080p,
a perfect loop (same first and last frame), pinned keyframes, many reference images,
or extending a clip. Every call COSTS MONEY on Canon's xAI account, so:

  * without --yes it only prints the cost estimate and exits (code 2): ask Canon first;
  * --dry-run shows the exact request and sends nothing;
  * the key comes from the XAI_API_KEY environment variable (put it in the Grok Bot
    Vault) and is never printed or written to a file.

It generates and downloads clips. It never uploads or publishes anything anywhere.

  python3 imagine_api.py estimate --duration 8 --count 14
  python3 imagine_api.py video --image still.png --loop --duration 10 --resolution 1080p \\
      --prompt "Slow push in. Mist drifts across the water. Sound: low wind." \\
      --out clips/C_take1.mp4 --yes
  python3 imagine_api.py extend --video clips/s04_take1.mp4 --duration 6 --prompt "..." --out ... --yes
  python3 imagine_api.py status <request_id> --out clips/s04_take1.mp4

Standard library only (Python 3.8+). Docs: https://docs.x.ai (video generation).
"""
from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

VERSION = "1.0.0"
BASE_URL = "https://api.x.ai/v1"
DEFAULT_MODEL = "grok-imagine-video-1.5"
# USD per generated second - an ESTIMATE from xAI's published pricing (Dec 2026); check docs.x.ai first.
PRICE_PER_S = {"grok-imagine-video": 0.05, "grok-imagine-video-1.5": 0.08, "grok-imagine-video-1.5-lite": 0.02}
ASPECTS = ["16:9", "9:16", "1:1", "4:3", "3:4", "3:2", "2:3", "21:9", "5:2"]
UA = f"lucifer-imagine/{VERSION}"


def die(msg, code=2):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(code)


def say(msg=""):
    print(msg, flush=True)


# ------------------------------------------------------------------ inputs

def media_ref(value: str) -> dict:
    """A local image becomes a base64 data URL; an https URL or an xAI file id is passed through."""
    if value.startswith(("http://", "https://", "data:")):
        return {"url": value}
    if value.startswith("file-") and not os.path.exists(value):
        return {"file_id": value}
    p = Path(value)
    if not p.is_file():
        die(f"image not found: {value}")
    if p.stat().st_size > 25 * 1024 * 1024:
        die(f"{p.name} is over 25 MiB (xAI's limit per image)")
    mime = mimetypes.guess_type(p.name)[0] or "image/png"
    if mime not in ("image/png", "image/jpeg", "image/webp"):
        die(f"{p.name}: use PNG, JPEG or WebP")
    return {"url": f"data:{mime};base64,{base64.b64encode(p.read_bytes()).decode('ascii')}"}


def redact(obj):
    """The request as it is safe to print or store: data URLs shortened."""
    if isinstance(obj, dict):
        return {k: redact(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    if isinstance(obj, str) and obj.startswith("data:") and len(obj) > 80:
        return obj[:40] + f"...<{len(obj)} chars>"
    return obj


def estimate(model: str, seconds: float, count: int = 1):
    rate = PRICE_PER_S.get(model)
    return None if rate is None else round(rate * seconds * count, 2)


def cost_line(model, seconds, count=1):
    e = estimate(model, seconds, count)
    if e is None:
        return f"{model}: no price on file - check docs.x.ai pricing before running"
    return f"{model}: {count} x {seconds:g} s = about ${e:.2f} (estimate from published per-second prices)"


# ------------------------------------------------------------------ http

class Api:
    def __init__(self, base_url: str, dry_run: bool = False):
        self.base = base_url.rstrip("/")
        self.dry = dry_run
        self.key = os.environ.get("XAI_API_KEY", "").strip()
        if not self.key and not dry_run:
            die("XAI_API_KEY is not set. Put the key in the Grok Bot Vault as XAI_API_KEY (never in a file or chat).")

    def _req(self, method, path, body=None, timeout=60):
        url = f"{self.base}{path}"
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self.key}")
        req.add_header("User-Agent", UA)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return json.loads(r.read().decode() or "{}")
            except urllib.error.HTTPError as e:
                text = e.read().decode(errors="replace")[:600]
                if e.code in (429, 500, 502, 503, 504) and attempt < 3 and method == "GET":
                    time.sleep(2 * (attempt + 1))
                    continue
                if e.code in (401, 403):
                    die(f"xAI refused the key (HTTP {e.code}). Check XAI_API_KEY in the Vault and the account's credits.")
                die(f"xAI API error HTTP {e.code} on {path}: {text}")
            except urllib.error.URLError as e:
                if attempt < 3 and method == "GET":
                    time.sleep(2 * (attempt + 1))
                    continue
                die(f"cannot reach {self.base}: {e.reason}")
        die("xAI API did not answer")

    def start(self, path, body):
        if self.dry:
            say(f"DRY RUN - would POST {self.base}{path}")
            say(json.dumps(redact(body), indent=2))
            return None
        res = self._req("POST", path, body)
        rid = res.get("request_id")
        if not rid:
            die(f"no request_id in the answer: {json.dumps(res)[:300]}")
        return rid

    def poll(self, rid, every=5.0, timeout=1200.0):
        t0 = time.time()
        last = None
        while True:
            res = self._req("GET", f"/videos/{rid}")
            st = res.get("status")
            pr = res.get("progress")
            line = f"  {st}{f' {pr}%' if pr is not None else ''}  {time.time() - t0:5.0f} s"
            if line.split()[0:2] != last:
                say(line)
                last = line.split()[0:2]
            if st == "done":
                return res
            if st in ("failed", "expired"):
                err = res.get("error") or {}
                die(f"generation {st}: {err.get('code', '')} {err.get('message', '')}".strip(), 1)
            if time.time() - t0 > timeout:
                die(f"still not done after {timeout / 60:.0f} min. Resume later with: "
                    f"imagine_api.py status {rid} --out <file.mp4>", 1)
            time.sleep(every)

    def download(self, url, out: Path):
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(out.suffix + ".part")
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=300) as r, open(tmp, "wb") as f:
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
        tmp.replace(out)
        return out


def finish(api, rid, out: Path, meta: dict, args):
    res = api.poll(rid, args.poll, args.timeout)
    video = res.get("video") or {}
    url = video.get("url")
    if not url:
        die(f"done, but no video URL (moderation?): {json.dumps(redact(res))[:400]}", 1)
    api.download(url, out)  # xAI's URLs are temporary: download right away
    side = dict(meta)
    side.update({"request_id": rid, "status": "done", "model": res.get("model", meta.get("model")),
                 "duration": video.get("duration"), "respect_moderation": video.get("respect_moderation"),
                 "usage": res.get("usage"), "source_url_temporary": url,
                 "downloaded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "tool": f"imagine_api {VERSION}"})
    Path(str(out) + ".json").write_text(json.dumps(side, indent=2, ensure_ascii=False))
    say(f"-> {out}  ({out.stat().st_size / 1e6:.1f} MB, {video.get('duration', '?')} s)")
    say(f"   sidecar {out.name}.json (prompt, settings, request id)")
    return out


def guard(args, model, seconds, count=1):
    say(cost_line(model, seconds, count))
    if args.dry_run:
        return
    if not args.yes:
        say("Not sent: this spends money on Canon's xAI account. Get Canon's OK, then add --yes.")
        sys.exit(2)


def out_path(args):
    out = Path(args.out)
    if out.suffix.lower() != ".mp4":
        die("--out must be an .mp4 path, e.g. clips/s03_take1.mp4")
    if out.exists() and not args.overwrite:
        die(f"{out} exists - pick a new take name or pass --overwrite")
    return out


# ------------------------------------------------------------------ commands

def cmd_estimate(a):
    models = [a.model] if a.model else list(PRICE_PER_S)
    for m in models:
        say(cost_line(m, a.duration, a.count))
    say("Prices change - confirm on docs.x.ai before asking Canon.")


def cmd_video(a):
    model = a.model
    classic = model == "grok-imagine-video"
    if not 1 <= a.duration <= 15:
        die("--duration must be 1-15 seconds")
    if not (a.prompt or a.image or a.last_frame or a.loop or a.keyframe):
        die("give --prompt (text-to-video) or a start image (--image)")
    body = {"model": model, "duration": a.duration, "resolution": a.resolution}
    if a.prompt:
        body["prompt"] = a.prompt
    if a.image:
        body["image"] = media_ref(a.image)
    else:
        body["aspect_ratio"] = a.aspect  # an image fixes the aspect ratio itself
    if a.loop:
        if not a.image:
            die("--loop needs --image (the same frame starts and ends the clip)")
        body["last_frame"] = body["image"]
    elif a.last_frame:
        body["last_frame"] = media_ref(a.last_frame)
    if a.keyframe:
        kfs = []
        for kv in a.keyframe:
            if "=" not in kv:
                die(f"--keyframe takes SECONDS=image.png, got {kv}")
            t, img = kv.split("=", 1)
            t = float(t)
            if not 0 < t < a.duration:
                die(f"keyframe at {t} s must lie inside the clip (0 < t < {a.duration})")
            kfs.append({"image": media_ref(img), "timestamp_s": t})
        if len(kfs) > 4:
            die("at most 4 keyframes")
        ts = sorted(k["timestamp_s"] for k in kfs)
        if any(b - a_ < 1 / 3 for a_, b in zip(ts, ts[1:])):
            die("keyframes must be at least 1/3 s apart")
        body["keyframes"] = kfs
    if a.ref:
        lim = 7 if classic else 14
        if len(a.ref) > lim:
            die(f"{model} takes at most {lim} reference images")
        body["reference_images"] = [media_ref(r) for r in a.ref]
        if a.resolution == "1080p":
            die("reference images work up to 720p - use --resolution 720p")
    if classic and ("last_frame" in body or "keyframes" in body):
        die("grok-imagine-video (classic) has no first/last frame or keyframes - use grok-imagine-video-1.5")
    if classic and a.image and a.ref:
        die("grok-imagine-video (classic) cannot mix a start image with reference images")
    if a.resolution == "1080p" and not model.startswith("grok-imagine-video-1.5"):
        die("1080p needs grok-imagine-video-1.5")
    if a.silent:
        body["generate_audio"] = False  # the render never uses clip audio anyway (Canon's songs only)
    out = out_path(a)
    guard(a, model, a.duration)
    api = Api(a.base_url, a.dry_run)
    rid = api.start("/videos/generations", body)
    if rid is None:
        return
    say(f"request {rid} - polling every {a.poll:g} s")
    finish(api, rid, out, {"kind": "generation", "request": redact(body)}, a)


def cmd_extend(a):
    if not 2 <= a.duration <= 10:
        die("--duration (the new part) must be 2-10 seconds")
    src = a.video
    if not src.startswith(("http://", "https://")):
        side = Path(src + ".json")
        if not side.exists():
            die("extension needs the clip's URL. Pass --video <https URL>, or a clip made by this tool "
                "(its .json sidecar holds the URL; xAI's URLs expire after a while)")
        src = json.loads(side.read_text()).get("source_url_temporary") or die("no URL in the sidecar")
    body = {"model": "grok-imagine-video", "duration": a.duration, "video": {"url": src}}
    if a.prompt:
        body["prompt"] = a.prompt
    out = out_path(a)
    guard(a, "grok-imagine-video", a.duration)
    api = Api(a.base_url, a.dry_run)
    rid = api.start("/videos/extensions", body)
    if rid is None:
        return
    say(f"request {rid} - polling every {a.poll:g} s")
    finish(api, rid, out, {"kind": "extension", "request": redact(body)}, a)


def cmd_status(a):
    api = Api(a.base_url)
    if not a.out:
        res = api._req("GET", f"/videos/{a.request_id}")
        say(json.dumps(redact(res), indent=2))
        return
    out = out_path(a)
    finish(api, a.request_id, out, {"kind": "resumed"}, a)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="imagine_api.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, spend=True):
        p.add_argument("--base-url", default=os.environ.get("XAI_BASE_URL", BASE_URL), help=argparse.SUPPRESS)
        p.add_argument("--poll", type=float, default=5.0, help="seconds between status checks")
        p.add_argument("--timeout", type=float, default=1200.0, help="give up polling after this many seconds")
        p.add_argument("--overwrite", action="store_true")
        if spend:
            p.add_argument("--yes", action="store_true", help="Canon approved the cost: really send it")
            p.add_argument("--dry-run", action="store_true", help="print the request, send nothing")

    p = sub.add_parser("estimate", help="what a batch of clips would cost")
    p.add_argument("--duration", type=float, default=8)
    p.add_argument("--count", type=int, default=1)
    p.add_argument("--model")
    p.set_defaults(func=cmd_estimate)

    p = sub.add_parser("video", help="generate one clip (text, image, loop, keyframes, references)")
    p.add_argument("--prompt")
    p.add_argument("--image", help="start frame: local PNG/JPEG/WebP, https URL or xAI file id")
    p.add_argument("--last-frame", help="end frame")
    p.add_argument("--loop", action="store_true", help="end on the start frame: a seamless loop")
    p.add_argument("--keyframe", action="append", help="SECONDS=image.png (up to 4)")
    p.add_argument("--ref", action="append", help="reference image (repeat; <IMAGE_n> in the prompt)")
    p.add_argument("--duration", type=int, default=8)
    p.add_argument("--resolution", choices=["480p", "720p", "1080p"], default="720p")
    p.add_argument("--aspect", choices=ASPECTS, default="16:9", help="text-to-video only")
    p.add_argument("--model", default=DEFAULT_MODEL, choices=list(PRICE_PER_S))
    p.add_argument("--silent", action="store_true", help="ask for no generated audio")
    p.add_argument("--out", required=True)
    common(p)
    p.set_defaults(func=cmd_video)

    p = sub.add_parser("extend", help="continue a clip by 2-10 s (720p)")
    p.add_argument("--video", required=True, help="https URL, or a clip made by this tool")
    p.add_argument("--prompt")
    p.add_argument("--duration", type=int, default=6)
    p.add_argument("--out", required=True)
    common(p)
    p.set_defaults(func=cmd_extend)

    p = sub.add_parser("status", help="check a request, or finish and download it with --out")
    p.add_argument("request_id")
    p.add_argument("--out")
    common(p, spend=False)
    p.set_defaults(func=cmd_status)

    a = ap.parse_args(argv)
    a.func(a)


if __name__ == "__main__":
    main()
