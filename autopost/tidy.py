"""Takes videos off the media page once they are posted, so the page never gets too big to post from.

Instagram fetches every reel from this repo's GitHub Pages site, and GitHub allows such a site 1 GB. On 28 Dec 2026 it
held 825 MB. A video goes only when Instagram (and YouTube, if the item goes there too) has it for KEEP_DAYS days and no
other item still needs the file. Covers and pictures stay, they are small.

    python -m autopost.tidy            # show what would go
    python -m autopost.tidy --delete   # take the files away (the workflow commits)

Get one back:  git log --diff-filter=D -- media/reels/<name>.mp4   then   git checkout <commit>^ -- media/reels/<name>.mp4
"""
import sys
from datetime import date, datetime, timedelta

from . import clock
from .config import ROOT
from .schedule import VIDEO_EXT, load
from .state import State

KEEP_DAYS = 3
TESTS_USE_UNTIL = date(2026, 12, 12)      # tests/test_agent.py replays the launch week with its real files


def finished(it, state, before):
    """Everything this item had to do is done, and long enough ago."""
    records = [state["yt_posted" if it.type == "short" else "posted"].get(it.id)]
    if it.youtube and it.type == "reel":
        records.append(state["yt_posted"].get(it.id))
    return all(r and r.get("at") and datetime.fromisoformat(r["at"]) < before for r in records)


def removable(items, state, now):
    before, gone, needed = now - timedelta(days=KEEP_DAYS), set(), set()
    for it in items:
        old = it.when.date() > TESTS_USE_UNTIL and finished(it, state, before)
        (gone if old else needed).update(f for f in it.files() if f.lower().endswith(VIDEO_EXT))
    return sorted(f for f in gone - needed if (ROOT / f).exists())


def main(argv):
    files = removable(load(), State.load(), clock.now())
    size = sum((ROOT / f).stat().st_size for f in files)
    for f in files:
        print(f)
        if "--delete" in argv:
            (ROOT / f).unlink()
    left = sum(p.stat().st_size for p in (ROOT / "media").rglob("*") if p.is_file()) - (0 if "--delete" in argv else size)
    print(f"{len(files)} posted videos, {size / 1e6:.0f} MB. Media page after that: {left / 1e6:.0f} MB of 1,000 MB")


if __name__ == "__main__":
    main(sys.argv[1:])
