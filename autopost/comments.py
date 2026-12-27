"""Comment replier: every new comment on our posts comes to you on Telegram with two ready replies.
One tap posts a reply under the comment; or reply to the card with your own words and they are posted.
Nothing is ever replied without your tap or your words.

This repo and its Actions logs are public, so a comment's text, the person's name and the comment's id are
never printed or saved here. The saved records only hold a one-way fingerprint of each comment id and what
you did with it. The real ids travel only inside the buttons of your own Telegram chat."""
import hashlib
import re
from datetime import datetime, timedelta

from . import clock
from .instagram import IGError
from .telegram import esc, kb

RECENT_DAYS = 14          # comments are checked on posts from the last 14 days
FIRST_RUN_HOURS = 72      # the very first check only brings comments from the last 3 days
MAX_CARDS = 8             # at most this many new cards per check; the rest come on the next check
KEEP_DAYS = 60
ACTIONS = ("cr", "cs", "ch", "cu", "cd", "cx")

# Two replies for each kind of comment. Hinglish, no prices, no promises we can't keep.
REPLIES = {
    # "connect": they did what the reel asked and wrote MS (27 Dec). We ask what they run and what system they want.
    "connect": ["Shukriya! 🙏 Aap kaunsa business chalate hain, aur usme kaunsa kaam sabse pehle aasaan karna hai? "
                "Yahin likh dijiye ya DM kar dijiye.",
                "Zaroor baat karte hain! 🙌 Aapko kaisa system chahiye: order, dispatch, payment, staff, ya kuch aur? "
                "Apna business bhi bata dijiye."],
    "lead": ["Shukriya! 🙏 Aap kaunsa business chalate hain, aur kaisa system chahiye? DM kar dijiye, aapke kaam ke "
             "hisaab se samjha denge.",
             "Zaroor! DM mein bas itna likh dijiye: kaunsa business hai aur roz kitne orders ya customers aate hain. "
             "Hum bata denge kahan se shuru karein."],
    "question": ["Bahut accha sawaal! 🙏 Har business mein jawab thoda alag hota hai. Apna business DM mein bata dijiye, "
                 "aapke case ka seedha jawab denge.",
                 "Accha sawaal! Aap kaunsa business chalate hain? Uske hisaab se short mein yahin bata dete hain 🙏"],
    "answer": ["Itna! 😮 Yahi number asli kahani batata hai. Isko kam kaise karein, aane wale episodes mein "
               "dikhayenge. Follow kar lijiye 🙏",
               "Shukriya batane ke liye! 🙏 Agar yeh roz ki dikkat hai to DM kar dijiye, hum bata denge "
               "kahan se shuru karein."],
    "praise": ["Dil se shukriya! 🙏 Aapke business mein sabse zyada time kis kaam mein jaata hai?",
               "Shukriya! 🙌 Roz ek naya business, ek nayi problem. Follow karte rahiye."],
    "other": ["Shukriya 🙏",
              "Shukriya! Aap kaunsa business chalate hain? 🙏"],
}
# Third option on every card (16 Dec, comment engine "aapki problem, hamara agla episode"): the owner's problem
# goes on the list for an episode. The brain counts problems across comments; the most-asked ones get made.
EPISODE = "Bahut zaroori baat 🙏 Is problem pe hum ek episode bana rahe hain. Follow kar lijiye, aate hi dikh jaayega."

# Someone who wrote MS told us no problem yet, so their third option says you are messaging them.
CONNECT_DM = "Shukriya! 🙏 Aapko message kar rahe hain. Inbox mein na dikhe to Message Requests dekh lijiye."


def replies(kind):
    return REPLIES.get(kind, REPLIES["other"]) + [CONNECT_DM if kind == "connect" else EPISODE]


LABELS = {"connect": "wants to connect", "lead": "wants details", "question": "a question", "answer": "answered our question",
          "praise": "praise", "other": "comment"}

_LEAD = {"automate", "automation", "interested", "intrested", "interest", "price", "pricing", "cost", "kitna", "kitne",
         "charge", "charges", "fees", "fee", "details", "detail", "contact", "demo", "chahiye", "chaiye", "chahie",
         "need", "want", "dm", "call", "whatsapp", "setup", "banwana", "banwani", "lagwana", "budget", "quote"}
