"""What has been approved, previewed and posted. Saved to state/state.json and committed after every change
that matters, so a crash or a re-run can never post the same thing twice.

On GitHub several runs can be queued one behind another. A run must never act on an old copy of this file,
so before posting it pulls the newest copy (sync), and when two runs both changed it, the copies are merged
key by key (merge) instead of one overwriting the other. Once something is recorded as posted, no later
copy can take that record away."""
import json
import subprocess

from .config import ROOT, STATE_FILE, in_ci

DEFAULT = {
    "telegram_offset": 0,
    "seen_updates": [],   # Telegram update ids already handled (newest 300)
    "paused": False,
    "approvals": {},      # id -> {"hash", "at"}
    "holds": {},          # id -> {"at"}
    "asked": {},          # id -> {"key", "message_id", "at", "kept"}: an agent's hold question already sent
    "previewed": {},      # id -> {"hash", "message_id", "at"}
    "reminded": {},       # id -> hash
    "posted": {},         # id -> {"media_id", "permalink", "at", "late_min"}
    "failed": {},         # id -> {"error", "at", "attempts"}
    "missed": {},         # id -> {"at"}
    "revived": {},        # id -> {"hash", "at"}: missed, then you said "post now"
    "publishing": {},     # id -> {"container", "at"}: written BEFORE publishing, so a lost reply can be checked
    "removed": {},        # media_id -> {"permalink", "at", "why"}  (duplicates deleted from Instagram)
    "digests": {},        # "YYYY-MM-DD" -> {"message_id", "at"}
    "token": {},          # {"refreshed_at", "expires_at", "alerted_on"}
    "yt_posted": {},      # id -> {"video_id", "url", "at"}: the Short made from this reel
    "yt_uploading": {},   # id -> {"at"}: written BEFORE uploading, so a lost reply is checked, never re-uploaded blindly
    "yt_failed": {},      # id -> {"error", "at", "attempts"}
    "comments": {},       # fingerprint of a comment id -> {"at", "s": new/replied/skipped/hidden/own/answered/old, "i"}
    "talk_at": "",        # when you last wrote to Claude here (the time only, never the words)
    "talk_sent": [],      # file names of Claude's answers already sent to you (newest 400)
    "comment_counts": {}, # fingerprint of a post id -> comments_count when last read
}
FIRST_WINS = ("posted", "missed", "removed", "yt_posted")   # the earliest record of these is the true one


def merge(remote, local):
    """Combines two copies of the state. For posted/missed the copy that recorded it first wins;
    for everything else the newer (local) value wins, and nothing that only one copy has is lost."""
    out = dict(remote)
    for k, v in local.items():
        r = remote.get(k)
        if isinstance(v, dict) and isinstance(r, dict):
            out[k] = {**v, **r} if k in FIRST_WINS else {**r, **v}
        elif k == "telegram_offset":
            out[k] = max(v or 0, r or 0)
        elif k == "talk_sent":
            out[k] = list(dict.fromkeys((r or []) + (v or [])))[-400:]
        elif k == "talk_at":
            out[k] = max(v or "", r or "")
        elif k == "seen_updates":
            out[k] = sorted(set(v or []) | set(r or []))[-300:]
        else:
            out[k] = v
    return out


def _dump(data):
    return json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


class State(dict):
    @classmethod
    def load(cls):
        data = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
        s = cls({k: (v.copy() if isinstance(v, dict) else v) for k, v in DEFAULT.items()})
        s.update(data)
        return s

    def _absorb(self, data):
        for k, v in data.items():
            self[k] = v

    def sync(self):
        """Pulls the newest state from GitHub and merges it in (CI only). Call before posting anything."""
        if not in_ci():
            return
        remote = _remote()
        if remote is not None:
            self._absorb(merge(remote, dict(self)))

    def save(self, message=None):
        """Writes the state (and on GitHub commits and pushes it). Returns False only if the push failed."""
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(_dump(self))
        if message and in_ci():
            pushed, merged = commit(message)
            if merged is not None:
                self._absorb(merged)
            return pushed
        return True


def _git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def _rel():
    return str(STATE_FILE.relative_to(ROOT))


def _remote():
    if _git("fetch", "-q", "origin", "main").returncode != 0:
        return None
    r = _git("show", f"origin/main:{_rel()}")
    try:
        return json.loads(r.stdout) if r.returncode == 0 else {}
    except ValueError:
        return None


def commit(message):
    """Commits and pushes the state. If GitHub has a newer copy, merges the two and pushes the result.
    Returns (pushed, merged): merged is the merged state when a merge happened, so the running agent can see
    what the other run did."""
    rel, merged = _rel(), None
    _git("add", rel)
    if _git("diff", "--cached", "--quiet").returncode == 0:
        return True, None
    _git("commit", "-q", "-m", f"autopost: {message} [skip ci]")
    for _ in range(5):
        if _git("push", "-q", "origin", "HEAD:main").returncode == 0:
            return True, merged
        remote = _remote()
        if remote is None:
            continue
        merged = merge(remote, json.loads(STATE_FILE.read_text()))
        _git("reset", "-q", "--hard", "origin/main")
        STATE_FILE.write_text(_dump(merged))
        _git("add", rel)
        _git("commit", "-q", "-m", f"autopost: {message} [skip ci]")
    print("WARNING: could not push state; it will be retried on the next run")
    return False, merged
