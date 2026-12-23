"""The agent's work on each run: read Telegram, send previews and reminders, post what's due."""
import hashlib
import re
import time as _time
import traceback
from datetime import datetime, time, timedelta

import requests

from . import clock, preflight
from .config import (DIGEST_AT, GRACE_MIN, LOOKAHEAD_MIN, PREVIEW_AHEAD_HOURS, REMIND_BEFORE_MIN, ROOT,
                     TOKEN_REFRESH_DAYS, TZ, media_base_url)
from .comments import ACTIONS as COMMENT_ACTIONS, Desk, card_target
from .instagram import IGError
from .schedule import load
from .state import State
from .talk import Talk
from .telegram import esc, kb
from .youtube import YTError


def buttons_pending(iid):
    return kb([[("✅ Approve", f"ap|{iid}"), ("⏸ Hold", f"ho|{iid}")]])


def buttons_approved(iid):
    return kb([[("✅ Approved · tap to hold", f"ho|{iid}")]])


def buttons_ask_hold(iid):
    return kb([[("⏸ Yes, hold it", f"ho|{iid}"), ("▶️ No, keep it", f"keep|{iid}")]])


def buttons_kept(iid):
    return kb([[("▶️ Kept in its slot · tap to hold", f"ho|{iid}")]])


def buttons_postnow(iid):
    return kb([[("📤 Post now", f"pn|{iid}")]])


POSTNOW_WORDS = re.compile(r"\b(post|daal|dal|daalo|dalo|bhej|bhejo|upload)\b.*\b(now|abhi|kar ?do|do|it)\b|^/postnow\b|^post now\b",
                           re.IGNORECASE)
NOT_AN_ORDER = re.compile(r"\b(nahi|nahin|nai|mat|no|not|don'?t|never|instead|change|remake|badal\w*|naya|new)\b|नहीं|मत", re.IGNORECASE)


def wants_post_now(text):
    """A short, plain order to post. "Don't post it, make a new one" is a message for Claude, not an order."""
    return bool(POSTNOW_WORDS.search(text)) and len(text.split()) <= 7 and not NOT_AN_ORDER.search(text)


REVIVE_HOURS = 24      # a missed item can be posted late, on your word, up to this long after its time
COMMENT_EVERY_S = 300  # while a run listens, new Instagram comments are checked this often


def buttons_held(iid):
    return kb([[("⏸ On hold · tap to approve", f"ap|{iid}")]])


def buttons_replaced(iid):
    return kb([[("🔁 Old version · approve the new preview below", f"old|{iid}")]])


