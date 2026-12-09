"""Uploads approved reels to the Modern Solution YouTube channel as Shorts (YouTube Data API v3).

Signs in with the refresh token made once on abhay's Mac (secrets YT_CLIENT_ID, YT_CLIENT_SECRET,
YT_REFRESH_TOKEN). A reel goes to YouTube only after it went live on Instagram, so the one Telegram approval
covers both, and only in the version that was approved (the youtube block is part of the approval hash)."""
import json

import requests

TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
EDUCATION = "27"


class YTError(Exception):
    def __init__(self, message, transient=False, signin=False):
        super().__init__(message)
        self.transient = transient          # worth retrying: Google or the network had a hiccup
        self.signin = signin                # the sign-in itself failed (expired or revoked token)


def _why(r):
    try:
        e = r.json()
    except ValueError:
        return (r.text or "")[:200]
    if isinstance(e.get("error"), dict):
        errs = e["error"].get("errors") or [{}]
        return f"{e['error'].get('message', '')} ({errs[0].get('reason', '')})".strip()
    return f"{e.get('error', '')}: {e.get('error_description', '')}".strip(": ")


class YouTube:
    def __init__(self, client_id, client_secret, refresh_token, http=None):
        self.client_id, self.client_secret, self.refresh_token = client_id, client_secret, refresh_token
        self.http = http or requests.Session()
        self._token = None

    def token(self):
        if self._token:
            return self._token
        r = self.http.request("POST", TOKEN_URL, data={
            "client_id": self.client_id, "client_secret": self.client_secret,
            "refresh_token": self.refresh_token, "grant_type": "refresh_token"}, timeout=30)
        if not r.ok:
            raise YTError(f"YouTube sign-in refused: {_why(r)}", transient=r.status_code >= 500,
                          signin=r.status_code < 500)
        self._token = r.json()["access_token"]
        return self._token

    def _get(self, path, **params):
        r = self.http.request("GET", f"{API}/{path}", params=params,
                              headers={"Authorization": f"Bearer {self.token()}"}, timeout=30)
        if not r.ok:
            raise YTError(f"YouTube {path}: {_why(r)}", transient=r.status_code >= 500)
        return r.json()

    def channel(self):
        items = self._get("channels", part="snippet,contentDetails", mine="true").get("items") or []
        if not items:
            raise YTError("this Google account has no YouTube channel")
        return items[0]

    def recent_uploads(self, n=15):
        """Newest uploads of the channel: [{id, title, published}] (used to never upload the same reel twice)."""
        playlist = self.channel()["contentDetails"]["relatedPlaylists"]["uploads"]
        out = self._get("playlistItems", part="snippet", playlistId=playlist, maxResults=n).get("items") or []
        return [{"id": i["snippet"]["resourceId"]["videoId"], "title": i["snippet"]["title"],
                 "published": i["snippet"].get("publishedAt")} for i in out]

    def upload(self, path, title, description="", tags=(), privacy="public", category=EDUCATION):
        meta = {"snippet": {"title": title, "description": description, "tags": list(tags),
                            "categoryId": category, "defaultLanguage": "hi", "defaultAudioLanguage": "hi"},
                "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}}
        size = path.stat().st_size
        r = self.http.request("POST", UPLOAD_URL, params={"uploadType": "resumable", "part": "snippet,status"},
                              headers={"Authorization": f"Bearer {self.token()}",
                                       "Content-Type": "application/json; charset=UTF-8",
                                       "X-Upload-Content-Type": "video/mp4",
                                       "X-Upload-Content-Length": str(size)},
                              data=json.dumps(meta), timeout=60)
        if not r.ok or not r.headers.get("Location"):
            raise YTError(f"YouTube refused the upload: {_why(r)}", transient=r.status_code >= 500)
        with open(path, "rb") as f:
            r = self.http.request("PUT", r.headers["Location"],
                                  headers={"Authorization": f"Bearer {self.token()}", "Content-Type": "video/mp4",
                                           "Content-Length": str(size)}, data=f, timeout=900)
        if r.status_code not in (200, 201):
            raise YTError(f"YouTube upload failed: {_why(r)}", transient=r.status_code >= 500)
        return r.json()["id"]
