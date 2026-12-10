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
        self.fail_publish_once = False; self.video_polls = 2; self.reject_share = False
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

print("\nSample Telegram messages:")
for k, t in tg.sent:
    if k == "text" and ("<b>Caption</b>" in t and "Reel" in t or "Tomorrow" in t):
        print("-----", k); print(t[:900])
        if "Tomorrow" in t: break
print(f"\nALL {checks} CHECKS PASSED · {len(ig_server.published)} publishes · {len(tg.sent)} Telegram messages")
