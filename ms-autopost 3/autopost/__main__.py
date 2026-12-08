"""python -m autopost <action>

  tick     the normal run (every 10 minutes on GitHub): read Telegram, preview, remind, post
  digest   send previews for everything in the next 48 hours, with approve buttons, right now
  test     check every connection and say hello on Telegram (run this once after setup)
  status   send the status to Telegram
  check    check every file and caption against Instagram's rules (no network)
  plan     print the schedule
"""
import sys
from datetime import timedelta

from . import clock, preflight
from .config import env, media_base_url
from .schedule import load
from .state import State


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
    return Agent(tg=tg, ig=ig)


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
        except IGError as e:
            print("✗ Instagram rejected the access key:", e); ok = False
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
    rep = preflight.check(items)
    errs = sum(len(r["errors"]) for r in rep.values())
    print(("✓" if not errs else "✗") + f" Schedule: {len(items)} items, {errs} errors")
    if errs:
        print(preflight.format_report(rep)); ok = False
    if ok and chat and tg_token:
        Telegram(tg_token, chat).send(f"✅ <b>Connected.</b> I'll post to @{me.get('username')} only what you approve here.\n\n"
                                      f"{len(items)} items are scheduled. Previews arrive 20 hours ahead and every evening at 8:30 PM.\n"
                                      "/plan shows the next 3 days.")
    print("\nALL GOOD" if ok else "\nFix the ✗ lines above, then run 'test' again.")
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
        make_agent().tick(); return 0
    if action == "digest":
        a = make_agent(need_ig=False)
        a.read_telegram()
        a.send_previews(force_hours=48)
        days = sorted({i.when.date() for i in a.items if not a.done(i) and clock.now() <= i.when <= clock.now() + timedelta(hours=48)})
        for d in days:
            a.send_digest(day=d, force=True)
        return 0
    if action == "status":
        a = make_agent(need_ig=False); a.read_telegram(); a.send_status(); return 0
    print(__doc__); return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
