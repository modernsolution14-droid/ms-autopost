"""python -m autopost <action>

  tick     the normal run (every 10 minutes on GitHub): read Telegram, preview, remind, post
  digest   send previews for everything in the next 48 hours, with approve buttons, right now
  test     check every connection and say hello on Telegram (run this once after setup)
  status   send the status to Telegram
  delete   delete the posts whose media IDs are in DELETE_IDS (duplicates); refuses any post the
           records say is the real one
  check    check every file and caption against Instagram's rules (no network)
  plan     print the schedule
"""
import os
import sys
import time
from datetime import timedelta

from . import clock, preflight
from .config import env, media_base_url
from .schedule import load
from .state import State

STARTED = time.monotonic()


def make_agent(need_ig=True):
    from .instagram import Instagram
    from .runner import Agent
    from .telegram import Telegram
    tg_token, chat = env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_CHAT_ID")
    if not tg_token or not chat:
        sys.exit("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID secrets are required (run the 'test' action for help).")
    tg = Telegram(tg_token, chat)
    ig = None
    if need_ig:
        if not env("IG_ACCESS_TOKEN"):
            sys.exit("IG_ACCESS_TOKEN secret is missing.")
        ig = Instagram(env("IG_ACCESS_TOKEN"), env("IG_USER_ID"))
    yt = None
    if env("YT_CLIENT_ID") and env("YT_CLIENT_SECRET") and env("YT_REFRESH_TOKEN"):
        from .youtube import YouTube
        yt = YouTube(env("YT_CLIENT_ID"), env("YT_CLIENT_SECRET"), env("YT_REFRESH_TOKEN"))
    return Agent(tg=tg, ig=ig, yt=yt)


def action_test():
    import requests
    from .instagram import IGError, Instagram
    from .telegram import Telegram
    ok = True
    tg_token, chat = env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_CHAT_ID")
    if not tg_token:
        print("✗ TELEGRAM_BOT_TOKEN secret missing"); ok = False
    else:
        tg = Telegram(tg_token, chat)
        try:
            print("✓ Telegram bot:", "@" + tg.me()["username"])
        except Exception as e:
            print("✗ Telegram token rejected:", e); ok = False; tg = None
        if tg and not chat:
            ok = False
            print("✗ TELEGRAM_CHAT_ID secret missing. Send any message to your bot, then run 'test' again.")
            for u in tg.updates(None):
                c = (u.get("message") or {}).get("chat") or {}
                if c.get("type") == "private":
                    print(f"  → Your chat ID is {c['id']} ({c.get('first_name', '')}). Save it as the TELEGRAM_CHAT_ID secret.")
    ig = None
    if not env("IG_ACCESS_TOKEN"):
        print("✗ IG_ACCESS_TOKEN secret missing"); ok = False
    else:
        try:
            ig = Instagram(env("IG_ACCESS_TOKEN"), env("IG_USER_ID"))
            me = ig.me()
            print(f"✓ Instagram: @{me.get('username')} (id {ig.user_id}, {me.get('account_type')})")
            if me.get("account_type") not in ("BUSINESS", None):
                print("✗ The account is not a Business account. Stories can only be published to Business accounts.")
                ok = False
            lim = ig.publishing_limit()
            print(f"✓ Publishing quota used in the last 24 h: {lim.get('quota_usage', '?')} of {lim.get('config', {}).get('quota_total', '?')}")
            try:   # counts only: comment text never goes in these public logs
                media = ig.media_with_comments(12)
                withc = [m for m in media if m.get("comments_count")]
                n = sum(len(ig.comments(m["id"])) for m in withc[:3])
                print(f"✓ Comments: readable ({sum(m.get('comments_count') or 0 for m in media)} on the last {len(media)} posts, read {n})")
            except IGError as e:
                print("✗ Comments can't be read (needs instagram_manage_comments):", e); ok = False
        except IGError as e:
            print("✗ Instagram rejected the access key:", e); ok = False
    yt_name = None
    if env("YT_CLIENT_ID") and env("YT_CLIENT_SECRET") and env("YT_REFRESH_TOKEN"):
        from .youtube import YouTube
        try:
            sn = YouTube(env("YT_CLIENT_ID"), env("YT_CLIENT_SECRET"), env("YT_REFRESH_TOKEN")).channel().get("snippet", {})
            yt_name = sn.get("title")
            print(f"✓ YouTube: {yt_name} {sn.get('customUrl', '')}".rstrip())
        except Exception as e:
            print("✗ YouTube keys didn't work:", e)
            print("  On your Mac run: python3 ~/ms-voicelab/youtube/get_youtube_token.py")
            ok = False
    else:
        print("· YouTube keys not set (YT_CLIENT_ID, YT_CLIENT_SECRET, YT_REFRESH_TOKEN): reels go to Instagram only")
    talk = [n for n in ("CLAUDE_TALK_TOKEN", "BRAIN_TOKEN") if not env(n)]
    if talk:
        print("· Talk to Claude is off, secrets not set:", ", ".join(talk))
    else:
        from types import SimpleNamespace
        from .talk import Talk
        code = Talk(SimpleNamespace(state={}, items=[], tg=None))._get("README.md").status_code
        print("✓ Talk to Claude: answers can be read (send the bot a message to test the rest)" if code == 200
              else f"✗ Talk to Claude: BRAIN_TOKEN can't read ms-brain (HTTP {code})")
        ok = ok and code == 200
    base = media_base_url()
    items = load()
    if not base:
        print("✗ Can't work out the GitHub Pages address (set MEDIA_BASE_URL)"); ok = False
    else:
        probe = items[0].media[0] if items else None
        if probe:
            r = requests.head(base + probe, timeout=20)
            if r.status_code == 200:
                print(f"✓ GitHub Pages serves the files: {base}{probe} ({r.headers.get('content-type')})")
            else:
                print(f"✗ GitHub Pages returned HTTP {r.status_code} for {base}{probe}. Turn on Pages (Settings → Pages → main / root) and wait 2 minutes.")
                ok = False
    rep = preflight.check(items, posted=set(State.load()["posted"]))
    errs = sum(len(r["errors"]) for r in rep.values())
    print(("✓" if not errs else "✗") + f" Schedule: {len(items)} items, {errs} errors")
    if errs:
        print(preflight.format_report(rep)); ok = False
    if ok and chat and tg_token:
        Telegram(tg_token, chat).send(f"✅ <b>Connected.</b> I'll post to @{me.get('username')} only what you approve here.\n\n"
                                      f"{len(items)} items are scheduled. Previews arrive 20 hours ahead and every evening at 8:30 PM.\n"
                                      + (f"Approved reels also go to YouTube ({yt_name}) as Shorts.\n" if yt_name else "")
                                      + "/plan shows the next 3 days.")
    print("\nALL GOOD" if ok else "\nFix the ✗ lines above, then run 'test' again.")
    return 0 if ok else 1


