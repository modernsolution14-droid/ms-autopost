"""Instagram API with Instagram Login: create container -> wait until ready -> publish."""
import json

import requests

from . import clock
from .config import IG_API_MODE, IG_API_VERSION, IG_HOST, env

session = requests.Session()


class IGError(Exception):
    def __init__(self, message, code=None, subcode=None, transient=False, status=None):
        super().__init__(message)
        self.code, self.subcode, self.transient, self.status = code, subcode, transient, status

    def __str__(self):
        bits = [self.args[0]]
        if self.code is not None:
            bits.append(f"(code {self.code}{'/' + str(self.subcode) if self.subcode else ''})")
        return " ".join(bits)


TRANSIENT_CODES = {1, 2, 4, 17, 341, 368, 9004, 9007, -1, -2}


class Instagram:
    def __init__(self, token, user_id=None):
        self.token = token
        self.mode = IG_API_MODE
        self.base = f"{IG_HOST}/{IG_API_VERSION}"
        self.user_id = user_id or self._discover()
        self.dropped = []        # optional fields Instagram refused, so the post went out without them

    def _create(self, params, optional=()):
        """Creates a container. If Instagram rejects an optional field by name, retries once without it."""
        try:
            return self._call("POST", f"{self.user_id}/media", params)["id"]
        except IGError as e:
            bad = [k for k in optional if k in params and k in str(e).lower()]
            if not bad and e.code == 100 and "is_ai_generated" in optional and "is_ai_generated" in params:
                bad = ["is_ai_generated"]    # newest field: a vague "invalid parameter" must never block the post
            if e.transient or not bad:
                raise
            for k in bad:
                params.pop(k); self.dropped.append(k)
            print("Instagram refused", bad, "- retrying without:", e)
            return self._call("POST", f"{self.user_id}/media", params)["id"]

    # ---- low level ----
    def _call(self, method, path, params=None, data=None, tries=3, base=None):
        url = path if path.startswith("http") else f"{base or self.base}/{path.lstrip('/')}"
        params = dict(params or {}); params["access_token"] = self.token
        last = None
        for attempt in range(tries):
            try:
                q = method in ("GET", "DELETE")
                r = session.request(method, url, params=params if q else None,
                                    data=None if q else params, timeout=60)
            except requests.RequestException as e:
                last = IGError(f"network error: {type(e).__name__}", transient=True)   # its text can hold the key
            else:
                try:
                    body = r.json()
                except ValueError:
                    body = {}
                if r.ok and "error" not in body:
                    return body
                err = body.get("error", {}) if isinstance(body, dict) else {}
                code = err.get("code")
                msg = err.get("error_user_msg") or err.get("message") or f"HTTP {r.status_code}"
                if err.get("code") == 190:
                    msg = "Instagram key expired or was removed. Generate a new one in the Meta app and update IG_ACCESS_TOKEN. " + msg
                if self.token:
                    msg = msg.replace(self.token, "***")
                last = IGError(msg,
                               code=code, subcode=err.get("error_subcode"), status=r.status_code,
                               transient=bool(err.get("is_transient")) or r.status_code >= 500 or code in TRANSIENT_CODES)
                if not last.transient:
                    raise last
            if attempt < tries - 1:
                clock.sleep(10 * (attempt + 1) ** 2)
        raise last

    # ---- account ----
    def _discover(self):
        """Finds the Instagram account this key may post to."""
        if self.mode == "instagram":
            return self._call("GET", "me", {"fields": "user_id"})["user_id"]
        accounts = self._call("GET", "me/assigned_instagram_accounts", {"fields": "id,username"}).get("data") or []
        if not accounts:
            raise IGError("no Instagram account is shared with this key: generate it again and pick the account")
        want = (env("IG_USERNAME") or "").lstrip("@").lower()
        for a in accounts:
            if want and a.get("username", "").lower() == want:
                return a["id"]
        return accounts[0]["id"]

    def me(self):
        if self.mode == "instagram":
            return self._call("GET", "me", {"fields": "user_id,username,account_type,media_count"})
        d = self._call("GET", self.user_id, {"fields": "id,username,media_count"})
        d["user_id"] = d.get("id", self.user_id)
        return d

    def publishing_limit(self):
        d = self._call("GET", f"{self.user_id}/content_publishing_limit", {"fields": "quota_usage,config"})
        return (d.get("data") or [{}])[0]

    def refresh_token(self):
        """Only Instagram-login keys are refreshed this way; Unified-login keys are managed by Meta."""
        if self.mode != "instagram":
            return None
        return self._call("GET", f"{IG_HOST}/refresh_access_token", {"grant_type": "ig_refresh_token"})

    # ---- containers ----
    def create_image(self, url, caption=None, story=False, carousel_item=False, ai_label=False):
        p = {"image_url": url}
        if story: p["media_type"] = "STORIES"
        if carousel_item: p["is_carousel_item"] = "true"
        if caption: p["caption"] = caption
        if ai_label: p["is_ai_generated"] = "true"
        return self._create(p, ("is_ai_generated",))

    def create_video(self, url, media_type, caption=None, cover_url=None, share_to_feed=True,
                     collaborators=None, carousel_item=False, trial=None, ai_label=False):
        p = {"video_url": url, "media_type": media_type}
        if carousel_item: p["is_carousel_item"] = "true"
        if caption: p["caption"] = caption
        if cover_url: p["cover_url"] = cover_url
        if media_type == "REELS": p["share_to_feed"] = "true" if share_to_feed else "false"
        if collaborators: p["collaborators"] = ",".join(collaborators)
        if trial:   # never optional: if Instagram refuses it, fail rather than post to followers as a normal reel
            p["trial_params"] = json.dumps({"graduation_strategy": trial})
        if ai_label:  # Instagram's "AI info" label (Meta, 2 Dec 2026: unlabeled realistic AI audio isn't recommended)
            p["is_ai_generated"] = "true"
        return self._create(p, ("share_to_feed", "collaborators", "cover_url", "is_ai_generated"))

    def create_carousel(self, children, caption=None, collaborators=None, ai_label=False):
        p = {"media_type": "CAROUSEL", "children": ",".join(children)}
        if caption: p["caption"] = caption
        if collaborators: p["collaborators"] = ",".join(collaborators)
        if ai_label: p["is_ai_generated"] = "true"
        return self._create(p, ("collaborators", "is_ai_generated"))

    def wait_ready(self, container_id, timeout=600):
        """Polls until Instagram has fetched and processed the file."""
        deadline = clock.now().timestamp() + timeout
        while True:
            d = self._call("GET", container_id, {"fields": "status_code,status"})
            st = d.get("status_code")
            if st in ("FINISHED", "PUBLISHED"):
                return
            if st in ("ERROR", "EXPIRED"):
                raise IGError(f"Instagram couldn't process the file: {d.get('status') or st}")
            if clock.now().timestamp() > deadline:
                raise IGError(f"file still processing after {timeout // 60} min", transient=True)
            clock.sleep(10)

    def publish(self, container_id):
        """Never blindly re-sends a publish: after a failed reply it first asks whether the post went live."""
        last = None
        for attempt in range(4):
            try:
                return self._call("POST", f"{self.user_id}/media_publish", {"creation_id": container_id}, tries=1)["id"]
            except IGError as e:
                if not e.transient:
                    raise
                last = e
            try:
                st = self._call("GET", container_id, {"fields": "status_code"}).get("status_code")
            except IGError:
                st = None
            if st == "PUBLISHED":
                raise IGError("published, but Instagram's reply was lost", code="PUBLISHED", transient=True)
            clock.sleep(15 * (attempt + 1))
        raise last

    def container_status(self, container_id):
        return self._call("GET", container_id, {"fields": "status_code"}).get("status_code")

    # ---- reading back ----
    def media_info(self, media_id):
        return self._call("GET", media_id, {"fields": "id,permalink,media_type,media_product_type,timestamp"})

    def recent_media(self, limit=5):
        return self._call("GET", f"{self.user_id}/media",
                          {"fields": "id,caption,permalink,media_product_type,timestamp", "limit": limit}).get("data", [])

    def delete_media(self, media_id):
        """Deletes one post, reel or story from the account (Meta's IG Media delete endpoint)."""
        return self._call("DELETE", str(media_id), tries=1)

    # ---- comments (needs instagram_manage_comments) ----
    def username(self):
        if not getattr(self, "_username", None):
            self._username = (self.me().get("username") or "").lower()
        return self._username

    def media_with_comments(self, limit=12):
        return self._call("GET", f"{self.user_id}/media",
                          {"fields": "id,caption,permalink,timestamp,comments_count", "limit": limit}).get("data", [])

    def comments(self, media_id):
        """Top-level comments with their replies (newest 50)."""
        return self._call("GET", f"{media_id}/comments",
                          {"fields": "id,text,username,timestamp,hidden,replies{id,text,username,timestamp}",
                           "limit": 50}).get("data", [])

    def comment(self, media_id, message):
        """The page's own comment under its post. Sent once only, like a reply."""
        return self._call("POST", f"{media_id}/comments", {"message": message}, tries=1)["id"]

    def reply_comment(self, comment_id, message):
        """A public reply under the comment. Sent once only: a lost answer is never re-sent blindly."""
        return self._call("POST", f"{comment_id}/replies", {"message": message}, tries=1)["id"]

    def hide_comment(self, comment_id, hide=True):
        return self._call("POST", str(comment_id), {"hide": "true" if hide else "false"}, tries=1)

    def delete_comment(self, comment_id):
        return self._call("DELETE", str(comment_id), tries=1)

    def recent_stories(self):
        return self._call("GET", f"{self.user_id}/stories", {"fields": "id,permalink,timestamp"}).get("data", [])
