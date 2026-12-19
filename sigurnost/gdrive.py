"""Google Drive through its web API, with the narrow 'drive.file' permission: the site can only
see and change the files it created itself (the backup folder and the backups in it)."""
import os
from urllib.parse import urlencode

import requests

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
SCOPE = "https://www.googleapis.com/auth/drive.file"
FOLDER_NAME = "BIC Portal – backups"
FOLDER_MIME = "application/vnd.google-apps.folder"
TIMEOUT = 60


class DriveError(Exception):
    pass


def client_id():
    return os.environ.get("GOOGLE_CLIENT_ID", "").strip()


def client_secret():
    return os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()


def configured():
    return bool(client_id() and client_secret())


def auth_url(redirect_uri, state):
    return AUTH_URL + "?" + urlencode({
        "client_id": client_id(), "redirect_uri": redirect_uri, "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent", "include_granted_scopes": "true", "state": state})


def _check(r, what):
    if r.status_code >= 400:
        try:
            msg = r.json().get("error_description") or r.json().get("error", {})
            if isinstance(msg, dict):
                msg = msg.get("message", "")
        except ValueError:
            msg = r.text[:200]
        raise DriveError(f"{what}: {r.status_code} {msg}".strip())
    return r


def exchange_code(code, redirect_uri):
    r = _check(requests.post(TOKEN_URL, data={"code": code, "client_id": client_id(), "client_secret": client_secret(),
                                              "redirect_uri": redirect_uri, "grant_type": "authorization_code"}, timeout=TIMEOUT),
               "Google sign-in")
    j = r.json()
    if not j.get("refresh_token"):
        raise DriveError("Google did not return a long-term permission. Remove the app at myaccount.google.com/permissions and connect again.")
    return j["refresh_token"], j.get("access_token", "")


class Drive:
    def __init__(self, refresh_token):
        self.refresh_token = refresh_token
        self._token = None

    def token(self):
        if not self._token:
            r = _check(requests.post(TOKEN_URL, data={"refresh_token": self.refresh_token, "client_id": client_id(),
                                                      "client_secret": client_secret(), "grant_type": "refresh_token"},
                                     timeout=TIMEOUT), "Google permission")
            self._token = r.json()["access_token"]
        return self._token

    def _h(self, **extra):
        return {"Authorization": f"Bearer {self.token()}", **extra}

    def email(self):
        try:
            r = requests.get(f"{API}/about", params={"fields": "user(emailAddress)"}, headers=self._h(), timeout=TIMEOUT)
            return r.json().get("user", {}).get("emailAddress", "") if r.ok else ""
        except requests.RequestException:
            return ""

    def ensure_folder(self, folder_id=""):
        """The backup folder: the saved one if it still exists (and isn't in the trash), else a new one."""
        if folder_id:
            r = requests.get(f"{API}/files/{folder_id}", params={"fields": "id,trashed"}, headers=self._h(), timeout=TIMEOUT)
            if r.ok and not r.json().get("trashed"):
                return folder_id
        r = _check(requests.post(f"{API}/files", params={"fields": "id"}, json={"name": FOLDER_NAME, "mimeType": FOLDER_MIME},
                                 headers=self._h(), timeout=TIMEOUT), "Create backup folder")
        return r.json()["id"]

    def upload(self, path, name, folder_id, mime="application/zip"):
        size = os.path.getsize(path)
        r = _check(requests.post(UPLOAD, params={"uploadType": "resumable", "fields": "id"},
                                 json={"name": name, "parents": [folder_id]},
                                 headers=self._h(**{"X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(size)}),
                                 timeout=TIMEOUT), "Start upload")
        where = r.headers.get("Location")
        if not where:
            raise DriveError("Start upload: no upload address from Google")
        with open(path, "rb") as f:
            r = _check(requests.put(where, data=f, headers={"Content-Length": str(size), "Content-Type": mime}, timeout=600), "Upload")
        return r.json()["id"]

    def list(self, folder_id):
        out, page = [], None
        while True:
            params = {"q": f"'{folder_id}' in parents and trashed = false", "fields": "nextPageToken,files(id,name,size,createdTime)",
                      "pageSize": 1000}
            if page:
                params["pageToken"] = page
            j = _check(requests.get(f"{API}/files", params=params, headers=self._h(), timeout=TIMEOUT), "List backups").json()
            out += j.get("files", [])
            page = j.get("nextPageToken")
            if not page:
                return out

    def trash(self, file_id):
        """To the Drive trash (Google empties it after 30 days), not deleted outright."""
        _check(requests.patch(f"{API}/files/{file_id}", json={"trashed": True}, headers=self._h(), timeout=TIMEOUT), "Remove old backup")

    def revoke(self):
        try:
            requests.post("https://oauth2.googleapis.com/revoke", params={"token": self.refresh_token}, timeout=TIMEOUT)
        except requests.RequestException:
            pass
