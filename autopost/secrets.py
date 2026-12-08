"""Saves a refreshed Instagram access key back into the repo's Actions secrets (needs GH_PAT)."""
import base64

import requests

from .config import env


def update_secret(name, value):
    pat, repo = env("GH_PAT"), env("GITHUB_REPOSITORY")
    if not pat or not repo:
        return False
    from nacl import encoding, public
    h = {"Authorization": f"Bearer {pat}", "Accept": "application/vnd.github+json",
         "X-GitHub-Api-Version": "2022-11-28"}
    key = requests.get(f"https://api.github.com/repos/{repo}/actions/secrets/public-key", headers=h, timeout=30)
    if not key.ok:
        print("secret update: can't read public key:", key.status_code)
        return False
    k = key.json()
    box = public.SealedBox(public.PublicKey(k["key"].encode(), encoding.Base64Encoder()))
    enc = base64.b64encode(box.encrypt(value.encode())).decode()
    r = requests.put(f"https://api.github.com/repos/{repo}/actions/secrets/{name}", headers=h,
                     json={"encrypted_value": enc, "key_id": k["key_id"]}, timeout=30)
    print("secret update:", r.status_code)
    return r.status_code in (201, 204)
