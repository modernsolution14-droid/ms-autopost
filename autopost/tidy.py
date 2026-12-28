"""Takes videos off GitHub once they are posted (abhay, 28 Dec 2026: "don't make my GitHub too heavy"). His copies are on his
Mac: Desktop / Modern Solution Reels, one folder per reel.

It also keeps us posting: Instagram fetches every reel from this repo's GitHub Pages site, GitHub allows such a site 1 GB,
and on 28 Dec it held 825 MB. A video goes only when Instagram (and YouTube, if the item goes there too) has it for KEEP_DAYS
and no other item still needs the file. Covers and pictures stay, they are small.

    python -m autopost.tidy            # show what would go
    python -m autopost.tidy --delete   # take the files away (the workflow commits)

Not on the Mac either?  git log --diff-filter=D -- media/reels/<name>.mp4   then   git checkout <commit>^ -- media/reels/<name>.mp4
"""
import sys
from datetime import datetime, timedelta

from . import clock
from .config import ROOT
from .schedule import VIDEO_EXT, load
from .state import State

KEEP_DAYS = 1      # the bot retries a YouTube upload for 24 hours


def finished(it, state, before):
    """Everything this item had to do is done, and long enough ago."""
    records = [state["yt_posted" if it.type == "short" else "posted"].get(it.id)]
    if it.youtube and it.type == "reel":
        records.append(state["yt_posted"].get(it.id))
    return all(r and r.get("at") and datetime.fromisoformat(r["at"]) < before for r in records)


def removable(items, state, now):
    before, gone, needed = now - timedelta(days=KEEP_DAYS), set(), set()
    for it in items:
        (gone if finished(it, state, before) else needed).update(f for f in it.files() if f.lower().endswith(VIDEO_EXT))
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
