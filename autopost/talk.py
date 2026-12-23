"""Talk to Claude from Telegram: a plain message or voice note to this bot starts Claude, and Claude's answer comes
back to the same chat.

You write -> this bot (already listening) saves your words in the private ms-brain repo (inbox/telegram/) and starts a
Claude run -> Claude does the work and leaves its answer in the same folder -> this bot sends you the answer. Because
your words are saved before Claude starts, a message is never lost if Claude can't start at that moment.

This repo and its Actions logs are public. So your words and Claude's answers are never printed, never put in an
error message and never saved here: the state only keeps file names of answers already sent. Only messages whose
sender is your own Telegram account are passed on. Claude can change drafts, scripts and the schedule, but it can
never approve: posting still needs your tap.

Secrets: CLAUDE_TALK_TOKEN (starts that one Claude task, nothing else) and BRAIN_TOKEN (GitHub, only ms-brain,
Contents: read and write). Without them the bot behaves as before."""
import base64
import json
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time as _time
from datetime import datetime, timedelta
from pathlib import Path

import requests

from . import clock
from .config import env
from .telegram import esc

TASK_ID = "trig_01P5Zwuj5qaYAG87Wr9p5VdK"      # not a secret: it does nothing without the token
FIRE_URL = "https://api.anthropic.com/v1/claude_code/routines/{}/fire"
FOLDER = "inbox/telegram"
QUIET_S = 12             # you often send 2-3 short messages in a row: wait this long, then send them together
BUSY_POLL_S = 10         # while an answer is expected, look for it this often
BUSY_MIN = 30            # ... for this long after your last message
KEEP_SENT = 400          # file names of answers already delivered
MAX_AGE_H = 48           # never deliver an answer older than this (first run after setup)
MAX_VOICE_S = 300
WHISPER = ("faster-whisper==1.2.1", "av==18.0.0")     # newer av breaks this version
WHISPER_MODEL = "large-v3-turbo"
NAME = re.compile(r"(in|out)-([bd]\d+)(?:-\d+)?\.json$")

SECRET = re.compile(r"sk-ant-[\w-]{8,}|gh[pousr]_\w{20,}|github_pat_\w{20,}|\b\d{8,10}:[\w-]{30,}|EAA\w{40,}|ya29\.[\w-]{20,}")


class TalkError(Exception):
    """Carries only a short reason that is safe in public logs."""


def item_of(message, state, items):
    """The scheduled item a Telegram message is about: from its buttons, or from the title in its text."""
    if not message:
        return None
    by_id = {i.id: i for i in items}
    for row in (message.get("reply_markup") or {}).get("inline_keyboard") or []:
        for b in row:
            iid = (b.get("callback_data") or "").partition("|")[2]
            if iid in by_id:
                return by_id[iid]
    mid = message.get("message_id")
    for iid, p in (state.get("previewed") or {}).items():
        if mid and p.get("message_id") == mid and iid in by_id:
            return by_id[iid]
    lines = (message.get("text") or message.get("caption") or "").splitlines()
    hits = [i for i in items if (i.title or i.id) in lines and any(clock.fmt(i.when) in ln for ln in lines)]
    return hits[0] if len(hits) == 1 else None


