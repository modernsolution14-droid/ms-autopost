"""Settings. Secrets come from environment variables (GitHub Actions secrets)."""
import os
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
SCHEDULE_FILE = ROOT / "schedule.yaml"
STATE_FILE = ROOT / "state" / "state.json"

TZ = ZoneInfo("Asia/Kolkata")

# Instagram API. New Meta apps (2026) must use "API setup with Unified login" (graph.facebook.com,
# Business Integration System User token). Apps created earlier with "Instagram login" can set
# IG_API_MODE=instagram (graph.instagram.com, Instagram User token refreshed every 60 days).
IG_API_MODE = (os.getenv("IG_API_MODE") or "unified").strip().lower()
IG_HOST = "https://graph.instagram.com" if IG_API_MODE == "instagram" else "https://graph.facebook.com"
IG_API_VERSION = os.getenv("IG_API_VERSION") or "v26.0"

# Timing (minutes)
LOOKAHEAD_MIN = 13          # a run picks up items due within this window (runs start every 10 min)
GRACE_MIN = 60              # an item missed by up to this much is still posted, late, with an alert
REMIND_BEFORE_MIN = 90      # unapproved item due this soon -> reminder on Telegram
PREVIEW_AHEAD_HOURS = 20    # items due this soon are previewed right away, whatever the hour
DIGEST_AT = (20, 30)        # every evening at 8:30 PM IST: preview tomorrow + summary
TOKEN_REFRESH_DAYS = 6      # refresh the Instagram token this often (it lasts 60 days)


def env(name, default=None):
    v = os.getenv(name)
    return v.strip() if v and v.strip() else default


def media_base_url():
    """Public base URL where Instagram can fetch the files (GitHub Pages of this repo)."""
    explicit = env("MEDIA_BASE_URL")
    if explicit:
        return explicit.rstrip("/") + "/"
    repo = env("GITHUB_REPOSITORY")          # "owner/name", set by GitHub Actions
    if not repo:
        return None
    owner, name = repo.split("/", 1)
    if name.lower() == f"{owner.lower()}.github.io":
        return f"https://{owner.lower()}.github.io/"
    return f"https://{owner.lower()}.github.io/{name}/"


def in_ci():
    return env("GITHUB_ACTIONS") == "true"