_QUESTION = {"kya", "kaise", "kaisa", "kaun", "kaunsa", "kab", "kyun", "kyu", "kahan", "how", "what", "which", "why",
             "possible", "hoga", "milega"}
_HINDI_LEAD = ("कितना", "कितने", "कीमत", "प्राइस", "चाहिए", "डिटेल", "संपर्क", "ऑटोमेट", "नंबर दो", "नंबर दीजिए")
_HINDI_QUESTION = ("क्या", "कैसे", "कौन", "कब", "क्यों", "कहाँ", "कहां")
_PRAISE = {"nice", "good", "great", "superb", "awesome", "amazing", "wow", "badhiya", "badiya", "mast", "kamaal", "kamal",
           "zabardast", "sahi", "best", "love", "helpful", "useful", "op", "osm", "bdiya", "shandaar", "accha", "acha"}
_PRAISE_EMOJI = "🔥👍👏❤😍🙌💯⭐✨💪😂🤣😄"

# The reels ask owners to comment "MS" or "Modern Solution". In our audience MS is also mild steel (MS pipe, MS sheet),
# and M/s stands before a firm's name, so those don't count.
_NOT_US = ("pipe|pipes|sheet|sheets|rod|rods|angle|angles|plate|plates|steel|channel|bar|bars|flat|beam|tube|tubes|coil|"
           "wire|scrap|patti|sariya|excel|office|word|dhoni")
_INVITE = re.compile(r"(?<![\w@/.])(?:m[.\s]?s(?![\w/])(?!\.\w)(?!\W+(?:" + _NOT_US + r")\b)"
                     r"|(?:modern|modren|mordern|morden)\s*solutions?(?!\w))"
                     r"|एम\.?\s?एस(?![\u0900-\u097F])|म[ॉाो]डर्न\s*स[ॉो]ल्यू?शन")


def _wants_to_connect(t):
    """They wrote the word the reel asked for. A real question about us ("Modern Solution kya karta hai?") stays a
    question, so it gets an answer."""
    if not _INVITE.search(t):
        return False
    rest = _INVITE.sub(" ", t)
    if not re.search(r"[^\W\d_]", rest):
        return True                 # only MS, with or without emojis and punctuation
    return not ("?" in rest or set(re.findall(r"[a-z]+", rest)) & _QUESTION or any(w in rest for w in _HINDI_QUESTION))


def intent(text):
    t = (text or "").lower()
    if _wants_to_connect(t):
        return "connect"
    words = set(re.findall(r"[a-z]+", t))
    if words & _LEAD or any(w in t for w in _HINDI_LEAD):
        return "lead"
    if "?" in t or words & _QUESTION or any(w in t for w in _HINDI_QUESTION):
        return "question"
    if re.search(r"\d|[०-९]", t):
        return "answer"
    if words & _PRAISE or any(e in t for e in _PRAISE_EMOJI):
        return "praise"
    if not words and not re.search(r"[\u0900-\u097F]", t):
        return "praise"          # only emojis
    return "other"


def fp(comment_id):
    """One-way fingerprint of a comment id: enough to remember it, useless to anyone reading the public repo."""
    return hashlib.sha256(str(comment_id).encode()).hexdigest()[:16]