class Talk:
    def __init__(self, agent, http=requests, heard=None):
        self.a = agent
        self.http = http
        self.token = env("CLAUDE_TALK_TOKEN")
        self.brain = env("BRAIN_TOKEN")
        owner = (env("GITHUB_REPOSITORY") or "/").split("/")[0]
        self.repo = env("BRAIN_REPO") or f"{owner}/ms-brain"
        self.transcribe = heard or transcribe
        self.pending = []                    # your messages not yet passed on, oldest first
        self.last_at = 0.0
        self.done_voices = queue.Queue()     # finished voice notes, from the worker threads
        self.threads = []
        self.etag = None

    @property
    def on(self):
        return bool(self.token and self.brain)

    # ------------------------------------------------------------------ your messages
    def take(self, update):
        """Takes a message meant for Claude. Returns False when it isn't one (the bot then handles it as before)."""
        msg = update.get("message") or {}
        if not self.on or str((msg.get("from") or {}).get("id")) != str(self.a.tg.chat_id):
            return False
        entry = {"key": f"d{update['update_id']}", "at": clock.now().isoformat(timespec="seconds")}
        if any(k in msg for k in ("forward_origin", "forward_from", "forward_date")):
            entry["forwarded"] = True
        back = msg.get("reply_to_message") or {}
        it = item_of(back, self.a.state, self.a.items)
        if it:
            s = self.a.state
            entry["about"] = {"id": it.id, "title": it.title or it.id, "when": it.when.isoformat(), "type": it.type,
                              "state": "posted" if it.id in s["posted"] else "on hold" if it.id in s["holds"] else
                                       "approved" if self.a.approved(it) else "missed" if self.a.done(it) else "waiting for his tap"}
        quoted = back.get("text") or back.get("caption")
        if quoted:
            entry["quoted"] = quoted[:3000]
        voice = msg.get("voice") or msg.get("audio")
        if voice:
            if (voice.get("duration") or 0) > MAX_VOICE_S:
                self.tell("That voice note is over 5 minutes. Please send it in shorter parts.")
                return True
            t = threading.Thread(target=self._hear, args=(voice["file_id"], entry), daemon=True)
            self.threads.append(t)
            t.start()
            return True
        text = (msg.get("text") or msg.get("caption") or "").strip()
        if any(k in msg for k in ("photo", "video", "document", "animation", "sticker", "video_note")):
            if not text:
                self.tell("I can read text and voice notes here, not pictures or files yet. Tell me in words what you want.")
                return True
            entry["note"] = "He attached a picture or file that you can't see."
        if not text:
            return False
        self._add({**entry, "text": text})
        return True

    def _add(self, entry):
        self.pending.append(entry)
        self.last_at = _time.monotonic()

    def _hear(self, file_id, entry):
        """Runs beside the bot, so taps are still answered while a voice note is being written out."""
        try:
            with tempfile.TemporaryDirectory() as d:
                path = Path(d) / "voice.ogg"
                path.write_bytes(self.a.tg.download(file_id))
                self.done_voices.put({**entry, "text": self.transcribe(path), "voice": True})
        except Exception as e:
            print("talk: voice note failed:", type(e).__name__)
            self.done_voices.put({**entry, "text": ""})

    def _collect_voices(self):
        while True:
            try:
                entry = self.done_voices.get_nowait()
            except queue.Empty:
                break
            if entry["text"]:
                self.tell(f"🎙 I heard: “{entry['text']}”")
                self._add(entry)
            else:
                self.tell("I couldn't make out that voice note. Please say it again, or type it.")
        self.threads = [t for t in self.threads if t.is_alive()]

    def wait_s(self, seconds):
        """How long the next look at Telegram may take, given what is still in the air."""
        if self.pending or self.threads:
            return min(seconds, QUIET_S)
        at = self.a.state.get("talk_at")
        if self.on and at and clock.now() - datetime.fromisoformat(at) < timedelta(minutes=BUSY_MIN):
            return min(seconds, BUSY_POLL_S)
        return seconds

    # ------------------------------------------------------------------ the round trip
    def step(self, force=False):
        """One round: finished voice notes, then your waiting messages (once you've paused), then Claude's answers.
        Never breaks a run."""
        if not self.on:
            return
        try:
            self._collect_voices()
            if self.pending and (force or _time.monotonic() - self.last_at >= QUIET_S - 1):
                batch, self.pending = self.pending, []
                self.pass_on(batch)
            self.deliver()
        except Exception as e:
            print("talk: unexpected", type(e).__name__)      # never the message: it could quote your words

    def finish(self):
        """The run is ending: write out what is still being heard and pass everything on."""
        for t in list(self.threads):
            t.join(timeout=300)
        self.step(force=True)

    def pass_on(self, batch):
        """Saves your messages for Claude, then starts Claude."""
        key = batch[0]["key"]
        note = {"key": key, "bot": "daaku", "at": batch[0]["at"], "messages": []}
        for m in batch:
            note["messages"].append({k: m[k] for k in ("text", "voice", "forwarded", "note", "about", "quoted") if k in m})
        for k in ("about", "quoted"):        # the usual case: one thing is being talked about
            seen = [m[k] for m in batch if k in m]
            if seen and all(s == seen[0] for s in seen):
                note[k] = seen[0]
                for m in note["messages"]:
                    m.pop(k, None)
        try:
            self.save(f"in-{key}.json", SECRET.sub("[removed: looks like a secret key]", json.dumps(note, ensure_ascii=False, indent=2)))
        except TalkError as e:
            print("talk: couldn't save for Claude:", e)
            self.tell(f"⚠️ I couldn't pass this to Claude ({e}). Please send it again in a few minutes.")
            return
        self.start_claude()

    def save(self, name, text):
        """A new file in the private repo. A second try with the same name can't make a second copy."""
        body = {"message": "telegram: message in [skip ci]", "branch": "main", "content": base64.b64encode(text.encode()).decode()}
        for attempt in range(4):
            try:
                r = self.http.put(f"https://api.github.com/repos/{self.repo}/contents/{FOLDER}/{name}", json=body, timeout=30,
                                  headers={"Authorization": f"Bearer {self.brain}", "X-GitHub-Api-Version": "2022-11-28"})
                code = r.status_code
            except requests.RequestException:
                code = 0
            if code in (200, 201) or (code == 422 and attempt):      # 422 on a retry: the first try did save it
                return
            if code in (401, 403, 404):
                raise TalkError("the BRAIN_TOKEN secret is wrong, expired, or can't write to ms-brain")
            _time.sleep(2 * (attempt + 1))                           # 409: someone else saved at the same moment
        raise TalkError(f"GitHub didn't answer, code {code}")

    def start_claude(self):
        self.a.state["talk_at"] = clock.now().isoformat(timespec="seconds")
        try:
            link = self.fire()
        except TalkError as e:
            print("talk: couldn't start Claude:", e)
            self.tell(f"⚠️ Your message is saved, but Claude couldn't start right now ({e}). It is picked up on the "
                      "Strategist's next run (every 2 hours, 10 AM to midnight), or write again later.")
        else:
            print("talk: passed on")
            self.tell("🧠 Claude is on it. The answer comes here."
                      + (f"\n<a href=\"{esc(link)}\">Watch it work</a>" if link.startswith("https://claude.ai/") else ""), html=True)
        self.a.state.save("talk")

    def fire(self):
        """Starts the Telegram desk task. It carries no words: the run reads them from ms-brain."""
        url = FIRE_URL.format(env("CLAUDE_TALK_TASK") or TASK_ID)
        for attempt in range(3):
            try:
                r = self.http.post(url, timeout=60, json={}, headers={"Authorization": f"Bearer {self.token}",
                                                                      "anthropic-version": "2023-06-01"})
            except requests.RequestException:
                raise TalkError("no connection") from None     # it may have started: never start it twice blindly
            if r.status_code == 200:
                return str((r.json() or {}).get("claude_code_session_url") or "")
            if r.status_code == 503 and attempt < 2:
                _time.sleep(5 * (attempt + 1))
                continue
            raise TalkError({401: "the CLAUDE_TALK_TOKEN secret is wrong or was replaced", 404: "its scheduled task is gone",
                             429: "too many messages this hour, or the Claude plan limit is reached"}
                            .get(r.status_code, f"error {r.status_code}"))

    def _get(self, path, **headers):
        return self.http.get(f"https://api.github.com/repos/{self.repo}/contents/{path}", params={"ref": "main"}, timeout=30,
                             headers={"Authorization": f"Bearer {self.brain}", "X-GitHub-Api-Version": "2022-11-28", **headers})

    def deliver(self):
        """Sends Claude's new answers (out-*), and starts Claude for what you wrote to the MS Brain bot (in-b*)."""
        extra = {"If-None-Match": self.etag} if self.etag else {}
        r = self._get(FOLDER, Accept="application/vnd.github+json", **extra)
        if r.status_code in (304, 404):
            return
        if r.status_code != 200:
            if not getattr(self, "_warned", False):
                self._warned = True
                print("talk: can't read answers, HTTP", r.status_code)
            return
        sent = self.a.state.setdefault("talk_sent", [])
        names = sorted(f["name"] for f in r.json() if f["name"] not in sent)
        answered = {m.group(2) for f in r.json() if (m := NAME.match(f["name"])) and m.group(1) == "out"}
        waiting = []
        for name in names:
            m = NAME.match(name)
            if m and (m.group(1) == "out" or m.group(2)[0] == "b"):
                g = self._get(f"{FOLDER}/{name}", Accept="application/vnd.github.raw+json")
                if g.status_code != 200:
                    return                        # try the whole list again on the next look
                waiting.append((m, name, json.loads(g.content)))
        start = False
        waiting.sort(key=lambda w: w[2].get("at") or "")
        for m, name, body in waiting:
            fresh = clock.now() - datetime.fromisoformat(body["at"]) < timedelta(hours=MAX_AGE_H)
            if m.group(1) == "out" and fresh:
                self.tell(body["text"])
            elif m.group(1) == "in" and fresh and m.group(2) not in answered:
                start = True
            sent.append(name)
        if waiting:
            self.a.state["talk_sent"] = sent[-KEEP_SENT:]
            self.a.state.save("talk")
        if start:
            self.start_claude()
        self.etag = r.headers.get("ETag")

    def tell(self, text, html=False):
        """To your chat only, and never printed."""
        text = text if html else esc(text)
        while text:
            cut = len(text) if len(text) <= 4000 else (text.rfind("\n", 1, 4000) if text.rfind("\n", 1, 4000) > 0 else 4000)
            try:
                self.a.tg.send(text[:cut])
            except Exception as e:
                print("talk: Telegram send failed:", type(e).__name__)
            text = text[cut:].lstrip("\n")


def transcribe(path):
    """Speech to text on this machine, free and private: nothing is sent to an outside service. The tool is installed
    the first time a voice note comes in, so ordinary runs stay fast."""
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", *WHISPER], check=True, capture_output=True, timeout=300)
    code = ("import sys\nfrom faster_whisper import WhisperModel\n"
            f"m = WhisperModel({WHISPER_MODEL!r}, device='cpu', compute_type='int8')\n"
            "a = dict(vad_filter=True, beam_size=2, initial_prompt='Modern Solution, reel, script, voice, caption, hook, remake')\n"
            "s, i = m.transcribe(sys.argv[1], **a)\n"
            "if i.language not in ('hi', 'en'): s, i = m.transcribe(sys.argv[1], language='hi', **a)\n"
            "print(' '.join(x.text.strip() for x in s))\n")
    r = subprocess.run([sys.executable, "-c", code, str(path)], check=True, capture_output=True, text=True, timeout=600)
    return r.stdout.strip()
