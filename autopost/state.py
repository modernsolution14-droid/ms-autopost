"""What has been approved, previewed and posted. Saved to state/state.json and committed after every change
that matters, so a crash or a re-run can never post the same thing twice."""
import json
import subprocess

from .config import ROOT, STATE_FILE, in_ci

DEFAULT = {
    "telegram_offset": 0,
    "paused": False,
    "approvals": {},      # id -> {"hash", "at"}
    "holds": {},          # id -> {"at"}
    "previewed": {},      # id -> {"hash", "message_id", "at"}
    "reminded": {},       # id -> hash
    "posted": {},         # id -> {"media_id", "permalink", "at", "late_min"}
    "failed": {},         # id -> {"error", "at", "attempts"}
    "missed": {},         # id -> {"at"}
    "digests": {},        # "YYYY-MM-DD" -> {"message_id", "at"}
    "token": {},          # {"refreshed_at", "expires_at", "alerted_on"}
}


class State(dict):
    @classmethod
    def load(cls):
        data = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
        s = cls({k: (v.copy() if isinstance(v, dict) else v) for k, v in DEFAULT.items()})
        s.update(data)
        return s

    def save(self, message=None):
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(self, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
        if message and in_ci():
            commit(message)


def _git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def commit(message):
    rel = str(STATE_FILE.relative_to(ROOT))
    _git("add", rel)
    if _git("diff", "--cached", "--quiet").returncode == 0:
        return
    _git("commit", "-m", f"autopost: {message} [skip ci]")
    for _ in range(4):
        if _git("push").returncode == 0:
            return
        _git("pull", "--rebase", "-X", "theirs")
    print("WARNING: could not push state; it will be retried on the next run")
