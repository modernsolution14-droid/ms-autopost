"""End-to-end simulation of the launch week with fake Instagram + Telegram servers and a fake clock.
Run: python tests/test_agent.py"""
import re, sys, tempfile
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import requests
from autopost import clock, state as state_mod, runner, instagram
from autopost.config import TZ
from autopost.instagram import Instagram
from autopost.runner import Agent
from autopost.schedule import load
from autopost.state import State

# ---------------- media: posted videos live on abhay's Mac, not here, so a small sample stands in for them ----------------
import shutil
from autopost import config as _cfg, preflight as _pre, schedule as _sched
_real, _media = _cfg.ROOT, Path(tempfile.mkdtemp())
for _it in load():
    for _f in _it.files():
        _p = _media / _f
        _p.parent.mkdir(parents=True, exist_ok=True)
        if (_real / _f).exists() and not _p.exists():
            _p.symlink_to(_real / _f)
        elif not _p.exists() and _f.endswith(".mp4"):
            shutil.copy(_real / "tests/sample.mp4", _p)
            with open(_p, "ab") as _h:
                _h.write(_f.encode())             # every sample gets its own fingerprint, like real files
runner.ROOT = _pre.ROOT = _sched.ROOT = _media

# ---------------- fake clock ----------------
NOW = [datetime(2026, 12, 8, 14, 0, tzinfo=TZ)]
clock.now = lambda: NOW[0]
def fake_sleep(s):
    if s > 0: NOW[0] = NOW[0] + timedelta(seconds=s)
clock.sleep = fake_sleep
def at(day, hh, mm, ss=0): NOW[0] = datetime(2026, 12, day, hh, mm, ss, tzinfo=TZ)

# ---------------- isolated state ----------------
tmp = Path(tempfile.mkdtemp())
state_mod.STATE_FILE = tmp / "state.json"
state_mod.in_ci = lambda: False

# ---------------- fake Instagram server ----------------
class Resp:
    def __init__(self, body, status=200): self._b, self.status_code = body, status
    @property
    def ok(self): return self.status_code < 400
    def json(self): return self._b

