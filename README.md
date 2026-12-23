# ms-autopost

Posts to the Modern Solution Instagram account (@modernsolution.in) on a schedule, but only what you approve on Telegram.

```
Claude prepares files + captions ──► schedule.yaml + media/ (this repo)
                                         │
GitHub Actions, every 10 min ────────────┤
   1. reads your Telegram taps            │
   2. sends previews (20 h ahead, and every evening at 8:30 PM for tomorrow)
   3. reminds you 90 min before anything unapproved
   4. at the exact minute: Instagram API ─► story / post / carousel / reel
   5. confirms on Telegram with the link  │
                                         ▼
GitHub Pages serves media/ so Instagram can fetch the files
```

**Nothing is posted unless you approved it.** If a file, caption or time changes after you approved it, you are asked again.

## Telegram

| You do | What happens |
|---|---|
| Tap **✅ Approve** under a preview | It will be posted at its time. The button changes to "Approved" within 10 minutes. |
| Tap **⏸ Hold** | It won't be posted. Tap again to approve. |
| Tap **✅ Approve all** under the evening summary | Approves all of tomorrow's items. |
| Send `/plan` | Next 3 days, with what's approved. |
| Send `/status` | Last posts, what's next, when the Instagram key expires. |
| Send `/pause` / `/resume` | Stops / restarts all posting. |

Messages you get: previews, the evening summary, "⚠️ Not approved yet" reminders, "✅ Live" with the link, and "❌" if something failed (with the reason).

**Talk to Claude** (`autopost/talk.py`): any plain message or voice note to this bot goes to Claude, and the answer
comes back in the same chat. Reply to a preview to talk about that reel. Claude can change scripts, drafts and the
schedule; it can never approve. Only the owner's own Telegram account is passed on, and nothing that is said is
saved or logged in this public repo. Needs two secrets: `CLAUDE_TALK_TOKEN` (the API token of the "Telegram desk"
scheduled task on claude.ai) and `BRAIN_READ_TOKEN` (a fine-grained GitHub token: only ms-brain, Contents: read-only).

## One-time setup

1. **Instagram**: Business account (not Creator: Instagram only lets apps publish stories to Business accounts).
2. **Meta developer app** at developers.facebook.com → Create app → use case *Manage messaging & content on Instagram*. New apps must use **API setup with Unified login**, which needs the app to belong to a **Business portfolio** (free; create one from the "+ Business portfolio" button). Then: *Create new configuration* → *Use this configuration* → Redirect URL `https://<your-user>.github.io/ms-autopost/` → Save → *Add account* (invites your Instagram as an Instagram Tester; accept on instagram.com → Settings → Website permissions → Apps and websites → Tester invites) → *Generate token* → copy it (shown once). The app can stay in Development mode because it only posts to your own account. (Apps created before 2026 with "Instagram login" work too: add a repository variable `IG_API_MODE` = `instagram`.)
3. **Telegram**: message @BotFather → `/newbot` → copy the bot token. Open your bot and send it "hi".
4. **This repo** must be **public** (free Actions minutes and free GitHub Pages).
   - Settings → Pages → Build and deployment → *Deploy from a branch* → `main` / `/ (root)` → Save.
   - Settings → Actions → General → Workflow permissions → *Read and write* → Save.
   - Settings → Secrets and variables → Actions → New repository secret:
     - `IG_ACCESS_TOKEN`: the Instagram token
     - `TELEGRAM_BOT_TOKEN`: the bot token
     - `TELEGRAM_CHAT_ID`: your chat ID (the `test` run prints it)
     - `GH_PAT` *(optional)*: a fine-grained token with **Secrets: read and write** on this repo, so the Instagram key renews itself every 60 days without you
5. Actions tab → **autopost** → Run workflow → action `test`. Fix any ✗ line and run it again until it says **ALL GOOD**. You'll get "✅ Connected" on Telegram.
6. Actions → autopost → Run workflow → action `digest`: previews for the next 48 hours arrive on Telegram.

## YouTube Shorts

A reel with a `youtube:` block also goes to the YouTube channel as a Short, right after it is live on Instagram.
The same Telegram approval covers both (the preview shows the YouTube title, and changing it asks you again).

```yaml
    youtube:
      title: "Dukaan Diaries Ep 2: Kursi khaali"     # up to 100 characters
      description: |
        ...
      tags: ["Modern Solution", "Dukaan Diaries"]
```

Needs the secrets `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN` (made once on the Mac with
`get_youtube_token.py`). Without them Instagram still posts and Telegram says the Short is waiting. A lost upload
reply is checked against the channel's uploads on the next run, so a Short is never uploaded twice.

## Limits (Instagram's, not this tool's)

- No stickers on stories: no polls, question boxes, links or music stickers. The stories here are designed as "reply to this story" instead, which needs no sticker.
- No highlights, no pinning, no profile edits through the API.
- Images must be JPEG ≤ 8 MB; story videos 3–60 s; reels H.264/AAC. `python -m autopost check` checks all of it.
- GitHub's timer can start a run late when GitHub is busy. Each run starts up to 13 minutes early and waits for the exact minute; if GitHub is more than 60 minutes late, the item is not posted and you get an alert.

## Files

- `schedule.yaml`: what posts when (India time)
- `media/`: the files (public through GitHub Pages)
- `state/state.json`: approvals and what's been posted (written by the bot; don't edit)
- `autopost/`: the code · `tests/test_agent.py`: a full simulated week (`python tests/test_agent.py`)

## It never posts the same thing twice

Every run, in this order:

1. **Fresh records.** The run checks out the newest `state/state.json` (not the copy from when it was queued), and pulls it again right before posting.
2. **Already posted?** Anything in `posted` is skipped. When two runs save at once, their records are merged; a "posted" record can never be overwritten or lost.
3. **Already on Instagram?** For posts and reels, the bot looks at your latest posts. If one with the same caption is already there, it records that post instead of publishing.
4. **Intent first.** Before pressing publish, the bot saves "publishing X with container Y". If anything goes wrong after that (lost reply, crash, failed save), the next run asks Instagram whether container Y went live and only records it. This also covers stories, which have no caption to match. If the bot can't save that note, it doesn't publish.
5. **No repeats in the schedule.** An item with the same files, or the same feed caption, as another item is blocked before it's even previewed, with a Telegram alert.
6. **Your approval.** Only what you approved, in the version you saw, is posted.

To remove a duplicate that slipped through: Actions → autopost → Run workflow → `delete`, with its media ID. The bot refuses to delete the copy its records say should stay. Deleting needs the delete permission on the access key; without it, delete the post in the Instagram app.
