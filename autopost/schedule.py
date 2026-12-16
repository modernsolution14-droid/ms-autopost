"""Reads schedule.yaml into Items."""
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import yaml

from .config import ROOT, SCHEDULE_FILE, TZ

TYPES = ("story", "image", "carousel", "reel", "short")   # short = YouTube only (an approved copy of a reel)
VIDEO_EXT = (".mp4", ".mov")
IMAGE_EXT = (".jpg", ".jpeg")
LABEL = {"story": "Story", "image": "Post", "carousel": "Carousel", "reel": "Reel", "short": "YouTube Short"}


class ScheduleError(Exception):
    pass


@dataclass
class Item:
    id: str
    when: datetime
    type: str
    media: list
    title: str = ""
    caption: str = ""
    cover: str = None
    collaborators: list = field(default_factory=list)
    share_to_feed: bool = True
    youtube: dict = None          # reels only: {title, description, tags, privacy}; posts a Short after Instagram
    trial: str = None             # reels only: Instagram Trial Reel, shown to non-followers first.
                                  # "auto" = SS_PERFORMANCE (goes to followers if it performs), "manual" = MANUAL
    first_comment: str = None     # feed posts only: the page's own first comment, posted right after the post goes live
    ai_label: bool = False        # feed posts only: Instagram's "AI info" label. On by default for reels (our reels carry
                                  # AI voices); `ai_label: false` turns it off, `ai_label: true` adds it to an image/carousel
    ask: str = None               # abhay 16 Dec: an agent's question shown on Telegram ("Remade with new voices: put it in this slot?")
    propose: str = None           # "hold": an agent suggests holding it; abhay decides with buttons, nothing changes until he taps

    @property
    def is_video(self):
        return self.type in ("reel", "short") or (self.type == "story" and self.media[0].lower().endswith(VIDEO_EXT))

    @property
    def feed(self):
        return self.type in ("image", "carousel", "reel")

    @property
    def label(self):
        if self.type == "story":
            return "Video story" if self.is_video else "Story"
        return LABEL[self.type]

    def files(self):
        out = list(self.media)
        if self.cover:
            out.append(self.cover)
        return out

    def content_hash(self):
        """Changes whenever anything that would be posted changes; an approval is tied to it."""
        h = hashlib.sha256()
        for part in (self.type, self.when.isoformat(), self.caption or "", self.cover or "",
                     ",".join(self.collaborators), str(self.share_to_feed), self.trial or ""):
            h.update(part.encode()); h.update(b"\0")
        for f in self.files():
            h.update(f.encode()); h.update(b"\0")
            p = ROOT / f
            if p.exists():
                h.update(hashlib.sha256(p.read_bytes()).digest())
        if self.ai_label != (self.type == "reel"):   # only when not the default, so older approvals keep their hash
            h.update(b"ai_label\0" + str(self.ai_label).encode())
        if self.first_comment:               # only when set, so older approvals keep their hash
            h.update(b"first_comment\0" + self.first_comment.encode())
        if self.youtube:                     # only when set, so older approvals keep their hash
            h.update(b"youtube\0" + json.dumps(self.youtube, sort_keys=True, ensure_ascii=False).encode())
        return h.hexdigest()[:16]


def _parse_when(v, item_id):
    if isinstance(v, datetime):
        dt = v
    else:
        s = str(v).strip()
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d %I:%M %p"):
            try:
                dt = datetime.strptime(s, fmt); break
            except ValueError:
                dt = None
        if dt is None:
            raise ScheduleError(f"{item_id}: can't read time '{s}' (use 2026-12-09 19:00)")
    return dt.replace(tzinfo=TZ) if dt.tzinfo is None else dt.astimezone(TZ)


def load(path=SCHEDULE_FILE):
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    items, seen = [], set()
    for raw in data.get("posts") or []:
        iid = str(raw.get("id", "")).strip()
        if not iid:
            raise ScheduleError("every post needs an id")
        if iid in seen:
            raise ScheduleError(f"duplicate id: {iid}")
        if len(iid.encode()) > 48 or "|" in iid:
            raise ScheduleError(f"{iid}: id must be under 48 characters and have no '|'")
        seen.add(iid)
        typ = str(raw.get("type", "")).strip().lower()
        if typ not in TYPES:
            raise ScheduleError(f"{iid}: type must be one of {', '.join(TYPES)}")
        media = raw.get("media")
        media = [media] if isinstance(media, str) else list(media or [])
        if not media:
            raise ScheduleError(f"{iid}: no media")
        yt = raw.get("youtube")
        if yt is True:
            yt = {}
        if yt is not None and yt is not False:
            if not isinstance(yt, dict):
                raise ScheduleError(f"{iid}: youtube must be a block with title, description, tags")
            yt = {"title": str(yt.get("title") or "").strip(),
                  "description": str(yt.get("description") or raw.get("caption") or "").strip(),
                  "tags": [str(t).strip() for t in yt.get("tags") or [] if str(t).strip()],
                  "privacy": str(yt.get("privacy") or "public").strip().lower()}
        else:
            yt = None
        if typ == "short" and yt is None:                # YouTube only: the youtube block is the whole post
            yt = {"title": str(raw.get("title") or "").strip(), "description": (raw.get("caption") or "").strip(),
                  "tags": [], "privacy": "public"}
        trial = raw.get("trial")
        if trial in (None, False, ""):
            trial = None
        else:
            trial = {"auto": "SS_PERFORMANCE", "manual": "MANUAL", True: "SS_PERFORMANCE"}.get(trial if trial is True else str(trial).strip().lower())
            if not trial:
                raise ScheduleError(f"{iid}: trial must be auto or manual")
            if typ != "reel":
                raise ScheduleError(f"{iid}: only a reel can be a trial reel")
        first_comment = (raw.get("first_comment") or "").strip() or None
        if first_comment and typ not in ("image", "carousel", "reel"):
            raise ScheduleError(f"{iid}: first_comment only works on a feed post (image, carousel, reel)")
        if first_comment and len(first_comment) > 2200:
            raise ScheduleError(f"{iid}: first_comment is longer than Instagram's 2,200 characters")
        ai_label = raw.get("ai_label")
        if ai_label is None:
            ai_label = typ == "reel"
        elif not isinstance(ai_label, bool):
            raise ScheduleError(f"{iid}: ai_label must be true or false")
        elif ai_label and typ not in ("image", "carousel", "reel"):
            raise ScheduleError(f"{iid}: ai_label only works on a feed post (image, carousel, reel)")
        ask = " ".join(str(raw.get("ask") or "").split()) or None
        propose = str(raw.get("propose") or "").strip().lower() or None
        if propose not in (None, "hold"):
            raise ScheduleError(f"{iid}: propose can only be hold (an agent asks abhay before holding)")
        if propose and not ask:
            raise ScheduleError(f"{iid}: propose: hold needs an ask: line saying why")
        items.append(Item(
            id=iid, when=_parse_when(raw.get("when"), iid), type=typ, media=[str(m) for m in media],
            title=str(raw.get("title", "")).strip(), caption=(raw.get("caption") or "").strip(),
            cover=raw.get("cover"), collaborators=[str(c).lstrip("@") for c in raw.get("collaborators") or []],
            share_to_feed=bool(raw.get("share_to_feed", True)), youtube=yt, trial=trial,
            first_comment=first_comment, ai_label=ai_label, ask=ask, propose=propose,
        ))
    items.sort(key=lambda i: i.when)
    return items