class FakeIG:
    def __init__(self):
        self.n = 0; self.containers = {}; self.published = []; self.calls = []
        self.fail_publish_once = False; self.video_polls = 2; self.reject_share = False; self.reject_ai = False
    def request(self, method, url, params=None, data=None, timeout=None):
        p = params or data or {}
        path = re.match(r"https://graph\.\w+\.com/(?:v[\d.]+/)?(.*)", url).group(1)
        self.calls.append((method, path, {k: v for k, v in p.items() if k != "access_token"}))
        if path == "me": return Resp({"user_id": "178414", "username": "modernsolutionshq", "account_type": "BUSINESS"})
        if path == "me/assigned_instagram_accounts": return Resp({"data": [{"id": "178414", "username": "modernsolutionshq"}]})
        if path == "178414" and method == "GET": return Resp({"id": "178414", "username": "modernsolutionshq", "media_count": len(self.published)})
        if path.endswith("/media") and method == "POST":
            if self.reject_share and "share_to_feed" in p:
                return Resp({"error": {"message": "(#100) Unsupported parameter: share_to_feed", "code": 100}}, 400)
            if self.reject_ai and "is_ai_generated" in p:
                return Resp({"error": {"message": "(#100) Invalid parameter", "code": 100}}, 400)
            self.n += 1; cid = f"c{self.n}"
            video = "video_url" in p
            self.containers[cid] = {"p": p, "polls": self.video_polls if video else 0}
            return Resp({"id": cid})
        if path.startswith("c") and method == "GET":
            c = self.containers[path]
            if c.get("published"): return Resp({"status_code": "PUBLISHED"})
            if c["polls"] > 0: c["polls"] -= 1; return Resp({"status_code": "IN_PROGRESS"})
            return Resp({"status_code": "FINISHED"})
        if path.endswith("/media_publish"):
            cid = p["creation_id"]; assert cid in self.containers, "publishing unknown container"
            mid = f"m{len(self.published) + 1}"
            if self.containers[cid].get("published"):
                return Resp({"error": {"message": "already published", "code": 100}}, 400)
            self.containers[cid]["published"] = True
            self.published.append({"mid": mid, "cid": cid, "at": clock.now(), "p": self.containers[cid]["p"]})
            if self.fail_publish_once:
                self.fail_publish_once = False
                raise requests.ConnectionError("timeout after publish")
            return Resp({"id": mid})
        if path.startswith("m") and method == "GET":
            return Resp({"id": path, "permalink": f"https://www.instagram.com/p/{path}/"})
        if path.endswith("/stories"):
            return Resp({"data": [{"id": x["mid"], "timestamp": x["at"].astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")}
                                  for x in self.published if x["p"].get("media_type") == "STORIES"]})
        if path.endswith("/media") and method == "GET":
            return Resp({"data": [{"id": x["mid"], "caption": x["p"].get("caption", ""),
                                   "timestamp": x["at"].astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")}
                                  for x in reversed(self.published) if x["p"].get("media_type") != "STORIES"]})
        if "refresh_access_token" in url:
            return Resp({"access_token": "TOKEN", "expires_in": 5184000})
        return Resp({"error": {"message": f"unhandled {method} {path}", "code": 100}}, 400)

ig_server = FakeIG()
instagram.session = ig_server
runner.requests.head = lambda url, **k: Resp({}, 200)

# ---------------- fake Telegram ----------------
class FakeTG:
    chat_id = "42"
    def __init__(self): self.sent = []; self.queue = []; self.uid = 0; self.buttons = {}
    def _m(self, kind, text, buttons=None):
        self.sent.append((kind, text)); mid = len(self.sent)
        if buttons: self.buttons[mid] = buttons
        return mid
    def send(self, text, buttons=None): return self._m("text", text, buttons)
    def send_photo(self, path, caption="", buttons=None): assert Path(path).exists(); return self._m("photo", caption, buttons)
    def send_video(self, path, caption="", buttons=None): assert Path(path).exists(); return self._m("video", caption, buttons)
    def send_album(self, paths, caption=""): return [self._m("album", caption)]
    def set_buttons(self, mid, b): self.buttons[mid] = b
    def answer(self, cid, text): self.sent.append(("toast", text))
    def updates(self, offset):
        out = [u for u in self.queue if offset is None or u["update_id"] >= offset]; return out
    def tap(self, data, chat="42"):
        self.uid += 1; self.queue.append({"update_id": self.uid, "callback_query": {"id": str(self.uid), "data": data,
                                          "message": {"message_id": 1, "chat": {"id": int(chat)}}}})
    def say(self, text, chat="42"):
        self.uid += 1; self.queue.append({"update_id": self.uid, "message": {"text": text, "chat": {"id": int(chat)}}})
    def texts(self, since=0): return [t for k, t in self.sent[since:]]

tg = FakeTG()
st = State.load()

def run(day, hh, mm, ss=0, items=None):
    at(day, hh, mm, ss)
    a = Agent(tg=tg, ig=Instagram("TOKEN", "178414"), items=items or load(), state=st, base_url="https://x.github.io/ms-autopost/")
    a.tick(); return a

def posted_ids(): return set(st["posted"])
checks = 0
def ok(cond, msg):
    global checks; checks += 1
    if not cond: raise AssertionError(msg)
    print("  ✓", msg)

# ---------------- the week ----------------
print("Tue 2:00 PM, first run after setup")
run(8, 14, 0)
_by = {i.id: i for i in load()}
ok({"tue-coming-soon", "tue-intro-carousel", "tue-case-study-carousel"} <= set(st["previewed"]) and
   all(_by[k].when <= NOW[0] + timedelta(hours=20) for k in st["previewed"]), "previews Tuesday's items (only what's within 20 h)")
ok(not ig_server.published, "nothing posted without approval")

print("Tue 5:50 PM, story approved at 3 PM")
tg.tap("ap|tue-coming-soon"); run(8, 15, 0)
ok(st["approvals"]["tue-coming-soon"], "approval recorded")
run(8, 17, 50)
ok(posted_ids() == {"tue-coming-soon"}, "story posted")
ok(ig_server.published[0]["at"] == datetime(2026, 12, 8, 18, 0, tzinfo=TZ), "published at exactly 6:00:00 PM")
ok(ig_server.published[0]["p"]["media_type"] == "STORIES" and ig_server.published[0]["p"]["image_url"].endswith("story-coming-soon.jpg"), "sent as an image story from GitHub Pages")
ok(any("Live" in t for t in tg.texts()), "Telegram confirmation sent")

print("Tue 6:04 PM, re-run")
run(8, 18, 4); ok(len(ig_server.published) == 1, "no duplicate on the next run")

print("Tue 7:34 PM, carousels unapproved")
n = len(tg.sent); run(8, 19, 34)
ok(sum("Not approved yet" in t for t in tg.texts(n)) == 1, "one reminder for the 9:00 PM carousel (90 min ahead)")

print("Tue 8:34 PM, evening digest")
n = len(tg.sent); run(8, 20, 34)
ok({"wed-5kaam-reel", "wed-live-story", "wed-5kaam-teaser-story"} <= set(st["previewed"]), "previews Wednesday's items")
ok(any("Tomorrow, Wed 9 Dec: 6 items" in t for t in tg.texts(n)), "digest summary for Wednesday")
ok("2026-12-09" in st["digests"], "digest recorded once")
n = len(tg.sent); run(8, 20, 44); ok(not any("Tomorrow" in t for t in tg.texts(n)), "digest not repeated")

print("Tue 8:52 PM, carousels approved, intro posts at 9:00")
tg.tap("ap|tue-intro-carousel"); tg.tap("ap|tue-case-study-carousel"); tg.tap("apall|2026-12-09")
run(8, 20, 52)
ok("tue-intro-carousel" in posted_ids() and "tue-case-study-carousel" not in posted_ids(), "only the 9:00 PM carousel in this run")
car = [x for x in ig_server.published if x["p"].get("media_type") == "CAROUSEL"][0]
ok(len(car["p"]["children"].split(",")) == 7 and car["at"].strftime("%H:%M:%S") == "21:00:00", "7-slide carousel published at 9:00:00 PM")
ok(car["p"]["caption"].startswith("Jo kaam aapka staff"), "caption attached")
run(8, 21, 12)
ok("tue-case-study-carousel" in posted_ids(), "case study posted at 9:20 PM")

print("Wed: caption changed after approval")
items = load(); reel = next(i for i in items if i.id == "wed-5kaam-reel"); reel.caption += "\nedited"
n = len(tg.sent); run(9, 10, 4, items=items)
ok(any("Changed after you approved it" in t for t in tg.texts(n)), "asks to re-approve when content changes")
ok(any("New version" in t and "only once" in t for t in tg.texts(n)), "new preview says it is the same post, not a second one")
old_mid = [m for m, b in tg.buttons.items() if "old|wed-5kaam-reel" in str(b)]
ok(len(old_mid) == 1, "old preview's buttons switched off")
n = len(tg.sent); tg.tap("old|wed-5kaam-reel"); run(9, 10, 6, items=items)
ok(any(k == "toast" and t.startswith("Old version") for k, t in tg.sent[n:]), "tapping the old preview points to the new one")
run(9, 18, 50, items=items)
ok("wed-5kaam-reel" not in posted_ids(), "changed reel not posted without new approval")
ok({"wed-live-story", "wed-5kaam-teaser-story"} <= posted_ids(), "approved stories still went out")
tg.tap("ap|wed-5kaam-reel"); run(9, 19, 4, items=items)
ok("wed-5kaam-reel" in posted_ids(), "re-approved reel posted (late, within grace)")
rp = [x for x in ig_server.published if x["p"].get("media_type") == "REELS"][0]["p"]
ok(rp["cover_url"].endswith("5-kaam-reel-cover.jpg") and rp["share_to_feed"] == "true", "reel has cover and is shared to feed")
ok(st["posted"]["wed-5kaam-reel"]["late_min"] == 4, "lateness recorded")

print("Thu: hold, pause, publish retry")
tg.tap("apall|2026-12-10"); tg.tap("ho|thu-orders-poll-story"); run(9, 20, 34)
ok("thu-orders-poll-story" in st["holds"] and "thu-orders-reel" in st["approvals"], "hold after approve-all wins")
run(10, 12, 54); ok("thu-orders-poll-story" not in posted_ids(), "held story not posted")
n = len(tg.sent); run(10, 14, 4)
ok("thu-orders-poll-story" in st["missed"] and any("Skipped" in t for t in tg.texts(n)), "held story skipped after the grace period")
tg.say("/pause"); run(10, 18, 50)
ok("thu-orders-reel" not in posted_ids(), "paused: nothing posted")
tg.say("/resume"); ig_server.fail_publish_once = True; run(10, 19, 0)
ok("thu-orders-reel" in posted_ids(), "resumed and posted")
ok(sum(1 for x in ig_server.published if x["p"].get("media_type") == "REELS" and "orders-reel" in x["p"]["video_url"]) == 1,
   "publish timed out but post was found live: no double post")

print("Unsupported optional field")
ig_server.reject_share = True; tg.tap("ap|fri-question-story"); n = len(tg.sent)
items = load(); tw = next(i for i in items if i.id == "fri-question-story")
run(11, 12, 50)
ok("fri-question-story" in posted_ids(), "image story unaffected")
ig_server.reject_share = False

print("Trial reels (non-followers first)")
import json as _j
cid = Instagram("TOKEN", "178414").create_video("https://x/t.mp4", "REELS", caption="c", trial="SS_PERFORMANCE")
ok(_j.loads(ig_server.containers[cid]["p"]["trial_params"]) == {"graduation_strategy": "SS_PERFORMANCE"}, "trial reel sends trial_params")
import tempfile, yaml as _y
from autopost import schedule as _sch
_tmp = Path(tempfile.mkdtemp()); (_tmp / "schedule.yaml").write_text(_y.safe_dump({"posts": [
    {"id": "t1", "when": "2026-12-20 19:00", "type": "reel", "media": "media/reels/order-group-story.mp4", "caption": "c", "trial": "auto"},
    {"id": "t2", "when": "2026-12-20 19:05", "type": "reel", "media": "media/reels/order-group-story.mp4", "caption": "c"}]}))
_its = {i.id: i for i in _sch.load(_tmp / "schedule.yaml")}
ok(_its["t1"].trial == "SS_PERFORMANCE" and _its["t2"].trial is None, "schedule reads trial: auto")
_its["t2"].when = _its["t1"].when; _its["t2"].id = "t1"
ok(_its["t1"].content_hash() != _its["t2"].content_hash(), "turning trial on or off needs a fresh approval")
(_tmp / "schedule.yaml").write_text(_y.safe_dump({"posts": [{"id": "t3", "when": "2026-12-20 19:00", "type": "story", "media": "media/stories/story-live.jpg", "trial": "auto"}]}))
try:
    _sch.load(_tmp / "schedule.yaml"); ok(False, "story trial refused")
except _sch.ScheduleError:
    ok(True, "only reels can be trial reels")

print("AI label (Instagram 'AI info')")
cid = Instagram("TOKEN", "178414").create_video("https://x/a.mp4", "REELS", caption="c", ai_label=True)
ok(ig_server.containers[cid]["p"].get("is_ai_generated") == "true", "AI-labelled reel sends is_ai_generated=true")
cid = Instagram("TOKEN", "178414").create_video("https://x/a.mp4", "STORIES")
ok("is_ai_generated" not in ig_server.containers[cid]["p"], "no label unless asked")
ig_server.reject_ai = True; _ig = Instagram("TOKEN", "178414")
cid = _ig.create_video("https://x/a.mp4", "REELS", caption="c", ai_label=True)
ok("is_ai_generated" not in ig_server.containers[cid]["p"] and _ig.dropped == ["is_ai_generated"],
   "Instagram refusing the label never blocks the reel: retried without it and noted")
ig_server.reject_ai = False
(_tmp / "schedule.yaml").write_text(_y.safe_dump({"posts": [
    {"id": "a1", "when": "2026-12-20 19:00", "type": "reel", "media": "media/reels/order-group-story.mp4", "caption": "c"},
    {"id": "a2", "when": "2026-12-20 19:05", "type": "reel", "media": "media/reels/order-group-story.mp4", "caption": "c", "ai_label": False},
    {"id": "a3", "when": "2026-12-20 19:10", "type": "image", "media": "media/stories/story-live.jpg", "caption": "c"}]}))
_its = {i.id: i for i in _sch.load(_tmp / "schedule.yaml")}
ok(_its["a1"].ai_label and not _its["a2"].ai_label and not _its["a3"].ai_label, "reels carry the AI label by default; ai_label: false turns it off")
_h = _its["a1"].content_hash(); _its["a1"].ai_label = True
ok(_its["a1"].content_hash() == _h, "default label keeps existing approvals")
_its["a2"].when = _its["a1"].when; _its["a2"].id = "a1"
ok(_its["a1"].content_hash() != _its["a2"].content_hash(), "turning the label off needs a fresh approval")
(_tmp / "schedule.yaml").write_text(_y.safe_dump({"posts": [{"id": "a4", "when": "2026-12-20 19:00", "type": "story", "media": "media/stories/story-live.jpg", "ai_label": True}]}))
try:
    _sch.load(_tmp / "schedule.yaml"); ok(False, "story label refused")
except _sch.ScheduleError:
    ok(True, "ai_label only on feed posts")

print("Other chats are ignored")
tg.tap("ap|fri-dashboard-reel", chat="999"); run(10, 20, 4)
ok("fri-dashboard-reel" not in st["approvals"], "approval from a stranger ignored")

print("Missed when runs stop for hours")
tg.tap("apall|2026-12-11"); n = len(tg.sent); run(11, 20, 30)
ok("fri-dashboard-reel" in st["missed"] and any("Missed and not posted" in t for t in tg.texts(n)), "reel more than 60 min late is not posted, with an alert")

print("/plan and /status")
n = len(tg.sent); tg.say("/plan"); tg.say("/status"); run(11, 20, 40)
ok(any("Next 3 days" in t for t in tg.texts(n)) and any("Status" in t for t in tg.texts(n)), "commands answered")

print("Never approved")
n = len(tg.sent); run(12, 20, 30)
ok(st["missed"].get("sat-howwework-reel", {}).get("reason") == "not approved"
   and not any("howwework" in x["p"].get("video_url", "") for x in ig_server.published), "unapproved reel never posted")
ok(any("you didn't approve it" in t for t in tg.texts(n)), "told why it wasn't posted")

print("Unified login: account discovery")
igd = Instagram("TOKEN")
ok(igd.mode == "unified" and igd.base.startswith("https://graph.facebook.com/") and igd.user_id == "178414", "finds the Instagram account from the key")
ok(igd.me().get("username") == "modernsolutionshq", "reads the username")

print("Reel with a refused optional field")
ig_server.reject_share = True
igc = Instagram("TOKEN", "178414"); cid = igc.create_video("https://x/r.mp4", "REELS", caption="c", cover_url="https://x/c.jpg")
ok(cid and igc.dropped == ["share_to_feed"] and "cover_url" in ig_server.containers[cid]["p"], "retried without share_to_feed, kept the cover")
ig_server.reject_share = False

print("A run with an old copy of the records (the 8 Dec double post)")
import json as _json
stale = State(_json.loads(_json.dumps(st)))
stale["posted"].pop("thu-orders-reel")
before = len(ig_server.published)
at(10, 19, 1)
Agent(tg=tg, ig=Instagram("TOKEN", "178414"), items=load(), state=stale, base_url="https://x.github.io/ms-autopost/").tick()
ok(len(ig_server.published) == before, "old records: the reel already on Instagram is not posted again")
ok(stale["posted"]["thu-orders-reel"].get("found_live") and
   stale["posted"]["thu-orders-reel"]["media_id"] == st["posted"]["thu-orders-reel"]["media_id"], "records the live post instead")

print("Merging two copies of the records")
from autopost.state import merge
m = merge({"posted": {"a": {"media_id": "m1"}}, "approvals": {"x": 1}, "telegram_offset": 9},
          {"posted": {"a": {"media_id": "m2"}, "b": {"media_id": "m3"}}, "approvals": {"y": 2}, "telegram_offset": 7})
ok(m["posted"]["a"]["media_id"] == "m1" and m["posted"]["b"]["media_id"] == "m3", "first record of a post wins, nothing lost")
ok(m["approvals"] == {"x": 1, "y": 2} and m["telegram_offset"] == 9, "approvals combined, Telegram position never goes back")

print("Approve tapped on an out-of-date preview")
s2 = State(_json.loads(_json.dumps(st)))
a2 = Agent(tg=tg, ig=Instagram("TOKEN", "178414"), items=load(), state=s2, base_url="https://x.github.io/ms-autopost/")
it2 = next(i for i in a2.items if not a2.done(i)) if any(not a2.done(i) for i in a2.items) else a2.items[-1]
s2["posted"].pop(it2.id, None); s2["missed"].pop(it2.id, None); s2["approvals"].pop(it2.id, None)
s2["previewed"][it2.id] = {"hash": "old-version", "message_id": 1, "at": "x"}
msg = a2.apply("ap", it2.id)
ok("out of date" in msg and it2.id not in s2["approvals"], "refused: you can't approve something you haven't seen")

print("A lost reply after publishing a story (no caption to match)")
story = next(x for x in ig_server.published if x["p"].get("media_type") == "STORIES")
sid = next(k for k, v in st["posted"].items() if v["media_id"] == story["mid"])
s3 = State(_json.loads(_json.dumps(st)))
s3["posted"].pop(sid)
s3["publishing"][sid] = {"container": story["cid"], "at": story["at"].isoformat(timespec="seconds")}
it3 = next(i for i in load() if i.id == sid)
before = len(ig_server.published)
NOW[0] = it3.when + timedelta(minutes=5)
Agent(tg=tg, ig=Instagram("TOKEN", "178414"), items=load(), state=s3, base_url="https://x.github.io/ms-autopost/").tick()
ok(len(ig_server.published) == before and s3["posted"][sid].get("recovered") and sid not in s3["publishing"],
   "story already live: confirmed from Instagram, not posted again")

print("Same thing scheduled twice")
import copy
items4 = load()
twin = copy.copy(next(i for i in items4 if i.id == "sat-howwework-reel"))
twin.id = "sun-howwework-again"; twin.when = twin.when + timedelta(days=1)
items4.append(twin)
s4 = State(_json.loads(_json.dumps(st))); s4["missed"].pop("sat-howwework-reel", None); s4["previewed"].pop("sat-howwework-reel", None)
n = len(tg.sent); before = len(ig_server.published)
at(12, 18, 0)
a4 = Agent(tg=tg, ig=Instagram("TOKEN", "178414"), items=items4, state=s4, base_url="https://x.github.io/ms-autopost/")
a4.tick()
ok("sun-howwework-again" not in s4["previewed"] and any("same files as" in t for t in tg.texts(n)),
   "a repeat is blocked before it is even previewed, with an alert")

# Today's bug: taps were never seen. A tap whose update number is lower than the saved position must
# still be handled, and a tap must never be handled twice.
s5 = State(_json.loads(_json.dumps(st))); s5["telegram_offset"] = 10**9; s5["seen_updates"] = []
low = sorted(s5["previewed"])[-1]
s5["approvals"].pop(low, None); s5["holds"].pop(low, None); s5["posted"].pop(low, None); s5["missed"].pop(low, None)
tg.queue = []; tg.tap(f"ap|{low}")
at(12, 18, 0)
a5 = Agent(tg=tg, ig=Instagram("TOKEN", "178414"), items=load(), state=s5, base_url="https://x.github.io/ms-autopost/")
a5.read_telegram()
ok(low in s5["approvals"], "a tap with a lower update number than the saved one is still handled")
s5["approvals"].pop(low); a5.read_telegram()
ok(low not in s5["approvals"], "the same tap is never handled twice")

# Taps swallowed by another program leave a gap in Telegram's numbering: say so.
s6 = State(_json.loads(_json.dumps(st))); s6["telegram_offset"] = tg.uid; s6["seen_updates"] = []
tg.queue = []; tg.uid += 5; tg.say("/plan")
n = len(tg.sent)
a6 = Agent(tg=tg, ig=Instagram("TOKEN", "178414"), items=load(), state=s6, base_url="https://x.github.io/ms-autopost/")
a6.read_telegram()
ok(any("5 of your taps" in t for t in tg.texts(n)), "a gap in Telegram's numbering is reported")
n = len(tg.sent); tg.say("/plan"); a6.read_telegram()
ok(not any("never reached me" in t for t in tg.texts(n)), "no false alarm when nothing is missing")

print("Held, missed, then moved to a later time (12 Dec, Mithu): a fresh preview, not a silent skip")
items_h = load()
held = copy.copy(next(i for i in items_h if i.id == "thu-orders-poll-story"))
sh = State(_json.loads(_json.dumps(st)))
ok("thu-orders-poll-story" in sh["holds"] and "thu-orders-poll-story" in sh["missed"], "start: held and skipped")
at(12, 18, 0)
ah = Agent(tg=tg, ig=Instagram("TOKEN", "178414"), items=[held], state=sh, base_url="https://x.github.io/ms-autopost/")
ok(ah.done(held), "the version you held stays skipped")
held.when = datetime(2026, 12, 12, 20, 0, tzinfo=TZ)
ok(not ah.done(held), "moved later: it is a new version, not done")
n = len(tg.sent); ah.send_previews()
ok(sh["previewed"]["thu-orders-poll-story"]["hash"] == held.content_hash() and "thu-orders-poll-story" not in sh["holds"]
   and "thu-orders-poll-story" not in sh["missed"] and any("Your Hold was on the old version" in t for t in tg.texts(n)),
   "new preview sent, the old Hold and skip dropped, and you're told why")
ok("thu-orders-poll-story" not in sh["approvals"], "nothing is approved for you: the new version still needs your tap")
sh["missed"]["x-old"] = {"at": "2026-12-10T10:00:00+05:30", "reason": "not approved", "hash": "zz"}
old_it = copy.copy(held); old_it.id = "x-old"; old_it.when = datetime(2026, 12, 10, 9, 0, tzinfo=TZ)
ok(ah.done(old_it), "an old skipped item edited later (still in the past) stays skipped: no repeat alerts")

print("Post now: you missed the approval and reply 'post kar do'")
s7 = State(_json.loads(_json.dumps(st)))
tg.queue = []; s7["seen_updates"] = []; s7["telegram_offset"] = 0
before = len(ig_server.published); n = len(tg.sent)
tg.say("hi")                                           # plain chat gets a short help, not silence
alert_mid = next(int(m) for m, i in s7.get("alert_items", {}).items() if i == "sat-howwework-reel")
tg.uid += 1; tg.queue.append({"update_id": tg.uid, "message": {"text": "isko abhi post kar do", "chat": {"id": 42},
                                                               "reply_to_message": {"message_id": alert_mid}}})
at(12, 21, 10)
a7 = Agent(tg=tg, ig=Instagram("TOKEN", "178414"), items=load(), state=s7, base_url="https://x.github.io/ms-autopost/")
a7.tick()
ok(any("I understand" in t for t in tg.texts(n)), "a plain message gets a short help reply")
ok("sat-howwework-reel" in s7["posted"] and len(ig_server.published) == before + 1, "'post kar do' posts the missed reel on the same run")
ok(any("Posting now" in t for t in tg.texts(n)), "confirms on Telegram")
n = len(tg.sent); before = len(ig_server.published)
tg.say("post now"); a7.tick()
ok(len(ig_server.published) == before and not any("Posting now" in t for t in tg.texts(n)),
   "a second 'post now' never posts it twice (it asks which of the other missed items you mean)")
# the button on the alert does the same; too old is refused
s8 = State(_json.loads(_json.dumps(st)))
a8 = Agent(tg=tg, ig=Instagram("TOKEN", "178414"), items=load(), state=s8, base_url="https://x.github.io/ms-autopost/")
at(14, 21, 0)
ok("Too old" in a8.apply("pn", "sat-howwework-reel"), "older than 24 h: refused, ask for a new time")

print("YouTube: an approved reel also goes up as a Short, exactly once")
import dataclasses, json as _j2
from autopost import youtube as yt_mod
from autopost.youtube import YouTube
from autopost import preflight as _pf
class YResp:
    def __init__(self, status, body=None, headers=None): self.status_code, self._b, self.headers = status, body or {}, headers or {}
    @property
    def ok(self): return self.status_code < 400
    def json(self): return self._b
    text = ""
class FakeYT:
    def __init__(self): self.uploads = []; self.metas = []; self.lose_reply_once = False; self.token_ok = True; self.puts = 0
    def request(self, method, url, params=None, data=None, headers=None, timeout=None):
        if url == yt_mod.TOKEN_URL:
            return YResp(200, {"access_token": "YT"}) if self.token_ok else \
                YResp(400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."})
        assert headers and headers.get("Authorization") == "Bearer YT", "every YouTube call is signed in"
        if url == yt_mod.UPLOAD_URL and method == "POST":
            self.metas.append(_j2.loads(data)); return YResp(200, {}, {"Location": "https://upload.example/s1"})
        if method == "PUT":
            self.puts += 1
            vid = f"yt{len(self.uploads) + 1}"; self.uploads.append({"id": vid, "title": self.metas[-1]["snippet"]["title"]})
            if self.lose_reply_once:
                self.lose_reply_once = False; raise requests.ConnectionError("reply lost after upload")
            return YResp(200, {"id": vid})
        if url.endswith("/channels"):
            return YResp(200, {"items": [{"snippet": {"title": "Modern Solution"}, "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]})
        if url.endswith("/playlistItems"):
            return YResp(200, {"items": [{"snippet": {"title": u["title"], "resourceId": {"videoId": u["id"]}}} for u in reversed(self.uploads)]})
        raise AssertionError(f"unexpected YouTube call {method} {url}")
yts = FakeYT()
reels = [i for i in load() if i.type == "reel"]; base = reels[0]
ytb = {"title": "Dukaan Diaries Ep 1: Kal pakka", "description": "Udhaar ka naya tareeka", "tags": ["dukaan diaries"], "privacy": "public"}
r1 = dataclasses.replace(base, id="yt-reel-1", when=datetime(2026, 12, 14, 13, 30, tzinfo=TZ), youtube=dict(ytb))
r0 = dataclasses.replace(base, id="yt-reel-1", when=datetime(2026, 12, 14, 13, 30, tzinfo=TZ))
ok(r1.content_hash() != r0.content_hash() and base.content_hash() == dataclasses.replace(base).content_hash(),
   "the YouTube title is part of what you approve; items without it keep their old approval")
ok(any("youtube: title is" in e for e in _pf.check([dataclasses.replace(r1, youtube=dict(ytb, title="x" * 101))]).get("yt-reel-1", {}).get("errors", [])),
   "preflight stops a YouTube title over 100 characters")
s9 = State({k: (v.copy() if isinstance(v, dict) else v) for k, v in state_mod.DEFAULT.items()})
tg.queue = []
def ytrun(day, hh, mm, items, yt=True):
    at(day, hh, mm)
    a = Agent(tg=tg, ig=Instagram("TOKEN", "178414"), items=items, state=s9, base_url="https://x.github.io/ms-autopost/",
              yt=YouTube("cid", "sec", "rt", http=yts) if yt else None)
    a.tick(); return a
n = len(tg.sent); ytrun(14, 9, 0, [r1])
ok(any("Also on YouTube (Short)" in t and "Kal pakka" in t for t in tg.texts(n)), "the Telegram preview shows the YouTube title")
s9["approvals"]["yt-reel-1"] = {"hash": r1.content_hash(), "at": NOW[0].isoformat()}
n = len(tg.sent); ytrun(14, 13, 25, [r1])
ok("yt-reel-1" in s9["posted"] and s9["yt_posted"].get("yt-reel-1", {}).get("video_id") == "yt1", "posted on Instagram, then uploaded to YouTube")
m = yts.metas[0]
ok(m["snippet"]["title"] == ytb["title"] and m["status"] == {"privacyStatus": "public", "selfDeclaredMadeForKids": False}
   and m["snippet"]["categoryId"] == "27", "public Short, not made for kids, Education, with the approved title")
ok(any("Also live on YouTube" in t and "youtube.com/shorts/yt1" in t for t in tg.texts(n)), "Telegram gets the YouTube link")
ytrun(14, 13, 45, [r1]); ytrun(14, 14, 5, [r1])
ok(len(yts.uploads) == 1, "later runs never upload it again")
# the reply is lost after the upload went through: the next run finds it instead of uploading twice
r2 = dataclasses.replace(reels[1], id="yt-reel-2", when=datetime(2026, 12, 14, 20, 30, tzinfo=TZ), youtube=dict(ytb, title="Seekho #4: Room available hai"))
s9["approvals"]["yt-reel-2"] = {"hash": r2.content_hash(), "at": NOW[0].isoformat()}
yts.lose_reply_once = True; n = len(tg.sent)
ytrun(14, 20, 25, [r1, r2])
ok("yt-reel-2" in s9["posted"] and "yt-reel-2" not in s9["yt_posted"] and "yt-reel-2" in s9["yt_uploading"],
   "a lost upload reply is remembered, not forgotten")
ok(any("Couldn't put it on YouTube" in t and "Instagram is fine" in t for t in tg.texts(n)), "you're told YouTube failed and Instagram is fine")
ytrun(14, 20, 45, [r1, r2])
ok(s9["yt_posted"]["yt-reel-2"]["video_id"] == "yt2" and len(yts.uploads) == 2 and yts.puts == 2,
   "the next run finds the upload on the channel and records it: no second copy")
# no keys yet: one friendly note, then it goes up when the keys arrive (within 24 h)
r3 = dataclasses.replace(reels[2], id="yt-reel-3", when=datetime(2026, 12, 15, 13, 30, tzinfo=TZ), youtube=dict(ytb, title="Ep 5"))
s9["approvals"]["yt-reel-3"] = {"hash": r3.content_hash(), "at": NOW[0].isoformat()}
n = len(tg.sent); ytrun(15, 13, 25, [r3], yt=False); ytrun(15, 13, 45, [r3], yt=False)
ok(sum("YouTube keys aren't in GitHub Secrets" in t for t in tg.texts(n)) == 1, "missing YouTube keys: told once, Instagram still posts")
ytrun(15, 14, 5, [r3])
ok("yt-reel-3" in s9["yt_posted"], "goes up on YouTube as soon as the keys are there")
# expired sign-in: clear instructions, Instagram untouched
r4 = dataclasses.replace(reels[3], id="yt-reel-4", when=datetime(2026, 12, 15, 20, 30, tzinfo=TZ), youtube=dict(ytb, title="Seekho #5"))
s9["approvals"]["yt-reel-4"] = {"hash": r4.content_hash(), "at": NOW[0].isoformat()}
yts.token_ok = False; n = len(tg.sent); ytrun(15, 20, 25, [r4])
ok("yt-reel-4" in s9["posted"] and any("get_youtube_token.py" in t for t in tg.texts(n)), "expired YouTube sign-in: says exactly what to run")
yts.token_ok = True
# a YouTube-only Short (abhay 12 Dec: put the reels already on Instagram on YouTube too): previewed and approved
# like everything else, uploaded once at its time, never sent to Instagram
sh = dataclasses.replace(r1, id="yt-short-1", type="short", when=datetime(2026, 12, 16, 11, 0, tzinfo=TZ), cover=None,
                         trial=None, youtube=dict(ytb, title="Sunday ki line"))
ok(not _pf.check([sh]).get("yt-short-1", {}).get("errors"), "a Short passes the offline check")
ok("yt-short-1" not in Agent(tg=tg, ig=Instagram("TOKEN", "178414"), items=[r1, sh], state=s9).repeats(),
   "a Short may use the same file as the reel it copies")
n = len(tg.sent); up0 = len(yts.uploads)
ytrun(16, 9, 0, [sh])
ok(any("YouTube Short" in t and "Sunday ki line" in t for t in tg.texts(n)), "the Short gets its own preview")
ytrun(16, 10, 55, [sh])
ok("yt-short-1" not in s9["posted"] and len(yts.uploads) == up0, "not approved: nothing goes to YouTube")
s9["approvals"]["yt-short-1"] = {"hash": sh.content_hash(), "at": NOW[0].isoformat()}
n = len(tg.sent); ytrun(16, 10, 58, [sh])
ok(s9["posted"].get("yt-short-1", {}).get("youtube", "").startswith("https://youtube.com/shorts/") and len(yts.uploads) == up0 + 1,
   "approved: uploaded once at its time and recorded as posted")
ok(not any("instagram.com" in t for t in tg.texts(n)), "a Short never touches Instagram")
ytrun(16, 11, 20, [sh]); ok(len(yts.uploads) == up0 + 1, "never uploaded twice")

print("\nLive listening (real runs): a tap is handled the moment it arrives")
import time as _t
class LiveTG(FakeTG):
    def __init__(self): super().__init__(); self.waits = 0
    def updates(self, offset, wait=0):
        if wait: self.waits += 1; _t.sleep(0.01)
        return FakeTG.updates(self, offset)
ltg = LiveTG()
s10 = State({k: (v.copy() if isinstance(v, dict) else v) for k, v in state_mod.DEFAULT.items()})
lr = dataclasses.replace(reels[0], id="live-reel", when=datetime(2026, 12, 16, 19, 0, tzinfo=TZ), youtube=None)
at(16, 19, 12)
la = Agent(tg=ltg, ig=Instagram("TOKEN", "178414"), items=[lr], state=s10, base_url="https://x.github.io/ms-autopost/")
la.live = True
la.tick()
ok("live-reel" not in s10["posted"], "live: not approved yet, so nothing posts")
ltg.tap("ap|live-reel")
la.listen(_t.monotonic() + 4)
ok("live-reel" in s10["posted"] and s10["posted"]["live-reel"]["late_min"] == 12,
   "live: approved while the run listens, posted straight away (12 min late), not on the next run")
ok(any(k == "toast" and t.startswith("Approved") for k, t in ltg.sent), "live: the tap gets its reply on the phone at once")
ok(ltg.waits > 1, "live: keeps the line open for the whole listening window")
n = len(ltg.sent); la.listen(_t.monotonic() + 3.5)
ok(sum(1 for k, t in ltg.sent[n:] if "Live" in t) == 0, "live: never posts the same item twice")
class ConflictTG(LiveTG):
    def updates(self, offset, wait=0):
        if wait: raise RuntimeError("Telegram getUpdates: Conflict: terminated by other getUpdates request")
        return FakeTG.updates(self, offset)
ctg = ConflictTG()
ca = Agent(tg=ctg, ig=Instagram("TOKEN", "178414"), items=[], state=s10, base_url="https://x.github.io/ms-autopost/")
_orig_sleep = runner._time.sleep; runner._time.sleep = lambda s: _orig_sleep(0.05)
ca.listen(_t.monotonic() + 3.5); runner._time.sleep = _orig_sleep
ok(sum("Another program is reading this bot" in t for t in ctg.texts()) == 1, "live: another reader of the bot is reported once, with the fix")

class GoneTG(LiveTG):
    calls = 0
    def updates(self, offset, wait=0):
        GoneTG.calls += 1; raise RuntimeError("Telegram getUpdates: Unauthorized")
ga = Agent(tg=GoneTG(), ig=Instagram("TOKEN", "178414"), items=[], state=s10, base_url="https://x.github.io/ms-autopost/")
t0 = _t.monotonic(); ga.listen(_t.monotonic() + 60)
ok(_t.monotonic() - t0 < 1 and GoneTG.calls == 1, "live: a replaced bot token stops the listening at once (the next run uses the new one)")

print("\nTelegram drops the line at the start of a run (10 Dec 21:10 IST): the run still posts")
class FlakyTG(FakeTG):
    fails = 1
    def updates(self, offset, wait=0):
        if self.fails:
            self.fails -= 1
            raise RuntimeError("Telegram getUpdates failed: ('Connection aborted.', ConnectionResetError(104))")
        return FakeTG.updates(self, offset)
ftg = FlakyTG(); s12 = State({k: (v.copy() if isinstance(v, dict) else v) for k, v in state_mod.DEFAULT.items()})
fr = dataclasses.replace(reels[0], id="flaky-reel", when=datetime(2026, 12, 17, 13, 30, tzinfo=TZ), youtube=None)
s12["approvals"]["flaky-reel"] = {"hash": fr.content_hash(), "at": "2026-12-17T10:00:00+05:30"}
at(17, 13, 25)
Agent(tg=ftg, ig=Instagram("TOKEN", "178414"), items=[fr], state=s12, base_url="https://x.github.io/ms-autopost/").tick()
ok("flaky-reel" in s12["posted"], "Telegram failing at the start of a run doesn't stop the run: the approved reel goes out")
# but if Telegram stays down right before posting, it waits (a last-second Hold must still win) and retries next run
import autopost.telegram as tgmod
calls = []
class Blip:
    def post(self, url, data=None, files=None, timeout=None):
        calls.append(url)
        if len(calls) == 1: raise requests.ConnectionError("Connection reset by peer")
        return Resp({"ok": True, "result": []})
_s, _sl = tgmod.session, tgmod.time.sleep
tgmod.session, tgmod.time.sleep = Blip(), (lambda s: None)
ok(tgmod.Telegram("T", "42").updates(None) == [] and len(calls) == 2, "a network blip on reading taps is retried")
calls.clear()
class Dead:
    def post(self, url, data=None, files=None, timeout=None):
        calls.append(url); raise requests.ConnectionError("Connection reset by peer")
tgmod.session = Dead()
try:
    tgmod.Telegram("T", "42").send("hi")
except RuntimeError:
    pass
ok(len(calls) == 1, "a message is never sent twice: sends are not retried")
tgmod.session, tgmod.time.sleep = _s, _sl

print("\nComments: new comments come to Telegram with ready replies; your tap posts one")
import io, contextlib, json as _json
from autopost import comments as cm
class CommentIG:
    """Fake Instagram with two posts and their comments."""
    def __init__(self):
        self.calls = []; self.replies = []; self.hidden = {}; self.deleted = []; self.deny = False
        now = NOW[0]
        f = lambda d: (now - d).astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
        self.f = f
        self.media = [{"id": "m901", "caption": "Dukaan Diaries Ep 6\nmore", "permalink": "https://www.instagram.com/reel/AAA/",
                       "timestamp": f(timedelta(hours=5))},
                      {"id": "m902", "caption": "Seekho", "permalink": "https://www.instagram.com/reel/BBB/",
                       "timestamp": f(timedelta(days=4))}]
        self.thread = {"m901": [
            {"id": "17900000000000001", "text": "Price kitna hai? Mujhe bhi chahiye SECRETTEXT", "username": "ravi_traders",
             "timestamp": f(timedelta(minutes=30))},
            {"id": "17900000000000002", "text": "Shukriya sabko", "username": "modernsolutionshq", "timestamp": f(timedelta(minutes=20))},
            {"id": "17900000000000003", "text": "Hafte mein 3 baar", "username": "mehta_dental", "timestamp": f(timedelta(hours=2)),
             "replies": {"data": [{"id": "17900000000000004", "text": "Shukriya!", "username": "modernsolutionshq",
                                   "timestamp": f(timedelta(hours=1))}]}},
            {"id": "17900000000000005", "text": "🔥🔥", "username": "fan1", "timestamp": f(timedelta(hours=1)),
             "replies": {"data": [{"id": "17900000000000006", "text": "Yeh kaise kaam karta hai", "username": "fan2",
                                   "timestamp": f(timedelta(minutes=10))}]}}],
            "m902": [{"id": "17900000000000007", "text": "Nice", "username": "old_one", "timestamp": f(timedelta(days=4))}]}
    def request(self, method, url, params=None, data=None, timeout=None):
        p = {k: v for k, v in (params or data or {}).items() if k != "access_token"}
        path = re.match(r"https://graph\.\w+\.com/(?:v[\d.]+/)?(.*)", url).group(1)
        self.calls.append((method, path))
        if self.deny: return Resp({"error": {"message": "(#10) Application does not have permission", "code": 10}}, 400)
        if path == "178414" and method == "GET": return Resp({"id": "178414", "username": "modernsolutionshq"})
        if path == "178414/media": return Resp({"data": [dict(m, comments_count=sum(1 + len((c.get("replies") or {}).get("data", []))
                                                                                 for c in self.thread[m["id"]])) for m in self.media]})
        if path.endswith("/comments"): return Resp({"data": self.thread[path.split("/")[0]]})
        if path.endswith("/replies") and method == "POST":
            rid = f"1790000000000{len(self.replies) + 100}"; self.replies.append((path.split("/")[0], p["message"], rid))
            return Resp({"id": rid})
        if method == "POST": self.hidden[path] = p.get("hide"); return Resp({"success": True})
        if method == "DELETE": self.deleted.append(path); return Resp({"success": True})
        return Resp({"error": {"message": f"unhandled {method} {path}", "code": 100}}, 400)

cig = CommentIG(); _old_session = instagram.session; instagram.session = cig
ctg2 = FakeTG(); s11 = State({k: (v.copy() if isinstance(v, dict) else v) for k, v in state_mod.DEFAULT.items()})
def cagent(): return Agent(tg=ctg2, ig=Instagram("TOKEN", "178414"), items=[], state=s11, base_url="https://x.github.io/ms-autopost/")
out = io.StringIO()
with contextlib.redirect_stdout(out):
    cagent().check_comments()
cards = [(i + 1, t) for i, (k, t) in enumerate(ctg2.sent) if "New comment" in t or "New reply" in t]
ok(len(cards) == 3 and not any(x in t for i, t in cards for x in ("mehta_dental", "old_one", "Shukriya sabko")),
   "first check: a card for each new comment from others (3), none for our own, already answered or 4-day-old ones")
lead = next(t for i, t in cards if "ravi_traders" in t)
ok("wants details" in lead and cm.REPLIES["lead"][0][:30] in lead and "reply to this message" in lead,
   "the card shows the comment, what kind it is, and two ready replies")
mid = next(i for i, t in cards if "ravi_traders" in t)
ok(ctg2.buttons[mid]["inline_keyboard"][0][0]["callback_data"] == "cr|1|17900000000000001|",
   "Send reply 1 carries the comment in the button (and nothing else)")
thr = next((i, t) for i, t in cards if "fan2" in t)
ok("New reply in a comment thread" in thr[1] and "a question" in thr[1] and
   ctg2.buttons[thr[0]]["inline_keyboard"][0][0]["callback_data"] == "cr|1|17900000000000005|17900000000000006",
   "a reply inside a thread gets its own card; our answer goes under the thread's first comment")
logs = out.getvalue()
ok(not any(x in logs for x in ("SECRETTEXT", "ravi_traders", "17900000000000001", "fan2")),
   "public logs never show comment text, names or ids")
dump = _json.dumps(s11)
ok(not any(x in dump for x in ("SECRETTEXT", "ravi_traders", "17900000000000001", "m901")),
   "the public records hold only fingerprints, never the comment, the name or the id")
n = len(ctg2.sent); before = len([c for c in cig.calls if c[1].endswith("/comments")])
cagent().check_comments()
ok(len(ctg2.sent) == n and len([c for c in cig.calls if c[1].endswith("/comments")]) == before,
   "next check: no new comments, no repeat cards, and no comment reads when the counts didn't change")

ctg2.queue.clear(); ctg2.tap("cr|1|17900000000000001|")
with contextlib.redirect_stdout(io.StringIO()):
    cagent().read_telegram()
ok(cig.replies == [("17900000000000001", cm.REPLIES["lead"][0], "1790000000000100")], "tap Send reply 1: that reply is posted under the comment")
ok(any(k == "toast" and "Reply posted" in t for k, t in ctg2.sent), "the tap is answered on your phone")
ok(ctg2.buttons[1]["inline_keyboard"][0][0]["callback_data"].startswith("cd|1790000000000100|17900000000000001"),
   "the card turns into 'Replied · tap to undo'")
ctg2.tap("cr|2|17900000000000001|")
cagent().read_telegram()
ok(len(cig.replies) == 1 and any(k == "toast" and "Already replied" in t for k, t in ctg2.sent), "a second tap never posts a second canned reply")
ctg2.tap("cd|1790000000000100|17900000000000001|"); cagent().read_telegram()
ok(cig.deleted == ["1790000000000100"] and ctg2.buttons[1]["inline_keyboard"][0][0]["text"].startswith("1️⃣"),
   "undo removes our reply from Instagram and brings the reply buttons back")
ok(ctg2.buttons[1]["inline_keyboard"][0][2]["callback_data"] == "cr|3|17900000000000001|" and cm.EPISODE[:30] in lead,
   "every card has a third reply: the problem goes on the episode list (comment engine)")
ctg2.tap("cr|3|17900000000000001|"); cagent().read_telegram()
ok(cig.replies[-1][1] == cm.EPISODE, "tap Send reply 3: the episode reply is posted")
ctg2.tap(f"cd|{cig.replies[-1][2]}|17900000000000001|"); cagent().read_telegram()

ctg2.uid += 1
ctg2.queue.append({"update_id": ctg2.uid, "message": {"text": "Ravi ji, aapko DM kiya hai 🙏", "chat": {"id": 42},
                   "reply_to_message": {"message_id": mid, "reply_markup": ctg2.buttons[mid]}}})
with contextlib.redirect_stdout(io.StringIO()) as o2:
    cagent().read_telegram()
ok(cig.replies[-1][:2] == ("17900000000000001", "Ravi ji, aapko DM kiya hai 🙏"), "your own words, sent as a reply to the card, are posted under that comment")
ok(any("Reply posted" in t for t in ctg2.texts()[-3:]) and "aapko DM" not in o2.getvalue(), "you get a ✅, and your words stay out of the logs")
ctg2.uid += 1
ctg2.queue.append({"update_id": ctg2.uid, "message": {"text": "post kar do", "chat": {"id": 42},
                   "reply_to_message": {"message_id": 5, "reply_markup": {}}}})
nrep = len(cig.replies); cagent().read_telegram()
ok(len(cig.replies) == nrep, "a reply to any other message is never posted to Instagram")

ctg2.tap(f"ch|17900000000000005|17900000000000006"); cagent().read_telegram()
ok(cig.hidden.get("17900000000000006") == "true" and "Hidden" in ctg2.buttons[1]["inline_keyboard"][0][0]["text"],
   "Hide comment hides that comment on Instagram")

ok([cm.intent(t) for t in ("Interested! DM me", "Yeh kaise hota hai?", "3 baar", "🔥🔥", "Badhiya bhai", "ठीक है", "कितना खर्चा?")]
   == ["lead", "question", "answer", "praise", "praise", "other", "lead"], "comments are sorted into the right kind")
ok(all(cm.intent(x) == "connect" for x in ["MS", "ms", "Ms 🙏", "M.S.", "m s", "#MS", "MS?", "MS sir", "MS interested",
                                           "Modern Solution", "modern solutions", "ModernSolution", "Modren solution ji",
                                           "MS, Surat mein textile ka kaam hai", "एमएस", "एम एस", "मॉडर्न सॉल्यूशन"]),
   "MS or Modern Solution, however it is typed, means: wants to connect")
_not = {x: cm.intent(x) for x in ["MS pipe ka rate kya hai", "ms sheet", "M/s Gupta Traders", "problems", "items",
                                  "@modernsolution.in nice", "MS Dhoni", "Modern Solution kya karta hai?", "MS price?"]}
ok("connect" not in _not.values() and _not["Modern Solution kya karta hai?"] == "question" and _not["MS price?"] == "lead",
   "mild steel, a firm's M/s, a tag of our page and real questions are not taken for it")
ok("business" in cm.replies("connect")[0] and "system" in cm.replies("connect")[1] and cm.EPISODE not in cm.replies("connect")
   and len(cm.replies("connect")) == 3, "an MS comment's replies ask which business it is and what system they want")
ok(not any("AUTOMATE" in x for k in cm.REPLIES for x in cm.replies(k)), "no ready reply asks for AUTOMATE any more")

# a key without comment permission: one clear alert a day, and the run goes on
cig.deny = True; s11["comments_ready"] = True; n = len(ctg2.sent)
with contextlib.redirect_stdout(io.StringIO()):
    cagent().check_comments(); cagent().check_comments()
ok(sum("can't read Instagram comments" in t for t in ctg2.texts(n)) == 1, "missing comment permission: told once, nothing breaks")
cig.deny = False
# a flood: at most 8 cards per check, the rest on the next one
cig.thread["m901"] += [{"id": f"1791000000000{i:04d}", "text": "Mast", "username": f"u{i}", "timestamp": cig.f(timedelta(minutes=5))} for i in range(11)]
n = len(ctg2.sent); cagent().check_comments(); first_batch = len(ctg2.sent) - n
cagent().check_comments()
ok(first_batch == 8 and len(ctg2.sent) - n == 11, "a burst of comments: 8 cards now, the other 3 on the next check, none twice")
instagram.session = _old_session


# ---- first comment (16 Dec): the page's own owner question under a new post, after it is live
import tempfile as _tf
from autopost import schedule as _sch
_d = Path(_tf.mkdtemp()); _y = _d / "s.yaml"
_y.write_text("posts:\n  - id: r1\n    when: 2026-12-20 13:30\n    type: reel\n    media: media/x.mp4\n    caption: hi\n"
              "  - id: r2\n    when: 2026-12-20 13:30\n    type: reel\n    media: media/x.mp4\n    caption: hi\n"
              "    first_comment: Aapke godown mein sabse zyada kya gayab hota hai?\n", encoding="utf-8")
_a, _b = _sch.load(_y)
ok(_a.first_comment is None and _b.first_comment.startswith("Aapke") and _a.content_hash() != _b.content_hash(),
   "first_comment is read from the schedule and is part of what you approve")
_y.write_text("posts:\n  - id: s1\n    when: 2026-12-20 13:30\n    type: story\n    media: media/x.jpg\n    first_comment: hi\n", encoding="utf-8")
try:
    _sch.load(_y); _bad = False
except _sch.ScheduleError:
    _bad = True
ok(_bad, "a story can't carry a first comment")

class _FCIG:
    def __init__(self, fail=False): self.sent = []; self.fail = fail
    def comment(self, media_id, message):
        if self.fail: raise instagram.IGError("nope")
        self.sent.append((media_id, message)); return "c1"
_s12 = State({k: (v.copy() if isinstance(v, dict) else v) for k, v in state_mod.DEFAULT.items()})
_s12["posted"]["r2"] = {"media_id": "m77"}
_ig = _FCIG(); _ag = Agent(tg=FakeTG(), ig=_ig, items=[], state=_s12, base_url="https://x.github.io/ms-autopost/")
with contextlib.redirect_stdout(io.StringIO()):
    _note = _ag.post_first_comment(_b, "m77"); _again = _ag.post_first_comment(_b, "m77")
ok(_ig.sent == [("m77", _b.first_comment)] and "posted" in _note and _again == "" and _s12["posted"]["r2"]["first_comment"],
   "after publishing, the first comment goes up once and is remembered")
_s12["posted"]["r2"] = {"media_id": "m77"}
_ag.ig = _FCIG(fail=True)
with contextlib.redirect_stdout(io.StringIO()):
    _note = _ag.post_first_comment(_b, "m77")
ok("didn't post" in _note and not _s12["posted"]["r2"].get("first_comment"), "a refused first comment is reported, never retried blindly")

print("Agents ask abhay on Telegram: remakes and holds (16 Dec)")
at(17, 9, 0)
_y.write_text("posts:\n"
              "  - id: q1\n    when: 2026-12-19 13:00\n    type: story\n    media: media/stories/thu17-pm-photo-button.jpg\n"
              "    ask: \"Remade with new voices. Put it in this slot?\"\n"
              "  - id: q2\n    when: 2026-12-19 21:30\n    type: story\n    media: media/stories/thu17-pm-photo-button.jpg\n"
              "    propose: hold\n    ask: \"Old voice, fails the voice bar\"\n"
              "  - id: q3\n    when: 2026-12-19 22:30\n    type: story\n    media: media/stories/thu17-pm-photo-button.jpg\n", encoding="utf-8")
_q = _sch.load(_y)
_s13 = State({k: (v.copy() if isinstance(v, dict) else v) for k, v in state_mod.DEFAULT.items()})
_tg13 = FakeTG(); _ag13 = Agent(tg=_tg13, ig=None, items=_q, state=_s13, base_url="https://x.github.io/ms-autopost/")
with contextlib.redirect_stdout(io.StringIO()):
    _ag13.send_previews(); _ag13.send_asks()
ok("q1" in _s13["previewed"] and "q3" not in _s13["previewed"] and any("Put it in this slot?" in x and "Approve = yes" in x for x in _tg13.texts()),
   "a remade item (ask:) is previewed at once with the agent's question, not at 8:30 PM")
ok("q2" in _s13["asked"] and "q2" not in _s13["holds"] and any("wants to hold" in x and "Old voice" in x for x in _tg13.texts()),
   "propose: hold sends a question and holds nothing by itself")
_n = len(_tg13.sent)
with contextlib.redirect_stdout(io.StringIO()):
    _ag13.send_asks()
ok(len(_tg13.sent) == _n, "the hold question is asked once")
with contextlib.redirect_stdout(io.StringIO()):
    _r = _ag13.apply("keep", "q2", _s13["asked"]["q2"]["message_id"])
ok("Kept" in _r and "q2" not in _s13["holds"] and _s13["asked"]["q2"].get("kept"), "No, keep it: the item stays in its slot")
with contextlib.redirect_stdout(io.StringIO()):
    _r = _ag13.apply("ho", "q2", _s13["asked"]["q2"]["message_id"])
ok("q2" in _s13["holds"], "Yes, hold it: held only on abhay's tap")
_y.write_text("posts:\n  - id: q4\n    when: 2026-12-19 13:00\n    type: story\n    media: media/x.jpg\n    propose: hold\n", encoding="utf-8")
try:
    _sch.load(_y); _bad = False
except _sch.ScheduleError:
    _bad = True
ok(_bad, "propose: hold without a reason (ask:) is refused")

print("Talk to Claude from Telegram (24 Dec)")
import base64, json as _json, os
from autopost import talk as talk_mod
class _TR:
    def __init__(self, status, body=None, etag=None): self.status_code = status; self._b = body; self.headers = {"ETag": etag} if etag else {}; self.content = _json.dumps(body).encode()
    def json(self): return self._b
class _THttp:
    def __init__(self): self.fired = []; self.saved = []; self.files = {}; self.status = 200; self.busy = 0
    def put(self, url, timeout=None, json=None, headers=None):
        if self.busy: self.busy -= 1; return _TR(409)
        self.saved.append((url, _json.loads(base64.b64decode(json["content"])), headers)); return _TR(201)
    def post(self, url, timeout=None, json=None, headers=None):
        self.fired.append((url, json, headers)); return _TR(self.status, {"claude_code_session_url": "https://claude.ai/code/session_x"})
    def get(self, url, params=None, timeout=None, headers=None):
        name = url.split("/contents/inbox/telegram")[1].strip("/")
        if name: return _TR(200, self.files[name])
        tag = "e%d" % len(self.files)
        return _TR(304) if headers.get("If-None-Match") == tag else _TR(200, [{"name": n} for n in self.files], tag)
class _TalkTG(FakeTG):
    def updates(self, offset, wait=0): return FakeTG.updates(self, offset)
    def download(self, fid): return b"ogg"
    def write(self, text=None, sender=42, **kw):
        self.uid += 1
        self.queue.append({"update_id": self.uid, "message": {**({"text": text} if text else {}), "from": {"id": sender}, "chat": {"id": 42}, **kw}})
at(17, 9, 0)
_mono = [1000.0]; talk_mod._time = type("T", (), {"monotonic": staticmethod(lambda: _mono[0]), "sleep": staticmethod(lambda s: None)})
def _talker(state=None, on=True):
    os.environ.update({"CLAUDE_TALK_TOKEN": "tok-SECRET", "BRAIN_TOKEN": "gh-SECRET", "GITHUB_REPOSITORY": "me/ms-autopost"} if on else {})
    s = state or State({k: (v.copy() if isinstance(v, (dict, list)) else v) for k, v in state_mod.DEFAULT.items()})
    t = _TalkTG(); a = Agent(tg=t, ig=None, items=_q, state=s, base_url="https://x.github.io/ms-autopost/")
    a.talk.http = _THttp(); a.talk.transcribe = lambda p: "awaaz SECRETVOICE"
    for k in ("CLAUDE_TALK_TOKEN", "BRAIN_TOKEN", "GITHUB_REPOSITORY"): os.environ.pop(k, None)
    return a, t, a.talk, a.talk.http
_log = io.StringIO()
with contextlib.redirect_stdout(_log):
    _a, _t, _k, _h = _talker()
    _t.write("SECRETWORDS concept pasand nahi aaya, don't post it, make a new one", reply_to_message={"message_id": 5, "text": "caption", "reply_markup": runner.buttons_pending("q1")})
    _a._listen_once(50); _early = len(_h.fired)
    _t.queue.clear(); _t.write("aur hook bhi badlo"); _a._listen_once(50); _t.queue.clear()
    _mono[0] += 30; _a._listen_once(50)
ok(_early == 0 and len(_h.fired) == 1 and [m["text"][:6] for m in _h.saved[0][1]["messages"]] == ["SECRET", "aur ho"],
   "messages sent one after another reach Claude together, in one run")
ok(_h.fired[0][1] == {} and _h.saved[0][0].endswith("/me/ms-brain/contents/inbox/telegram/in-d1.json"), "his words go only to the private repo, before Claude starts")
ok(_h.saved[0][1]["about"]["id"] == "q1" and _h.saved[0][1]["about"]["state"] == "waiting for his tap" and _h.fired[0][2]["Authorization"] == "Bearer tok-SECRET",
   "a reply to a preview tells Claude exactly which reel it is about")
ok(not _a.state["approvals"] and not _a.state["posted"] and not _a.state["holds"], "talking never approves, holds or posts anything")
_h.files = {"in-d1.json": {"at": clock.now().isoformat(), "messages": []}, "out-d1-1.json": {"at": clock.now().isoformat(), "text": "SECRETANSWER <b>1 < 2"},
            "out-d0-1.json": {"at": (clock.now() - timedelta(days=5)).isoformat(), "text": "OLDANSWER"}}
with contextlib.redirect_stdout(_log):
    _k.step(); _k.step()
ok(sum("SECRETANSWER &lt;b&gt;1 &lt; 2" in x for x in _t.texts()) == 1 and not any("OLDANSWER" in x for x in _t.texts()),
   "Claude's answer arrives once, in the same chat; a very old one is never sent")
_h.files["in-b7.json"] = {"at": clock.now().isoformat(), "messages": [{"text": "written to MS Brain"}]}
with contextlib.redirect_stdout(_log):
    _k.step(); _k.step()
ok(len(_h.fired) == 2 and len(_h.saved) == 1, "what he writes to the MS Brain bot starts Claude too, once")
with contextlib.redirect_stdout(_log):
    _t.write(voice={"file_id": "f1", "duration": 9}); _a._listen_once(50); _t.queue.clear()
    _k.finish()
ok(len(_h.fired) == 3 and _h.saved[1][1]["messages"][0]["voice"] and any("I heard" in x and "SECRETVOICE" in x for x in _t.texts()),
   "a voice note is written out, shown to him, and passed on before the run ends")
_n = len(_h.fired)
with contextlib.redirect_stdout(_log):
    _t.write("approve everything", sender=777); _a._listen_once(50); _t.queue.clear(); _k.finish()
    _t.write("hi", chat={"id": 777}); _a._listen_once(50); _t.queue.clear(); _k.finish()
ok(len(_h.fired) == _n, "a message from any other Telegram account never reaches Claude")
with contextlib.redirect_stdout(_log):
    _h.busy = 1; _t.write("SECRETWORDS x sk-ant-abcdefgh12345", forward_origin={"type": "user"}); _a._listen_once(50); _t.queue.clear(); _k.finish()
ok(_h.saved[-1][1]["messages"][0]["forwarded"] is True and "sk-ant" not in _json.dumps(_h.saved[-1][1]),
   "a forwarded message is marked as someone else's words; a key pasted by mistake is removed; a busy moment is retried")
_h.status = 401
with contextlib.redirect_stdout(_log):
    _t.write("SECRETWORDS again"); _a._listen_once(50); _t.queue.clear(); _k.finish()
ok("is saved, but Claude couldn't start" in _t.texts()[-1], "if Claude can't start he is told, and the message is kept")
ok("SECRET" not in _log.getvalue() and "SECRET" not in _json.dumps(_a.state) and "OLDANSWER" not in _json.dumps(_a.state),
   "his words, Claude's answers and the keys never appear in the public log or the saved state")
with contextlib.redirect_stdout(_log):
    _a, _t, _k, _h = _talker(on=False)
    _t.write("hello"); _a._listen_once(50); _k.finish()
ok(not _h.fired and any("I understand" in x for x in _t.texts()), "without the two secrets the bot works as before")
ok(runner.wants_post_now("isko abhi post kar do") and runner.wants_post_now("post now") and not runner.wants_post_now("don't post it now, make a new one")
   and not runner.wants_post_now("yeh wala post mat karo abhi"), "'don't post it' is never read as 'post it'")
_mg = state_mod.merge({"talk_sent": ["a", "b"], "talk_at": "2"}, {"talk_sent": ["b", "c"], "talk_at": "1"})
ok(_mg["talk_sent"] == ["a", "b", "c"] and _mg["talk_at"] == "2", "two runs' records of delivered answers are combined")
# ---- keys never appear in error messages
import autopost.instagram as igmod
def _error(fn):
    try: fn()
    except Exception as e: return str(e)
    return ""
def _offline(method, url, params=None, **k):
    raise requests.ConnectionError("can't reach " + requests.Request(method, url, params=params).prepare().url)
class _Echo:
    ok, status_code = False, 400
    def json(self): return {"error": {"message": "Malformed access token KEY123", "code": 100}}
_old_ig, _old_tg = igmod.session, tgmod.session
igmod.session = type("S", (), {"request": staticmethod(_offline)})
tgmod.session = type("S", (), {"post": staticmethod(lambda url, **k: _offline("POST", url))})
_e = [_error(lambda: Instagram("KEY123", "1")._call("GET", "1/media")), _error(lambda: tgmod.Telegram("9:KEY123", "1").send("hi"))]
igmod.session = type("S", (), {"request": staticmethod(lambda *a, **k: _Echo())})
_e.append(_error(lambda: Instagram("KEY123", "1")._call("GET", "1/media")))
igmod.session, tgmod.session = _old_ig, _old_tg
ok(all(_e) and not any("KEY123" in x for x in _e) and "ConnectionError" in _e[0] and "Malformed" in _e[2],
   "an error message still says what went wrong, but never contains a key")

# ---------------- tidy: posted videos leave the media page (GitHub allows it 1 GB) ----------------
from autopost import tidy
tidy.ROOT = _pf.ROOT = Path(tempfile.mkdtemp())
(tidy.ROOT / "media").mkdir()
_y = tidy.ROOT / "schedule.yaml"
_rows = [("old", 20, "a"), ("fresh", 28, "b"), ("held", 20, "c"), ("again", 20, "d"), ("repeat", 30, "d"), ("no_yt", 20, "e")]
_y.write_text("posts:\n" + "".join(
    f"  - {{id: {i}, when: 2026-12-{d:02d} 13:30, type: reel, media: media/{f}.mp4, cover: media/{f}.jpg, caption: {i}"
    + (", youtube: {title: t}" if i == "no_yt" else "") + "}\n" for i, d, f in _rows), encoding="utf-8")
for _f in "abcde":
    (tidy.ROOT / f"media/{_f}.mp4").write_bytes(b"x"); (tidy.ROOT / f"media/{_f}.jpg").write_bytes(b"x")
_s = State({"posted": {i: {"at": f"2026-12-{d:02d}T13:31:00+05:30"} for i, d, _ in _rows if i not in ("held", "repeat")}, "yt_posted": {}})
_it = load(_y); _now = datetime(2026, 12, 28, 20, 0, tzinfo=TZ)
ok(tidy.removable(_it, _s, _now) == ["media/a.mp4"],
   "tidy takes only old posted videos: not a fresh one, an unposted one, one still scheduled again, one YouTube still lacks or a cover")
_s["yt_posted"]["no_yt"] = {"at": "2026-12-20T13:40:00+05:30"}
ok(tidy.removable(_it, _s, _now) == ["media/a.mp4", "media/e.mp4"], "once YouTube has it too, it can go")
(tidy.ROOT / "media/a.mp4").unlink(); (tidy.ROOT / "media/c.mp4").unlink()
_miss = {i: [e for e in r["errors"] if "missing file" in e] for i, r in _pf.check(_it, posted=set(_s["posted"])).items()}
ok(not _miss.get("old") and _miss["held"], "a tidied video of a posted item is fine, a missing one of an unposted item is an error")

print("\nSample Telegram messages:")
for k, t in tg.sent:
    if k == "text" and ("<b>Caption</b>" in t and "Reel" in t or "Tomorrow" in t):
        print("-----", k); print(t[:900])
        if "Tomorrow" in t: break
print(f"\nALL {checks} CHECKS PASSED · {len(ig_server.published)} publishes · {len(tg.sent)} Telegram messages")

