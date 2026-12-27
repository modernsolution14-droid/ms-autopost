"""Telegram bot: previews, approve/hold buttons, alerts. Only talks to your own chat."""
import html
import json
import time
from pathlib import Path

import requests

session = requests.Session()


def esc(s):
    return html.escape(str(s), quote=False)


def kb(rows):
    return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in rows]}


class Telegram:
    def __init__(self, token, chat_id):
        self.base = f"https://api.telegram.org/bot{token}"
        self.chat_id = str(chat_id) if chat_id else None

    SAFE_TO_RETRY = {"getUpdates", "getWebhookInfo", "getMe", "editMessageReplyMarkup", "answerCallbackQuery"}

    def _call(self, method, data=None, files=None, quiet=False):
        tries = 3 if method in self.SAFE_TO_RETRY and not files else 1   # never re-send a message twice
        for attempt in range(tries):
            try:
                r = session.post(f"{self.base}/{method}", data=data, files=files, timeout=120)
                body = r.json()
                break
            except Exception as e:
                if attempt < tries - 1:          # a network blip (connection reset): wait and ask again
                    time.sleep(3 * (attempt + 1))
                    continue
                if quiet:
                    return None
                raise RuntimeError(f"Telegram {method} failed: {type(e).__name__}") from None   # its text can hold the key
        if not body.get("ok"):
            if quiet:
                return None
            raise RuntimeError(f"Telegram {method}: {body.get('description')}")
        return body["result"]

    def _payload(self, text=None, buttons=None, caption=None):
        d = {"chat_id": self.chat_id, "parse_mode": "HTML"}
        if text is not None:
            d["text"] = text[:4096]; d["disable_web_page_preview"] = "true"
        if caption is not None:
            d["caption"] = caption[:1024]
        if buttons:
            d["reply_markup"] = json.dumps(buttons)
        return d

    # ---- sending ----
    def send(self, text, buttons=None):
        return self._call("sendMessage", self._payload(text=text, buttons=buttons))["message_id"]

    def send_photo(self, path, caption="", buttons=None):
        with open(path, "rb") as f:
            return self._call("sendPhoto", self._payload(caption=caption, buttons=buttons), {"photo": f})["message_id"]

    def send_video(self, path, caption="", buttons=None):
        with open(path, "rb") as f:
            return self._call("sendVideo", {**self._payload(caption=caption, buttons=buttons), "supports_streaming": "true"},
                              {"video": f})["message_id"]

    def send_album(self, paths, caption=""):
        paths = [Path(p) for p in paths][:10]
        media, files = [], {}
        for i, p in enumerate(paths):
            key = f"f{i}"
            kind = "video" if p.suffix.lower() in (".mp4", ".mov") else "photo"
            entry = {"type": kind, "media": f"attach://{key}"}
            if i == 0 and caption:
                entry["caption"] = caption[:1024]; entry["parse_mode"] = "HTML"
            media.append(entry); files[key] = open(p, "rb")
        try:
            res = self._call("sendMediaGroup", {"chat_id": self.chat_id, "media": json.dumps(media)}, files)
        finally:
            for f in files.values(): f.close()
        return [m["message_id"] for m in res]

    def set_buttons(self, message_id, buttons):
        self._call("editMessageReplyMarkup", {"chat_id": self.chat_id, "message_id": message_id,
                                               "reply_markup": json.dumps(buttons or {"inline_keyboard": []})}, quiet=True)

    def answer(self, callback_id, text):
        self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:200]}, quiet=True)

    # ---- receiving ----
    def updates(self, offset, wait=0):
        """wait > 0 keeps the request open (long poll): Telegram answers the moment you tap, or after `wait` s."""
        return self._call("getUpdates", {"offset": offset, "timeout": wait,
                                         "allowed_updates": json.dumps(["message", "callback_query"])}) or []

    def download(self, file_id):
        """A file you sent (a voice note). The address holds the bot's key, so an error never repeats it."""
        path = self._call("getFile", {"file_id": file_id})["file_path"]
        try:
            r = session.get(self.base.replace("/bot", "/file/bot", 1) + "/" + path, timeout=120)
        except requests.RequestException as e:
            raise RuntimeError(f"Telegram download failed: {type(e).__name__}") from None
        if r.status_code != 200:
            raise RuntimeError(f"Telegram download failed: HTTP {r.status_code}")
        return r.content

    def webhook_info(self):
        return self._call("getWebhookInfo", quiet=True)

    def me(self):
        return self._call("getMe")
