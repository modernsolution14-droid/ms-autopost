"""Checks every scheduled item against Instagram's publishing rules before anything is sent."""
import json
import re
import shutil
import subprocess
from collections import defaultdict

from .config import ROOT
from .schedule import IMAGE_EXT, VIDEO_EXT

MB = 1024 * 1024
HASHTAG = re.compile(r"(?<!\w)#\w+")
MENTION = re.compile(r"(?<!\w)@[\w.]+")


def _image_problems(path, kind):
    from PIL import Image
    errs, warns = [], []
    size = path.stat().st_size
    if size > 8 * MB:
        errs.append(f"{path.name}: {size / MB:.1f} MB, Instagram's limit is 8 MB")
    try:
        with Image.open(path) as im:
            if im.format != "JPEG":
                errs.append(f"{path.name}: is {im.format}, Instagram's API only takes JPEG")
            w, h = im.size
            if im.mode not in ("RGB", "L"):
                errs.append(f"{path.name}: colour mode {im.mode}, save it as RGB JPEG")
    except Exception as e:
        return [f"{path.name}: can't open image ({e})"], []
    r = w / h
    if kind == "story" and abs(r - 9 / 16) > 0.01:
        warns.append(f"{path.name}: {w}x{h}, stories look best at 1080x1920")
    if kind in ("image", "carousel") and not (0.8 - 0.005 <= r <= 1.91):
        errs.append(f"{path.name}: {w}x{h}, feed images must be between 4:5 and 1.91:1")
    if kind == "cover" and abs(r - 9 / 16) > 0.01:
        warns.append(f"{path.name}: cover is {w}x{h}, use 1080x1920")
    if w < 320:
        errs.append(f"{path.name}: only {w}px wide")
    return errs, warns


def _probe(path):
    if not shutil.which("ffprobe"):
        return None
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "format=duration:stream=codec_type,codec_name,width,height,r_frame_rate",
                          "-of", "json", str(path)], capture_output=True, text=True)
    if out.returncode:
        return {"error": out.stderr.strip()}
    return json.loads(out.stdout)


def _video_problems(path, kind):
    errs, warns = [], []
    size = path.stat().st_size
    limit = {"story": 100, "reel": 300, "carousel": 100}[kind]
    if size > limit * MB:
        errs.append(f"{path.name}: {size / MB:.0f} MB, limit for a {kind} is {limit} MB")
    info = _probe(path)
    if info is None:
        return errs, warns                     # no ffprobe here: size check only
    if "error" in info:
        return errs + [f"{path.name}: unreadable video ({info['error']})"], warns
    dur = float(info.get("format", {}).get("duration", 0))
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
    lo, hi = {"story": (3, 60), "reel": (3, 900), "carousel": (3, 60)}[kind]
    if not lo <= dur <= hi:
        errs.append(f"{path.name}: {dur:.1f}s long, a {kind} must be {lo}–{hi}s")
    if not v:
        errs.append(f"{path.name}: no video track")
    else:
        if v.get("codec_name") not in ("h264", "hevc"):
            errs.append(f"{path.name}: video codec {v.get('codec_name')}, use H.264")
        w, h = v.get("width", 0), v.get("height", 0)
        if h and kind in ("story", "reel") and abs(w / h - 9 / 16) > 0.01:
            warns.append(f"{path.name}: {w}x{h}, vertical 1080x1920 fills the screen")
    if a and a.get("codec_name") != "aac":
        errs.append(f"{path.name}: audio codec {a.get('codec_name')}, use AAC")
    return errs, warns