class Agent:
    def __init__(self, tg=None, ig=None, items=None, state=None, base_url=None, yt=None):
        self.tg = tg
        self.ig = ig
        self.yt = yt
        self.items = items if items is not None else load()
        self.by_id = {i.id: i for i in self.items}
        self.state = state if state is not None else State.load()
        self.base_url = base_url if base_url is not None else media_base_url()
        self.talk = Talk(self)      # your plain messages and voice notes go to Claude (see talk.py)

    # ------------------------------------------------------------------ helpers
    def approved(self, it):
        a = self.state["approvals"].get(it.id)
        return bool(a) and a.get("hash") == it.content_hash() and it.id not in self.state["holds"]

    def done(self, it):
        if it.id in self.state["posted"]:
            return True
        return it.id in self.state["missed"] and not self.revived(it) and not self.superseded(it)

    def superseded(self, it):
        """A missed (or held) item that was changed or moved later afterwards is a NEW version, not the missed one
        (12 Dec: Mithu was held at 6 PM, then rescheduled for 8 PM under the same id and silently skipped)."""
        m = self.state["missed"].get(it.id)
        if not m or it.id in self.state["posted"] or it.when < clock.now() - timedelta(minutes=GRACE_MIN):
            return False                                       # still in the past: it stays missed (no repeat alerts)
        if m.get("hash"):
            return m["hash"] != it.content_hash()
        return it.when > datetime.fromisoformat(m["at"])      # older records without a hash: moved past the miss

    def revived(self, it):
        """You said 'post it now' for an item that was missed: it posts on the next run, in the version you saw."""
        r = (self.state.get("revived") or {}).get(it.id)
        return bool(r) and r.get("hash") == it.content_hash() and it.id not in self.state["posted"]

    def url(self, rel):
        return self.base_url + rel

    def header(self, it):
        trial = ("\n🧪 <b>Trial reel</b>: shown to non-followers only"
                 + (", moves to your followers by itself if it does well" if it.trial == "SS_PERFORMANCE" else
                    ", you decide in the app if followers see it")) if it.trial else ""
        ai = "\n🤖 AI label: on" if it.ai_label else ""
        return f"<b>{esc(clock.fmt(it.when))}</b> · {it.label}\n{esc(it.title or it.id)}{trial}{ai}"

    def alert(self, text, buttons=None):
        print("TELEGRAM:", text.replace("\n", " | "))
        if self.tg:
            try:
                return self.tg.send(text, buttons)
            except Exception as e:
                print("telegram send failed:", e)

    # ------------------------------------------------------------------ telegram input
    def read_telegram(self, wait=0):
        """Reads your taps and commands. Asks Telegram for everything it still holds (no offset), skips the
        updates we already handled, then confirms them. Unlike asking from a saved offset, this can never
        silently throw away taps whose numbers are lower than the saved one. wait > 0: keep the line open
        that long, so a tap is read the moment you make it. Returns how many new updates were handled."""
        if not self.tg:
            return 0
        ups = (self.tg.updates(None, wait) if wait else self.tg.updates(None)) or []
        seen = set(self.state.get("seen_updates") or [])
        new = [u for u in ups if u["update_id"] not in seen]
        if ups or not wait:
            print(f"telegram: {len(ups)} waiting, {len(new)} new" + (f" (at {clock.now():%H:%M:%S})" if wait else ""))
        if not ups and not wait and hasattr(self.tg, "webhook_info"):
            info = self.tg.webhook_info() or {}
            print("telegram webhook:", {k: info.get(k) for k in ("url", "pending_update_count", "last_error_message")})
        last = self.state["telegram_offset"]
        first_new = min((u["update_id"] for u in new), default=None)
        if last and first_new and 0 < first_new - last - 1 < 10000:
            # Telegram numbers updates one by one. A gap means another program read (and swallowed) them.
            gap = first_new - last - 1
            print(f"telegram: {gap} updates missing before {first_new}")
            self.alert(f"⚠️ {gap} of your taps or messages never reached me: another program is reading this bot. "
                       f"Please check your latest approvals with /plan.")
        for u in sorted(new, key=lambda u: u["update_id"]):
            seen.add(u["update_id"])
            self.state["telegram_offset"] = max(self.state["telegram_offset"], u["update_id"])
            try:
                self.handle_update(u)
            except Exception as e:
                print("update failed:", e)
        if ups:
            self.tg.updates(max(u["update_id"] for u in ups) + 1)   # confirm: Telegram drops them now
        if new:
            self.state["seen_updates"] = sorted(seen)[-300:]
            self.state.save("telegram")
        return len(new)

    # ------------------------------------------------------------------ live listening (real runs only)
    live = False          # set by `python -m autopost tick` on GitHub; tests keep the old one-look behaviour

    def _listen_once(self, seconds, talk=True):
        try:
            n = self.read_telegram(wait=max(1, int(self.talk.wait_s(seconds))))
            if talk:
                self.talk.step()
            return n
        except Exception as e:
            msg = str(e)
            print("telegram listen:", msg)
            if "Unauthorized" in msg:              # the bot's token was replaced: the next run uses the new one
                self._token_gone = True
                return 0
            if "onflict" in msg and not getattr(self, "_conflict_warned", False):
                self._conflict_warned = True
                self.alert("⚠️ <b>Another program is reading this bot</b>, so some of your taps can get lost.\n"
                           "Fix: @BotFather → /mybots → this bot → API Token → Revoke, then put the new token in "
                           "GitHub (ms-autopost secret TELEGRAM_BOT_TOKEN). Ask Claude for the steps.")
            _time.sleep(3)
            return 0

    def wait_until(self, when):
        """Waits for an item's exact minute while keeping the line to Telegram open, so a tap (or a last-second
        Hold) is handled at once instead of after the wait."""
        if not (self.live and self.tg):
            return clock.sleep_until(when)
        while True:
            left = (when - clock.now()).total_seconds()
            if left <= 0:
                return
            if left < 3 or getattr(self, "_token_gone", False):
                return clock.sleep_until(when)
            self._listen_once(min(50, left - 1), talk=left > 120)     # near the exact minute, posting comes first

    def listen(self, until):
        """After the run's work, keep listening until `until` (time.monotonic()): every tap is answered on your
        phone within a second or two and saved. Something you approve that is already due posts right away.
        The next run starts about a minute after this one ends, so no tap waits longer than that."""
        if not self.tg:
            return
        while True:
            left = until - _time.monotonic()
            if left < 3 or getattr(self, "_token_gone", False):
                self.talk.finish()
                return
            if self._listen_once(min(50, left - 2)):
                self.post_due_now()
            if _time.monotonic() - getattr(self, "_comments_at", 0) > COMMENT_EVERY_S:
                self.check_comments()

    def post_due_now(self):
        """Items whose time has come and that you have approved (or said 'post now' for): post now, not next run."""
        self.state.sync()
        posted = False
        for it in list(self.items):
            if it.when > clock.now() or self.done(it) or not (self.approved(it) or self.revived(it)):
                continue
            try:
                self.post(it)
                posted = posted or it.id in self.state["posted"]
            except Exception as e:
                traceback.print_exc()
                self.fail(it, f"unexpected error: {e}")
        if posted:
            self.post_youtube()

    def handle_update(self, u):
        if "callback_query" in u:
            cq = u["callback_query"]
            if str(cq.get("message", {}).get("chat", {}).get("id")) != self.tg.chat_id:
                return
            action, _, arg = (cq.get("data") or "").partition("|")
            text = self.apply(action, arg, cq.get("message", {}).get("message_id"))
            self.tg.answer(cq["id"], text or "Done")
            return
        msg = u.get("message") or {}
        if str(msg.get("chat", {}).get("id")) != self.tg.chat_id:
            return
        about = card_target(msg.get("reply_to_message"))
        if about and msg.get("text") and not msg["text"].startswith("/"):
            # your own reply to a comment card: post it under that comment
            return Desk(self).custom(msg["text"], about[0], about[1], msg["reply_to_message"].get("message_id"))
        text = (msg.get("text") or "").strip()
        cmd = text.split()[0].lower() if text else ""
        if cmd in ("/plan", "/next"):
            self.send_plan(days=3)
        elif cmd == "/status":
            self.send_status()
        elif cmd == "/pause":
            self.state["paused"] = True
            self.alert("⏸ <b>Paused.</b> Nothing will be posted until you send /resume.")
        elif cmd == "/resume":
            self.state["paused"] = False
            self.alert("▶️ <b>Resumed.</b> Approved posts will go out on time.")
        elif not cmd.startswith("/") and not wants_post_now(text) and self.talk.take(u):
            pass                                     # yours to Claude: talk.py passes it on
        elif cmd == "/postnow" or (text and not cmd.startswith("/")):
            self.handle_text(msg.get("text") or "", (msg.get("reply_to_message") or {}).get("message_id"))
        elif cmd in ("/start", "/help"):
            self.alert("I post to Instagram only what you approve here.\n\n"
                       + ("<b>Talk to Claude:</b> write normally or send a voice note, in any language. To talk about one "
                          "reel, reply to its preview, e.g. \"didn't like the concept, make a better one\".\n\n"
                          if self.talk.on else "") +
                       "/plan – next 3 days\n/status – what's posted and what's next\n"
                       "/pause – stop all posting\n/resume – start again\n\n"
                       "New Instagram comments come here with two ready replies: tap one, or reply to the card "
                       "with your own words.")

    def apply(self, action, arg, message_id=None):
        if action in COMMENT_ACTIONS:
            return Desk(self).apply(action, arg, message_id)
        now = clock.now().isoformat(timespec="seconds")
        if action == "ap" and arg in self.by_id:
            it = self.by_id[arg]
            if self.done(it):
                return "Already posted"
            shown = self.state["previewed"].get(arg)
            if shown and shown.get("hash") != it.content_hash():
                # The content changed after this preview went out: never approve what you haven't seen.
                return "This preview is out of date. A new one is coming in a few minutes: approve that one."
            self.state["approvals"][arg] = {"hash": it.content_hash(), "at": now}
            self.state["holds"].pop(arg, None)
            self._mark(arg, buttons_approved(arg), message_id)
            return f"Approved: {it.label} {clock.fmt(it.when)}"
        if action == "ho" and arg in self.by_id:
            it = self.by_id[arg]
            if self.done(it):
                return "Already posted"
            self.state["holds"][arg] = {"at": now}
            self.state["approvals"].pop(arg, None)
            self._mark(arg, buttons_held(arg), message_id)
            return f"On hold: {it.label} {clock.fmt(it.when)}. It won't be posted."
        if action == "keep" and arg in self.by_id:
            it = self.by_id[arg]
            self.state["asked"].setdefault(arg, {})["kept"] = now
            if self.tg and message_id:
                self.tg.set_buttons(message_id, buttons_kept(arg))
            return (f"Kept: {it.label} {clock.fmt(it.when)}. " +
                    ("It's approved." if self.approved(it) else "Approve its preview when you're happy."))
        if action == "old" and arg in self.by_id:
            return "Old version. Approve the newest preview of this item (further down)."
        if action == "pn" and arg in self.by_id:
            return self.post_now(self.by_id[arg])
        if action in ("apall", "hoall"):
            day = arg
            its = [i for i in self.items if i.when.date().isoformat() == day and not self.done(i)]
            for it in its:
                self.apply("ap" if action == "apall" else "ho", it.id)
            d = self.state["digests"].get(day, {})
            if d.get("message_id") and self.tg:
                self.tg.set_buttons(d["message_id"], kb([[("✅ All approved" if action == "apall" else "⏸ All on hold",
                                                            "hoall|" + day if action == "apall" else "apall|" + day)]]))
            return f"{'Approved' if action == 'apall' else 'Held'} {len(its)} items"
        return "Unknown"

    def post_now(self, it):
        """Your explicit 'post it now' for a missed item: approve the version you saw and post on this run."""
        now = clock.now()
        if it.id in self.state["posted"]:
            return "Already posted"
        if it.id not in self.state["missed"] and it.when > now:
            return f"Not missed: it's due {clock.fmt(it.when)}. Tap Approve on its preview."
        if now > it.when + timedelta(hours=REVIVE_HOURS):
            return f"Too old to post now (was due {clock.fmt(it.when)}). Ask Claude for a new time."
        shown = self.state["previewed"].get(it.id)
        if shown and shown.get("hash") != it.content_hash():
            return "This item changed after you saw it. Ask Claude to reschedule it so you get a fresh preview."
        at = now.isoformat(timespec="seconds")
        self.state.setdefault("revived", {})[it.id] = {"hash": it.content_hash(), "at": at}
        self.state["approvals"][it.id] = {"hash": it.content_hash(), "at": at}
        self.state["holds"].pop(it.id, None)
        self.state["failed"].pop(it.id, None)
        self.alert(f"📤 <b>Posting now</b> (you asked):\n{self.header(it)}")
        return f"Posting now: {it.label}"

    def handle_text(self, text, reply_to=None):
        """Plain messages. 'post now' (in any common Hinglish form) posts the item you missed: the one whose
        alert you replied to, or the only one missed in the last 3 hours; otherwise it asks which."""
        if wants_post_now(text) or text.lower().startswith("/postnow"):
            now = clock.now()
            target = (self.state.get("alert_items") or {}).get(str(reply_to)) if reply_to else None
            if target in self.by_id:
                self.post_now(self.by_id[target]) if not self.revived(self.by_id[target]) else None
                return
            cands = [self.by_id[i] for i, m in self.state["missed"].items()
                     if i in self.by_id and i not in self.state["posted"] and not self.revived(self.by_id[i])
                     and now <= self.by_id[i].when + timedelta(hours=REVIVE_HOURS)]
            recent = [c for c in cands if datetime.fromisoformat(self.state["missed"][c.id]["at"]) >= now - timedelta(hours=3)]
            if len(cands) == 1 or len(recent) == 1:
                self.post_now(cands[0] if len(cands) == 1 else recent[0])
            elif cands:
                for it in sorted(cands, key=lambda i: i.when):
                    self.alert(f"Which one? {self.header(it)}", buttons_postnow(it.id))
            else:
                self.alert("Nothing was missed in the last 24 hours, so there's nothing to post now. /plan shows what's next.")
            return
        self.alert("I understand: <b>post now</b> (for something I skipped), /plan, /status, /pause, /resume.\n"
                   "For anything else, tell Claude in the project.")

    def _mark(self, iid, buttons, message_id=None):
        if not self.tg:
            return
        mid = (self.state["previewed"].get(iid) or {}).get("message_id")
        for m in {mid, message_id} - {None}:
            self.tg.set_buttons(m, buttons)

    # ------------------------------------------------------------------ previews
    def preview(self, it, note=""):
        """Shows exactly what will be posted, with approve/hold buttons on the last message."""
        if it.ask and not it.propose:      # abhay 16 Dec: a remade item asks him before it takes the slot
            note += f"❓ <b>{esc(it.ask)}</b>\nApprove = yes, put it in this slot · Hold = no\n"
        h = note + self.header(it)
        files = [ROOT / f for f in it.media]
        if it.type == "story":
            mid = (self.tg.send_video if it.is_video else self.tg.send_photo)(files[0], h, buttons_pending(it.id))
        else:
            if it.type == "carousel":
                self.tg.send_album(files, h + f"\n{len(files)} slides")
            elif it.type == "short":
                self.tg.send_video(files[0], h + "\nYouTube only (already on Instagram or not for Instagram)")
            elif it.type == "reel":
                self.tg.send_video(files[0], h)
                if it.cover:
                    self.tg.send_photo(ROOT / it.cover, "Cover (what shows on your grid)")
            else:
                self.tg.send_photo(files[0], h)
            extra = ""
            if it.youtube:
                extra += (f"\n\n<b>{'YouTube Short' if it.type == 'short' else 'Also on YouTube (Short)'}</b>\n{esc(it.youtube['title'])}"
                          + ("" if it.youtube["privacy"] == "public" else f" · {it.youtube['privacy']}"))
            if it.first_comment:
                extra += f"\n\n<b>First comment</b> (the page posts it right after)\n{esc(it.first_comment)}"
            if it.collaborators:
                extra += "\nCollab invite: " + ", ".join("@" + esc(c) for c in it.collaborators)
            mid = self.tg.send(f"{h}\n\n<b>Caption</b>\n{esc(it.caption) or '(none)'}{extra}", buttons_pending(it.id))
        self.state["previewed"][it.id] = {"hash": it.content_hash(), "message_id": mid,
                                          "at": clock.now().isoformat(timespec="seconds")}
        self.state["reminded"].pop(it.id, None)
        self.state.save(f"preview {it.id}")

    def needs_preview(self, it):
        p = self.state["previewed"].get(it.id)
        return not self.done(it) and (not p or p.get("hash") != it.content_hash())

    def send_previews(self, force_hours=None):
        now = clock.now()
        digest_time = datetime.combine(now.date(), time(*DIGEST_AT), TZ)
        end_tomorrow = datetime.combine(now.date() + timedelta(days=2), time(0), TZ)
        for it in self.items:
            if not self.needs_preview(it) or it.when < now - timedelta(minutes=GRACE_MIN):
                continue
            soon = it.when <= now + timedelta(hours=force_hours or PREVIEW_AHEAD_HOURS)
            soon = soon or bool(it.ask and not it.propose)    # an agent's question goes out at once, not at 8:30 PM
            tomorrow_after_digest = now >= digest_time and it.when < end_tomorrow
            if soon or tomorrow_after_digest:
                # A new version of something already previewed (abhay 10 Dec: repeated previews looked like the same
                # reel being posted 2-3 times): switch the old preview's buttons off and label the new one clearly.
                old = self.state["previewed"].get(it.id)
                note = ""
                if old:
                    if self.tg and old.get("message_id"):
                        self.tg.set_buttons(old["message_id"], buttons_replaced(it.id))
                    note = "🔁 <b>New version</b> · same post, it goes out only once\n"
                    if self.state["missed"].pop(it.id, None) is not None:
                        note += "The old version was skipped; this one is new.\n"
                    if self.state["holds"].pop(it.id, None) is not None:   # a Hold covers the version you saw
                        note += "⏸ Your Hold was on the old version. Approve or Hold this one.\n"
                stale = it.id in self.state["approvals"] and not self.approved(it)
                if stale:
                    self.alert(f"✏️ <b>Changed after you approved it:</b> {esc(it.title or it.id)}. "
                               "It is the same post (it goes out once): please approve the new version below.")
                self.preview(it, note)

    def send_asks(self):
        """abhay 16 Dec: an agent never holds or drops something on its own. It sets propose: hold + ask: <why> on
        the item, and this sends him one question with buttons; nothing changes until he taps."""
        for it in self.items:
            if it.propose != "hold" or self.done(it) or it.id in self.state["holds"]:
                continue
            key = hashlib.sha256((it.propose + "\0" + it.ask).encode()).hexdigest()[:12]
            if (self.state["asked"].get(it.id) or {}).get("key") == key:
                continue
            mid = self.tg.send(f"🤔 <b>An agent wants to hold this.</b> Nothing changes until you tap.\n{self.header(it)}\n"
                               f"\n<b>Why:</b> {esc(it.ask)}", buttons_ask_hold(it.id))
            self.state["asked"][it.id] = {"key": key, "message_id": mid, "at": clock.now().isoformat(timespec="seconds")}
            self.state.save(f"ask {it.id}")

    def send_digest(self, day=None, force=False):
        now = clock.now()
        if not force and now < datetime.combine(now.date(), time(*DIGEST_AT), TZ):
            return
        day = day or now.date() + timedelta(days=1)
        key = day.isoformat()
        if key in self.state["digests"] and not force:
            return
        its = [i for i in self.items if i.when.date() == day and not self.done(i)]
        word = "Today" if day == now.date() else ("Tomorrow" if day == now.date() + timedelta(days=1) else "")
        if its:
            lines = [f"📅 <b>{word + ', ' if word else ''}{esc(clock.fmt_day(its[0].when))}: {len(its)} item{'s' if len(its) > 1 else ''}</b>\n"]
            for it in its:
                mark = "✅" if self.approved(it) else ("⏸" if it.id in self.state["holds"] else "•")
                lines.append(f"{mark} {clock.fmt_time(it.when)} · {it.label} · {esc(it.title or it.id)}")
            lines.append("\nPreviews are above. Nothing is posted without your approval.")
            mid = self.tg.send("\n".join(lines), kb([[(f"✅ Approve all {len(its)}", f"apall|{key}"),
                                                      ("⏸ Hold all", f"hoall|{key}")]]))
        else:
            if force:
                return
            mid = self.tg.send(f"📅 Tomorrow, {esc(clock.fmt_day(datetime.combine(day, time(12), TZ)))}: nothing scheduled.")
        self.state["digests"][key] = {"message_id": mid, "at": now.isoformat(timespec="seconds")}
        self.state.save(f"digest {key}")

    def send_reminders(self):
        now = clock.now()
        for it in self.items:
            if self.done(it) or self.approved(it) or it.id in self.state["holds"]:
                continue
            if now <= it.when <= now + timedelta(minutes=REMIND_BEFORE_MIN) and self.state["reminded"].get(it.id) != it.content_hash():
                mins = int((it.when - now).total_seconds() // 60)
                self.alert(f"⚠️ <b>Not approved yet</b>, due in {mins} min:\n{self.header(it)}\n"
                           f"If you don't approve it, it won't be posted.", buttons_pending(it.id))
                self.state["reminded"][it.id] = it.content_hash()
                self.state.save(f"remind {it.id}")

    # ------------------------------------------------------------------ posting
    def repeats(self):
        """Items that would put the same thing on Instagram twice: the same files, or the same feed caption,
        as another item in the schedule (posted or not). Those are never previewed or posted."""
        out = {}
        for it in self.items:
            if self.done(it):
                continue
            for o in self.items:
                if o.id == it.id:
                    continue
                if (it.type == "short") != (o.type == "short"):
                    pass                             # a Short is the YouTube copy of a reel: same file on purpose
                elif list(o.media) == list(it.media):
                    out[it.id] = f"same files as '{o.title or o.id}' ({clock.fmt(o.when)}), so it would post the same thing twice"
                elif it.feed and o.feed and (it.caption or "").strip() and (it.caption or "").strip() == (o.caption or "").strip():
                    out[it.id] = f"same caption as '{o.title or o.id}' ({clock.fmt(o.when)}), so it would look like a repeat"
        return out

    def due_items(self):
        hi = clock.now() + timedelta(minutes=LOOKAHEAD_MIN)
        return [i for i in self.items if not self.done(i) and i.when <= hi]

    def prepare(self, it):
        """Creates the container(s) and waits until Instagram has processed the media."""
        ig, cap = self.ig, it.caption or None
        if it.type == "story":
            u = self.url(it.media[0])
            cid = ig.create_video(u, "STORIES") if it.is_video else ig.create_image(u, story=True)
        elif it.type == "image":
            cid = ig.create_image(self.url(it.media[0]), caption=cap, ai_label=it.ai_label)
        elif it.type == "reel":
            cid = ig.create_video(self.url(it.media[0]), "REELS", caption=cap,
                                  cover_url=self.url(it.cover) if it.cover else None,
                                  share_to_feed=it.share_to_feed, collaborators=it.collaborators, trial=it.trial,
                                  ai_label=it.ai_label)
        else:
            children = []
            for m in it.media:
                if m.lower().endswith((".mp4", ".mov")):
                    c = ig.create_video(self.url(m), "VIDEO", carousel_item=True); ig.wait_ready(c, 600)
                else:
                    c = ig.create_image(self.url(m), carousel_item=True); ig.wait_ready(c, 180)
                children.append(c)
            cid = ig.create_carousel(children, caption=cap, collaborators=it.collaborators, ai_label=it.ai_label)
        ig.wait_ready(cid, 900 if it.is_video else 180)
        return cid

    def check_urls(self, it):
        bad = []
        for f in it.files():
            try:
                r = requests.head(self.url(f), timeout=20, allow_redirects=True)
                if r.status_code != 200:
                    bad.append(f"{f} → HTTP {r.status_code}")
            except requests.RequestException as e:
                bad.append(f"{f} → {e.__class__.__name__}")
        return bad

    def already_live(self, it, since):
        """After an uncertain publish, looks for the post on the account so it is never posted twice."""
        try:
            pool = self.ig.recent_stories() if it.type == "story" else self.ig.recent_media(5)
        except IGError:
            return None
        known = {p.get("media_id") for p in self.state["posted"].values()}
        for m in pool:
            if m.get("id") in known:
                continue
            ts = m.get("timestamp", "")
            try:
                t = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S%z")
            except ValueError:
                continue
            if t >= since - timedelta(seconds=90):
                if it.type == "story" or (m.get("caption") or "").strip()[:60] == (it.caption or "").strip()[:60]:
                    return m
        return None

    def live_copy(self, it):
        """Second guard against double posting: if a feed post with this caption already went out around
        its time, records that post instead of publishing again. (Stories have no caption to match, so for
        them the state sync is the guard.)"""
        if it.type == "story" or not (it.caption or "").strip():
            return False
        found = self.already_live(it, it.when - timedelta(hours=3))
        if not found:
            return False
        try:
            info = self.ig.media_info(found["id"])
        except IGError:
            info = {"id": found["id"]}
        self.state["posted"][it.id] = {"media_id": found["id"], "permalink": info.get("permalink"),
                                       "at": found.get("timestamp"), "late_min": 0, "found_live": True}
        self.state.save(f"already live {it.id}")
        print(f"{it.id}: already on Instagram ({info.get('permalink')}), not posting again")
        return True

    def resolve_pending(self, it):
        """A run wrote 'publishing' for this item but never recorded the result (crash, lost reply, failed save).
        Asks Instagram whether that container went live. Returns True if the item must not be published now."""
        pend = self.state["publishing"].get(it.id)
        if not pend:
            return False
        try:
            status = self.ig.container_status(pend["container"])
        except IGError as e:
            print(f"{it.id}: can't check the earlier publish ({e}); not posting this run")
            return True                              # unknown: never risk a second post
        if status == "PUBLISHED":
            try:
                since = datetime.fromisoformat(pend["at"])
            except (KeyError, ValueError):
                since = it.when
            found = self.already_live(it, since)
            info = {}
            if found:
                try:
                    info = self.ig.media_info(found["id"])
                except IGError:
                    info = {"id": found["id"]}
            self.state["posted"][it.id] = {"media_id": found["id"] if found else None, "permalink": info.get("permalink"),
                                           "at": pend.get("at"), "late_min": 0, "recovered": True}
            self.state["publishing"].pop(it.id, None)
            self.state.save(f"posted {it.id} (confirmed)")
            link = f"\n{info['permalink']}" if info.get("permalink") else ""
            self.alert(f"✅ <b>Live</b> (confirmed after a lost reply, not posted again)\n{self.header(it)}{link}")
            return True
        self.state["publishing"].pop(it.id, None)    # FINISHED / IN_PROGRESS / EXPIRED / ERROR: never went live
        self.state.save(f"cleared unfinished publish {it.id}")
        return False

    def post(self, it):
        self.state.sync()
        if self.done(it) or self.resolve_pending(it):
            return
        now = clock.now()
        if now > it.when + timedelta(minutes=GRACE_MIN) and not self.revived(it):
            held = it.id in self.state["holds"]
            reason = "held" if held else ("late" if self.approved(it) else "not approved")
            self.state["missed"][it.id] = {"at": now.isoformat(timespec="seconds"), "reason": reason, "hash": it.content_hash()}
            self.state.save(f"missed {it.id}")
            if held:
                self.alert(f"⏸ Skipped (you put it on hold): {esc(it.title or it.id)}")
                return
            if reason == "not approved":
                text = (f"⏸ <b>Not posted, because you didn't approve it:</b>\n{self.header(it)}\n"
                        "Still want it? Tap 📤 Post now (or reply \"post now\" to this message).")
            else:
                text = (f"❌ <b>Missed and not posted</b> (more than {GRACE_MIN} min late):\n{self.header(it)}\n"
                        "Still want it? Tap 📤 Post now (or reply \"post now\" to this message).")
            mid = self.alert(text, buttons_postnow(it.id))
            if mid:
                book = self.state.setdefault("alert_items", {})
                book[str(mid)] = it.id
                for old in sorted(book, key=int)[:-50]:
                    book.pop(old)
                self.state.save(f"missed alert {it.id}")
            return
        if not self.approved(it):
            return                                   # waits; reminders handle it
        if self.state["paused"]:
            return
        if it.type == "short":
            self.post_short(it)
            return
        if self.base_url is None:
            self.alert("❌ Media URL unknown (MEDIA_BASE_URL / GitHub Pages). Nothing posted.")
            return
        if self.live_copy(it):
            return
        bad = self.check_urls(it)
        if bad:
            self.fail(it, "files not reachable on GitHub Pages: " + "; ".join(bad))
            return
        started = clock.now()
        try:
            cid = self.prepare(it)
        except IGError as e:
            self.fail(it, f"Instagram rejected the media: {e}")
            return
        self.wait_until(it.when)
        self.read_telegram()                         # a last-second Hold still wins
        self.state.sync()
        if self.done(it) or self.live_copy(it):
            return
        if not self.approved(it) or self.state["paused"]:
            self.alert(f"⏸ Not posted (held or paused at the last moment): {esc(it.title or it.id)}")
            return
        self.state["publishing"][it.id] = {"container": cid, "at": clock.now().isoformat(timespec="seconds")}
        if not self.state.save(f"publishing {it.id}"):
            self.state["publishing"].pop(it.id, None)
            self.alert(f"⚠️ <b>Not posted yet:</b> I couldn't save my records, so I won't risk a double post. "
                       f"Trying again on the next run.\n{self.header(it)}")
            return
        try:
            media_id = self.ig.publish(cid)
        except IGError as e:
            found = self.already_live(it, started) if e.transient else None
            if not found:
                self.fail(it, f"publish failed: {e}")
                return
            media_id = found["id"]
        try:
            info = self.ig.media_info(media_id)
        except IGError:
            info = {"id": media_id}
        late = max(0, int((clock.now() - it.when).total_seconds() // 60))
        self.state["posted"][it.id] = {"media_id": media_id, "permalink": info.get("permalink"),
                                       "at": clock.now().isoformat(timespec="seconds"), "late_min": late}
        if it.ai_label:                      # for the 7-day reach check: was the label really on this post?
            self.state["posted"][it.id]["ai_label"] = "is_ai_generated" not in self.ig.dropped
        self.state["failed"].pop(it.id, None)
        self.state["publishing"].pop(it.id, None)
        self.state.save(f"posted {it.id}")
        link = f"\n{info['permalink']}" if info.get("permalink") else ""
        if self.ig.dropped:
            link += "\nNote: Instagram didn't accept " + ", ".join(sorted(set(self.ig.dropped))) + ", so it went out without it."
            self.ig.dropped.clear()
        link += self.post_first_comment(it, media_id)
        lateness = f" ({late} min late)" if late >= 2 else ""
        self.alert(f"✅ <b>Live</b> at {clock.fmt_time(clock.now())}{lateness}\n{self.header(it)}{link}")

    def post_first_comment(self, it, media_id):
        """The page's own first comment (the owner question that starts the conversation). Tried once, right after
        the post is live and recorded; a failure never touches the post itself."""
        if not it.first_comment or not media_id:
            return ""
        rec = self.state["posted"].get(it.id) or {}
        if rec.get("first_comment"):
            return ""
        try:
            self.ig.comment(media_id, it.first_comment)
        except IGError as e:
            print(f"{it.id}: first comment failed: {e}")
            return "\nFirst comment didn't post (Instagram said no). Add it by hand if you like."
        rec["first_comment"] = True
        self.state.save(f"first comment {it.id}")
        return "\nFirst comment posted."

    def post_short(self, it):
        """A YouTube-only item: uploaded at its time once approved, exactly like the YouTube copy of a reel."""
        if (self.state["yt_failed"].get(it.id) or {}).get("attempts", 0) >= 3:
            return
        if not self.yt:
            self.fail(it, "the YouTube keys aren't in GitHub Secrets")
            return
        self.wait_until(it.when)
        self.read_telegram()                         # a last-second Hold still wins
        self.state.sync()
        if self.done(it):
            return
        if not self.approved(it) or self.state["paused"]:
            self.alert(f"⏸ Not posted (held or paused at the last moment): {esc(it.title or it.id)}")
            return
        try:
            self.upload_youtube(it)
        except Exception as e:
            traceback.print_exc()
            self.yt_fail(it, f"unexpected error: {e}")
        done = self.state["yt_posted"].get(it.id)
        if done:
            late = max(0, int((clock.now() - it.when).total_seconds() // 60))
            self.state["posted"][it.id] = {"youtube": done["url"], "video_id": done["video_id"],
                                           "at": clock.now().isoformat(timespec="seconds"), "late_min": late}
            self.state["failed"].pop(it.id, None)
            self.state.save(f"posted short {it.id}")

    def fail(self, it, why):
        f = self.state["failed"].setdefault(it.id, {"attempts": 0})
        f["attempts"] += 1; f["error"] = why; f["at"] = clock.now().isoformat(timespec="seconds")
        self.state.save(f"failed {it.id}")
        if f["attempts"] in (1, 3):
            more = "I'll try again on the next run." if f["attempts"] < 3 else "Still failing. Send this to Claude."
            self.alert(f"❌ <b>Couldn't post</b>\n{self.header(it)}\n{esc(why)}\n{more}")

    # ------------------------------------------------------------------ token
    def refresh_token(self):
        if getattr(self.ig, "mode", "instagram") != "instagram":
            return
        t = self.state["token"]
        last = t.get("refreshed_at")
        if last and clock.now() - datetime.fromisoformat(last) < timedelta(days=TOKEN_REFRESH_DAYS):
            return
        tried = t.get("last_try")
        if tried and clock.now() - datetime.fromisoformat(tried) < timedelta(hours=12):
            return
        t["last_try"] = clock.now().isoformat(timespec="seconds")
        try:
            res = self.ig.refresh_token()
        except IGError as e:
            print("token refresh failed (a new key must be 24 h old first):", e)
            self.state.save("token refresh attempt")
            return
        t["refreshed_at"] = clock.now().isoformat(timespec="seconds")
        t["expires_at"] = (clock.now() + timedelta(seconds=int(res.get("expires_in", 0)))).isoformat(timespec="seconds")
        new = res.get("access_token")
        if new and new != self.ig.token:
            from .secrets import update_secret
            ok = update_secret("IG_ACCESS_TOKEN", new)
            self.ig.token = new
            if not ok:
                self.alert("🔑 Instagram gave a new access key, but I can't save it (GH_PAT missing). "
                           "Ask Claude to walk you through updating IG_ACCESS_TOKEN.")
        self.state.save("token refreshed")

    # ------------------------------------------------------------------ reports
    def send_plan(self, days=3):
        now = clock.now()
        its = [i for i in self.items if not self.done(i) and i.when < now + timedelta(days=days)]
        if not its:
            self.alert("Nothing scheduled in the next %d days." % days); return
        lines, day = [f"🗓 <b>Next {days} days</b>"], None
        for it in its:
            if it.when.date() != day:
                day = it.when.date(); lines.append(f"\n<b>{esc(clock.fmt_day(it.when))}</b>")
            mark = "✅" if self.approved(it) else ("⏸" if it.id in self.state["holds"] else "•")
            lines.append(f"{mark} {clock.fmt_time(it.when)} · {it.label} · {esc(it.title or it.id)}")
        lines.append("\n✅ approved · • waiting for you · ⏸ on hold")
        self.alert("\n".join(lines))

    def send_status(self):
        posted = sorted(self.state["posted"].items(), key=lambda kv: kv[1]["at"])[-5:]
        lines = ["📊 <b>Status</b>" + (" · ⏸ PAUSED" if self.state["paused"] else "")]
        for iid, p in posted:
            it = self.by_id.get(iid)
            lines.append(f"✅ {esc(it.title if it else iid)} · {p['at'][5:16].replace('T', ' ')}")
        nxt = next((i for i in self.items if not self.done(i) and i.when >= clock.now()), None)
        if nxt:
            lines.append(f"\nNext: {clock.fmt(nxt.when)} · {nxt.label} · {esc(nxt.title or nxt.id)} · "
                         + ("approved" if self.approved(nxt) else "NOT approved"))
        exp = self.state["token"].get("expires_at")
        if exp:
            lines.append(f"Instagram key valid until {exp[:10]}")
        self.alert("\n".join(lines))

    # ------------------------------------------------------------------ youtube
    def post_youtube(self):
        """Reels with a youtube block go to YouTube as a Short once they are live on Instagram (same approval).
        Retried on later runs for 24 h; never uploaded twice."""
        for it in self.items:
            if not it.youtube or it.id not in self.state["posted"] or it.id in self.state["yt_posted"]:
                continue
            ig_at = datetime.fromisoformat(self.state["posted"][it.id]["at"])
            if clock.now() - ig_at > timedelta(hours=24):
                continue
            f = self.state["yt_failed"].get(it.id) or {}
            if f.get("attempts", 0) >= 3:
                continue
            if not self.yt:
                if not f.get("nokeys"):
                    self.state["yt_failed"][it.id] = {"attempts": 0, "nokeys": True, "error": "YouTube keys missing",
                                                      "at": clock.now().isoformat(timespec="seconds")}
                    self.state.save(f"youtube keys missing {it.id}")
                    self.alert(f"ℹ️ Not on YouTube yet: the YouTube keys aren't in GitHub Secrets.\n{self.header(it)}\n"
                               "It goes up automatically if they're added within 24 hours.")
                continue
            try:
                self.upload_youtube(it)
            except Exception as e:
                traceback.print_exc()
                self.yt_fail(it, f"unexpected error: {e}")

    def upload_youtube(self, it):
        self.state.sync()
        if it.id in self.state["yt_posted"]:
            return
        y = it.youtube
        if it.id in self.state["yt_uploading"]:      # an earlier run started this upload: look before retrying
            try:
                same = next((v for v in self.yt.recent_uploads() if v["title"] == y["title"]), None)
            except (YTError, requests.RequestException) as e:
                self.yt_fail(it, f"couldn't check YouTube for an earlier upload: {e}")
                return
            if same:
                self.yt_done(it, same["id"])
                return
        self.state["yt_uploading"][it.id] = {"at": clock.now().isoformat(timespec="seconds")}
        if not self.state.save(f"youtube uploading {it.id}"):
            self.state["yt_uploading"].pop(it.id, None)
            return
        try:
            vid = self.yt.upload(ROOT / it.media[0], y["title"], y["description"], y["tags"], y["privacy"])
        except YTError as e:
            if not e.transient:
                self.state["yt_uploading"].pop(it.id, None)   # refused outright: nothing reached YouTube
            hint = ("\nThe YouTube sign-in expired. On your Mac run: python3 ~/ms-voicelab/youtube/get_youtube_token.py"
                    if e.signin else "")
            self.yt_fail(it, str(e), hint)
            return
        except requests.RequestException as e:
            self.yt_fail(it, f"network error during upload: {e}")   # yt_uploading stays: next run checks first
            return
        self.yt_done(it, vid)

    def yt_done(self, it, vid):
        url = f"https://youtube.com/shorts/{vid}"
        self.state["yt_posted"][it.id] = {"video_id": vid, "url": url, "at": clock.now().isoformat(timespec="seconds")}
        self.state["yt_uploading"].pop(it.id, None)
        self.state["yt_failed"].pop(it.id, None)
        self.state.save(f"youtube {it.id}")
        self.alert(f"▶️ <b>Also live on YouTube</b>\n{self.header(it)}\n{url}")

    def yt_fail(self, it, why, hint=""):
        f = self.state["yt_failed"].get(it.id) or {}
        f = {"attempts": f.get("attempts", 0) + 1, "error": why, "at": clock.now().isoformat(timespec="seconds")}
        self.state["yt_failed"][it.id] = f
        self.state.save(f"youtube failed {it.id}")
        if f["attempts"] in (1, 3):
            more = "I'll try again on the next run." if f["attempts"] < 3 else "Still failing. Send this to Claude."
            ig = "" if it.type == "short" else " (Instagram is fine)"
            self.alert(f"❌ <b>Couldn't put it on YouTube</b>{ig}\n{self.header(it)}\n{esc(why)}{hint}\n{more}")

    # ------------------------------------------------------------------ comments
    def check_comments(self):
        """New comments come to Telegram with ready replies (see comments.py). Never breaks a run, and never
        prints a comment: the logs are public."""
        self._comments_at = _time.monotonic()
        if not self.ig:
            return
        try:
            Desk(self).check()
        except Exception as e:
            where = traceback.extract_tb(e.__traceback__)[-1]
            print(f"comments: unexpected {type(e).__name__} at {where.filename.split('/')[-1]}:{where.lineno}")

    # ------------------------------------------------------------------ the run
    def tick(self):
        try:
            self.read_telegram()
        except Exception as e:      # Telegram down for a moment must never stop the posting (10 Dec 21:10 IST)
            print("telegram read failed, carrying on:", e)
        if self.ig:
            self.refresh_token()
        for iid in [k for k in self.state["publishing"] if k in self.state["posted"]]:
            self.state["publishing"].pop(iid, None)
        report = dict(preflight.check([i for i in self.items if not self.done(i)]))
        for iid, why in self.repeats().items():
            report.setdefault(iid, {"errors": [], "warnings": []})["errors"].append(why)
        blocked = {iid for iid, r in report.items() if r["errors"]}
        for iid in blocked:
            it = self.by_id[iid]
            if it.when <= clock.now() + timedelta(hours=PREVIEW_AHEAD_HOURS) and \
                    self.state["failed"].get(iid, {}).get("error") != "preflight":
                self.alert(f"❌ <b>Problem with</b> {esc(it.title or iid)}:\n" + esc("\n".join(report[iid]["errors"])))
                self.state["failed"][iid] = {"error": "preflight", "attempts": 0, "at": clock.now().isoformat()}
                self.state.save(f"preflight {iid}")
        self.items = [i for i in self.items if i.id not in blocked]
        self.send_previews()
        self.send_asks()
        self.send_digest()
        self.send_reminders()
        for it in self.due_items():
            try:
                self.post(it)
            except Exception as e:
                traceback.print_exc()
                self.fail(it, f"unexpected error: {e}")
        for iid in [k for k in self.state["yt_uploading"] if k in self.state["yt_posted"]]:
            self.state["yt_uploading"].pop(iid, None)
        self.post_youtube()
        self.check_comments()