def action_delete():
    """Removes duplicate posts. Only touches the IDs it is given, and never one the records say is the post
    that should stay up."""
    from .instagram import IGError
    from .runner import esc
    ids = [x for x in (env("DELETE_IDS") or "").replace(" ", ",").split(",") if x.strip()]
    if not ids:
        print("Give the media IDs to delete in the media_ids box."); return 2
    a = make_agent()
    a.state.sync()
    keep = {p.get("media_id") for p in a.state["posted"].values()}
    lines, ok = [], True
    for mid in ids:
        mid = mid.strip()
        if mid in keep:
            print(f"✗ {mid} is the post that should stay up. Not deleting it."); ok = False; continue
        try:
            info = a.ig.media_info(mid)
        except IGError as e:
            print(f"✗ {mid}: can't read it ({e}). Already deleted?"); ok = False; continue
        link = info.get("permalink") or mid
        try:
            a.ig.delete_media(mid)
        except IGError as e:
            print(f"✗ {link}: Instagram refused the delete: {e}"); ok = False
            lines.append(f"❌ Couldn't delete {esc(link)}: {esc(str(e))}\nPlease delete it in the Instagram app.")
            continue
        a.state["removed"][mid] = {"permalink": info.get("permalink"), "at": clock.now().isoformat(timespec="seconds"),
                                   "why": "duplicate"}
        a.state.save(f"removed duplicate {mid}")
        print(f"✓ deleted {link}")
        lines.append(f"🗑 Deleted duplicate: {esc(link)}")
    if lines:
        a.alert("\n".join(lines))
    return 0 if ok else 1


def main(argv):
    action = (argv[1] if len(argv) > 1 else "tick").strip().lower()
    if action == "check":
        items = load()
        st = State.load()
        rep = preflight.check(items, now=clock.now(), posted=set(st["posted"]))
        print(preflight.format_report(rep))
        return 1 if any(r["errors"] for r in rep.values()) else 0
    if action == "plan":
        for it in load():
            print(f"{clock.fmt(it.when):<24} {it.label:<12} {it.id:<26} {it.title}")
        return 0
    if action == "test":
        return action_test()
    if action == "tick":
        a = make_agent()
        a.live = True
        a.tick()
        # On GitHub a run keeps reading your taps live (~9.5 min) until the next run (every 10 min) takes over, so there is no gap.
        listen = float(env("LISTEN_SECONDS") or (570 if os.environ.get("GITHUB_ACTIONS") else 0))
        if listen > 0:
            a.listen(STARTED + listen)
        return 0
    if action == "digest":
        a = make_agent(need_ig=False)
        a.read_telegram()
        a.send_previews(force_hours=48)
        days = sorted({i.when.date() for i in a.items if not a.done(i) and clock.now() <= i.when <= clock.now() + timedelta(hours=48)})
        for d in days:
            a.send_digest(day=d, force=True)
        return 0
    if action == "delete":
        return action_delete()
    if action == "status":
        a = make_agent(need_ig=False); a.read_telegram(); a.send_status(); return 0
    print(__doc__); return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