def _ts(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S%z") if s else None


def buttons(target, own, done=None, reply_id=None):
    """The card's buttons. Every button carries the comment (target = where replies go, own = the comment itself),
    so a reply to the card can always find it."""
    t, o = target, ("" if own == target else own)
    if len(f"cd|{reply_id or 'x' * 19}|{t}|{o}") > 64:   # Telegram keeps at most 64 bytes per button
        o = ""
    tail = f"{t}|{o}"
    send = [("1️⃣ Send reply 1", f"cr|1|{tail}"), ("2️⃣ Send reply 2", f"cr|2|{tail}"), ("3️⃣ Send reply 3", f"cr|3|{tail}")]
    if done == "replied":
        return kb([[("✅ Replied · tap to undo", f"cd|{reply_id}|{tail}")]])
    if done == "hidden":
        return kb([[("🚫 Hidden · tap to unhide", f"cu|{tail}")]])
    if done == "skipped":
        return kb([send, [("🙈 Skipped", f"cx|{tail}")]])
    return kb([send, [("🙈 Skip", f"cs|{tail}"), ("🚫 Hide comment", f"ch|{tail}")]])


def card_target(message):
    """The comment a card is about, from the buttons of the card you replied to (or None)."""
    rows = ((message or {}).get("reply_markup") or {}).get("inline_keyboard") or []
    for row in rows:
        for b in row:
            parts = (b.get("callback_data") or "").split("|")
            if parts[0] in ACTIONS and len(parts) >= 3 and parts[-2]:
                return parts[-2], (parts[-1] or parts[-2])
    return None


class Desk:
    def __init__(self, agent):
        self.a = agent
        self.book = agent.state.setdefault("comments", {})        # fingerprint -> {"at", "s", "i"}
        self.counts = agent.state.setdefault("comment_counts", {})  # media fingerprint -> comments_count seen

    # ------------------------------------------------------------------ checking for new comments
    def check(self):
        a = self.a
        if not (a.ig and a.tg):
            return 0
        now = clock.now()
        first = not a.state.get("comments_ready")
        try:
            me = a.ig.username()
            media = a.ig.media_with_comments(12)
        except IGError as e:
            return self._trouble(e)
        titles = {p.get("media_id"): a.by_id[i].title for i, p in a.state["posted"].items()
                  if i in a.by_id and a.by_id[i].title}
        sent, changed = 0, False
        for m in media:
            n, when = m.get("comments_count") or 0, _ts(m.get("timestamp"))
            mk = fp(m["id"])
            if not n or (when and now - when > timedelta(days=RECENT_DAYS)) or self.counts.get(mk) == n:
                continue
            try:
                comments = a.ig.comments(m["id"])
            except IGError as e:
                print("comments: couldn't read one post:", e)
                continue
            complete = True
            for c, parent in self._flatten(comments):
                k = fp(c["id"])
                if k in self.book:
                    continue
                at = _ts(c.get("timestamp")) or now
                status = self._quiet_status(c, parent, me, first, now, at)
                if status:
                    self.book[k] = {"at": now.isoformat(timespec="seconds"), "s": status}
                    changed = True
                    continue
                if sent >= MAX_CARDS:
                    complete = False
                    continue
                kind = intent(c.get("text"))
                if self._send_card(m, c, parent, kind, titles):
                    self.book[k] = {"at": now.isoformat(timespec="seconds"), "s": "new", "i": kind}
                    sent += 1; changed = True
                else:
                    complete = False
            if complete:
                self.counts[mk] = n; changed = True
        if first:
            a.state["comments_ready"] = True; changed = True
        self._prune(now)
        print(f"comments: checked {len(media)} posts, {sent} new for you")
        if changed:
            a.state.save("comments")
        return sent

    @staticmethod
    def _flatten(comments):
        for c in comments:
            yield c, None
            for r in (c.get("replies") or {}).get("data") or []:
                yield r, c

    def _quiet_status(self, c, parent, me, first, now, at):
        """Comments that need no card: our own, hidden ones, ones we already answered, and (on the very first
        check) old ones."""
        if (c.get("username") or "").lower() == me:
            return "own"
        if c.get("hidden"):
            return "hidden"
        thread = (parent or c).get("replies") or {}
        ours = [_ts(r.get("timestamp")) for r in thread.get("data") or [] if (r.get("username") or "").lower() == me]
        if any(t and t >= at for t in ours):
            return "answered"
        if first and now - at > timedelta(hours=FIRST_RUN_HOURS):
            return "old"
        return None

    def _send_card(self, m, c, parent, kind, titles):
        target = (parent or c)["id"]
        title = titles.get(m["id"]) or (m.get("caption") or "your post").strip().split("\n")[0][:60]
        link = f'<a href="{esc(m.get("permalink") or "")}">{esc(title)}</a>' if m.get("permalink") else esc(title)
        what = "New reply in a comment thread" if parent else "New comment"
        r1, r2, r3 = replies(kind)
        text = (f"💬 <b>{what}</b> ({LABELS[kind]}) on {link}\n"
                f"<b>@{esc(c.get('username') or '?')}</b>: {esc((c.get('text') or '')[:600])}\n\n"
                f"1️⃣ {esc(r1)}\n2️⃣ {esc(r2)}\n3️⃣ {esc(r3)}\n\n"
                "Tap a reply to post it, or <b>reply to this message</b> with your own words and I'll post them.")
        try:
            self.a.tg.send(text, buttons(target, c["id"]))      # never printed: comments stay out of public logs
            return True
        except Exception as e:
            print("comments: Telegram card failed:", type(e).__name__)
            return False

    def _trouble(self, e):
        print("comments: can't check:", e)
        today = clock.now().date().isoformat()
        if self.a.state.get("comments_alerted") != today and getattr(e, "code", None) in (10, 190, 200):
            self.a.state["comments_alerted"] = today
            self.a.alert("⚠️ <b>I can't read Instagram comments.</b> The Instagram key needs the "
                         "instagram_manage_comments permission. Ask Claude to check it.\n" + esc(str(e))[:300])
            self.a.state.save("comments")
        return 0

    def _prune(self, now):
        old = (now - timedelta(days=KEEP_DAYS)).isoformat()
        for k in [k for k, v in self.book.items() if (v.get("at") or "") < old]:
            self.book.pop(k, None)

    # ------------------------------------------------------------------ your taps
    def apply(self, action, arg, message_id):
        parts = arg.split("|")
        if action == "cx":
            return "Done"
        if action == "cd":
            reply_id, target, own = parts[0], parts[1], parts[2] or parts[1]
            return self._undo(reply_id, target, own, message_id)
        if action == "cr":
            n, target, own = int(parts[0]), parts[1], parts[2] or parts[1]
            rec = self.book.setdefault(fp(own), {"at": clock.now().isoformat(timespec="seconds"), "s": "new"})
            if rec.get("s") == "replied":
                return "Already replied. To add more, reply to the card with your words."
            options = replies(rec.get("i") or "other")
            if not 1 <= n <= len(options):
                return "That reply doesn't exist any more."
            text = options[n - 1]
            return self._post(target, own, text, message_id, rec)
        target, own = parts[0], parts[1] or parts[0]
        rec = self.book.setdefault(fp(own), {"at": clock.now().isoformat(timespec="seconds"), "s": "new"})
        if action == "cs":
            rec["s"] = "skipped"
            self._buttons(message_id, buttons(target, own, "skipped"))
            self.a.state.save("comment skipped")
            return "Skipped. You can still tap a reply later."
        if action in ("ch", "cu"):
            try:
                self.a.ig.hide_comment(own, action == "ch")
            except IGError as e:
                print("comments: hide failed:", e)
                return f"Instagram said no: {e}"[:200]
            rec["s"] = "hidden" if action == "ch" else "new"
            self._buttons(message_id, buttons(target, own, "hidden" if action == "ch" else None))
            self.a.state.save("comment hidden" if action == "ch" else "comment shown")
            return "Hidden on Instagram." if action == "ch" else "Visible again."
        return "Done"

    def custom(self, text, target, own, card_id):
        """You replied to a card with your own words: post them under that comment."""
        rec = self.book.setdefault(fp(own), {"at": clock.now().isoformat(timespec="seconds"), "s": "new"})
        out = self._post(target, own, text.strip()[:2200], card_id, rec)
        self.a.alert(("✅ " if out.startswith("Reply posted") else "❌ ") + esc(out))

    def _post(self, target, own, text, message_id, rec):
        if not self.a.ig:
            return "Instagram isn't connected on this run. Try again in a minute."
        try:
            reply_id = self.a.ig.reply_comment(target, text)
        except IGError as e:
            print("comments: reply failed:", e)
            return f"Instagram said no: {e}"[:200]
        rec["s"] = "replied"
        self._buttons(message_id, buttons(target, own, "replied", reply_id))
        self.a.state.save("comment replied")
        return "Reply posted on Instagram."

    def _undo(self, reply_id, target, own, message_id):
        try:
            self.a.ig.delete_comment(reply_id)
        except IGError as e:
            print("comments: undo failed:", e)
            return f"Instagram said no: {e}"[:200]
        self.book.setdefault(fp(own), {"at": clock.now().isoformat(timespec="seconds")})["s"] = "new"
        self._buttons(message_id, buttons(target, own))
        self.a.state.save("comment reply removed")
        return "Your reply was removed from Instagram."

    def _buttons(self, message_id, b):
        if message_id and self.a.tg:
            self.a.tg.set_buttons(message_id, b)