def check(items, now=None, posted=()):
    """Returns {item_id: {"errors": [...], "warnings": [...]}} for items with problems."""
    report = defaultdict(lambda: {"errors": [], "warnings": []})
    feed_days = defaultdict(list)
    for it in items:
        r = report[it.id]
        if it.type == "story" and len(it.media) != 1:
            r["errors"].append("a story takes exactly one file")
        if it.type in ("image", "reel", "short") and len(it.media) != 1:
            r["errors"].append(f"a {it.type} takes exactly one file")
        if it.type == "carousel" and not 2 <= len(it.media) <= 10:
            r["errors"].append(f"a carousel takes 2 to 10 files, this has {len(it.media)}")
        if it.type in ("reel", "short") and not it.media[0].lower().endswith(VIDEO_EXT):
            r["errors"].append(f"a {it.type} needs an .mp4 or .mov file")
        if it.type == "short" and (it.cover or it.collaborators or it.trial):
            r["warnings"].append("a YouTube Short ignores cover, collaborators and trial")
        if it.type == "image" and not it.media[0].lower().endswith(IMAGE_EXT):
            r["errors"].append("an image post needs a .jpg file")
        if it.type == "story" and it.caption:
            r["warnings"].append("stories have no caption on Instagram; the caption will be ignored")
        if it.cover and it.type != "reel":
            r["warnings"].append("only reels use a cover; it will be ignored")
        if it.collaborators and it.type == "story":
            r["errors"].append("stories can't have collaborators")
        if len(it.collaborators) > 3:
            r["errors"].append("at most 3 collaborators")
        if it.feed:
            if len(it.caption) > 2200:
                r["errors"].append(f"caption is {len(it.caption)} characters, the limit is 2,200")
            tags = HASHTAG.findall(it.caption)
            if len(tags) > 5:
                r["errors"].append(f"{len(tags)} hashtags, Instagram allows 5")
            if len(MENTION.findall(it.caption)) > 20:
                r["errors"].append("more than 20 @mentions")
            if not it.caption:
                r["warnings"].append("no caption")
            feed_days[it.when.date()].append(it.id)
        for f in it.media:
            p = ROOT / f
            if not p.exists():
                if it.id not in posted:            # posted videos are taken off the page after a few days (tidy.py)
                    r["errors"].append(f"missing file: {f}")
                continue
            kind = "carousel" if it.type == "carousel" else it.type
            if f.lower().endswith(VIDEO_EXT):
                e, w = _video_problems(p, "story" if kind == "story" else ("reel" if kind in ("reel", "short") else "carousel"))
            elif f.lower().endswith(IMAGE_EXT):
                e, w = _image_problems(p, kind)
            else:
                e, w = [f"{f}: use .jpg for images or .mp4 for video"], []
            r["errors"] += e; r["warnings"] += w
        if it.cover:
            p = ROOT / it.cover
            if not p.exists():
                r["errors"].append(f"missing cover: {it.cover}")
            else:
                e, w = _image_problems(p, "cover"); r["errors"] += e; r["warnings"] += w
        if it.youtube is not None:
            y = it.youtube
            if it.type not in ("reel", "short"):
                r["errors"].append("only reels can also go to YouTube")
            if not y["title"]:
                r["errors"].append("youtube: title missing")
            elif len(y["title"]) > 100:
                r["errors"].append(f"youtube: title is {len(y['title'])} characters, YouTube allows 100")
            for k in ("title", "description"):
                if "<" in y[k] or ">" in y[k]:
                    r["errors"].append(f"youtube: {k} can't contain < or >")
            if len(y["description"].encode()) > 5000:
                r["errors"].append("youtube: description is over 5,000 bytes")
            if sum(len(t) + 1 for t in y["tags"]) > 500:
                r["errors"].append("youtube: tags are over 500 characters together")
            if y["privacy"] not in ("public", "unlisted", "private"):
                r["errors"].append("youtube: privacy must be public, unlisted or private")
            info = _probe(ROOT / it.media[0]) if (ROOT / it.media[0]).exists() else None
            if info and "error" not in info and float(info.get("format", {}).get("duration", 0)) > 180:
                r["errors"].append("youtube: over 3 minutes, so it would not be a Short")
        if now and it.when < now and it.id not in posted:
            r["warnings"].append("time is in the past and it hasn't been posted")
    for day, ids in feed_days.items():
        if len(ids) > 2:
            for i in ids:
                report[i]["warnings"].append(f"{len(ids)} feed posts on {day}; they compete with each other")
    return {k: v for k, v in report.items() if v["errors"] or v["warnings"]}


def format_report(report):
    if not report:
        return "All checks passed."
    lines = []
    for iid, r in report.items():
        for e in r["errors"]:
            lines.append(f"ERROR   {iid}: {e}")
        for w in r["warnings"]:
            lines.append(f"warning {iid}: {w}")
    return "\n".join(lines)
