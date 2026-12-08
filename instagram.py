"""Instagram API with Instagram Login: create container -> wait until ready -> publish."""
import requests

from . import clock
from .config import IG_API_VERSION, IG_HOST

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
        self.base = f"{IG_HOST}/{IG_API_VERSION}"
        self.user_id = user_id or self.me()["user_id"]
        self.dropped = []        # optional fields Instagram refused, so the post went out without them

    def _create(self, params, optional=()):
        """Creates a container. If Instagram rejects an optional field by name, retries once without it."""
        try:
            return self._call("POST", f"{self.user_id}/media", params)["id"]
        except IGError as e:
            bad = [k for k in optional if k in params and k in str(e).lower()]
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
                r = session.request(method, url, params=params if method == "GET" else None,
                                    data=params if method != "GET" else None, timeout=60)
            except requests.RequestException as e:
                last = IGError(f"network error: {e}", transient=True)
            else:
                try:
                    body = r.json()
                except ValueError:
                    body = {}
                if r.ok and "error" not in body:
                    return body
                err = body.get("error", {}) if isinstance(body, dict) else {}
                code = err.get("code")
                last = IGError(err.get("error_user_msg") or err.get("message") or f"HTTP {r.status_code}",
                               code=code, subcode=err.get("error_subcode"), status=r.status_code,
                               transient=bool(err.get("is_transient")) or r.status_code >= 500 or code in TRANSIENT_CODES)
                if not last.transient:
                    raise last
            if attempt < tries - 1:
                clock.sleep(10 * (attempt + 1) ** 2)
        raise last

    # ---- account ----
    def me(self):
        return self._call("GET", "me", {"fields": "user_id,username,account_type,media_count"})

    def publishing_limit(self):
        d = self._call("GET", f"{self.user_id}/content_publishing_limit", {"fields": "quota_usage,config"})
        return (d.get("data") or [{}])[0]

    def refresh_token(self):
        return self._call("GET", f"{IG_HOST}/refresh_access_token", {"grant_type": "ig_refresh_token"})

    # ---- containers ----
    def create_image(self, url, caption=None, story=False, carousel_item=False):
        p = {"image_url": url}
        if story: p["media_type"] = "STORIES"
        if carousel_item: p["is_carousel_item"] = "true"
        if caption: p["caption"] = caption
        return self._create(p)

    def create_video(self, url, media_type, caption=None, cover_url=None, share_to_feed=True,
                     collaborators=None, carousel_item=False):
        p = {"video_url": url, "media_type": media_type}
        if carousel_item: p["is_carousel_item"] = "true"
        if caption: p["caption"] = caption
        if cover_url: p["cover_url"] = cover_url
        if media_type == "REELS": p["share_to_feed"] = "true" if share_to_feed else "false"
        if collaborators: p["collaborators"] = ",".join(collaborators)
        return self._create(p, ("share_to_feed", "collaborators", "cover_url"))

    def create_carousel(self, children, caption=None, collaborators=None):
        p = {"media_type": "CAROUSEL", "children": ",".join(children)}
        if caption: p["caption"] = caption
        if collaborators: p["collaborators"] = ",".join(collaborators)
        return self._create(p, ("collaborators",))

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

    # ---- reading back ----
    def media_info(self, media_id):
        return self._call("GET", media_id, {"fields": "id,permalink,media_type,media_product_type,timestamp"})

    def recent_media(self, limit=5):
        return self._call("GET", f"{self.user_id}/media",
                          {"fields": "id,caption,permalink,media_product_type,timestamp", "limit": limit}).get("data", [])

    def recent_stories(self):
        return self._call("GET", f"{self.user_id}/stories", {"fields": "id,permalink,timestamp"}).get("data", [])
