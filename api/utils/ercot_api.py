"""
Minimal client for the ERCOT Public API report archive.

Needs ERCOT_USERNAME, ERCOT_PASSWORD and ERCOT_SUBSCRIPTION_KEY in the environment.
ERCOT blocks some server addresses (including the live VPS). When PROXY_USER and
PROXY_PASS are set (same settings the scrapers use), report requests go through
that proxy. Sign-in does not need it and goes direct.
Never prints credentials or tokens.
"""
import csv
import datetime as dt
import io
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from zoneinfo import ZoneInfo

TOKEN_URL = ("https://ercotb2c.b2clogin.com/ercotb2c.onmicrosoft.com/"
             "B2C_1_PUBAPI-ROPC-FLOW/oauth2/v2.0/token")
CLIENT_ID = "fec253ea-0d06-4272-a5e6-b478baeecd70"
ARCHIVE = "https://api.ercot.com/api/public-reports/archive/"
PAUSE = 2.1   # seconds between requests, to stay under 30 a minute


def central_today() -> dt.date:
    """Today's date in ERCOT's time zone (publication times are Central), whatever the PC's clock says."""
    return dt.datetime.now(ZoneInfo("America/Chicago")).date()


def opener() -> urllib.request.OpenerDirector:
    user, password = os.getenv("PROXY_USER"), os.getenv("PROXY_PASS")
    if not (user and password):
        return urllib.request.build_opener()
    proxy = "http://{}:{}@{}:{}".format(
        urllib.parse.quote(user, safe=""), urllib.parse.quote(password, safe=""),
        os.getenv("PROXY_HOST", "geo.iproyal.com"), os.getenv("PROXY_PORT", "12321"))
    return urllib.request.build_opener(urllib.request.ProxyHandler({"https": proxy}))


class ErcotSession:
    def __init__(self):
        missing = [k for k in ("ERCOT_USERNAME", "ERCOT_PASSWORD", "ERCOT_SUBSCRIPTION_KEY")
                   if not os.getenv(k)]
        if missing:
            raise SystemExit("ERROR: set " + ", ".join(missing) + " in api/.env")
        self.token, self.at = None, 0.0
        self.opener = opener()

    def _headers(self) -> dict:
        if time.time() - self.at > 3000:   # tokens last one hour
            form = urllib.parse.urlencode({
                "username": os.environ["ERCOT_USERNAME"], "password": os.environ["ERCOT_PASSWORD"],
                "grant_type": "password", "scope": f"openid {CLIENT_ID} offline_access",
                "client_id": CLIENT_ID, "response_type": "id_token"}).encode()
            try:
                with urllib.request.urlopen(urllib.request.Request(TOKEN_URL, data=form), timeout=60) as r:
                    self.token = json.load(r)["id_token"]
            except urllib.error.HTTPError as err:
                raise SystemExit(f"ERROR: ERCOT sign-in failed ({err.code})")
            self.at = time.time()
        return {"Authorization": "Bearer " + self.token,
                "Ocp-Apim-Subscription-Key": os.environ["ERCOT_SUBSCRIPTION_KEY"]}

    def get(self, url: str) -> bytes | None:
        for attempt in range(5):
            time.sleep(PAUSE)
            try:
                request = urllib.request.Request(url, headers=self._headers())
                with self.opener.open(request, timeout=120) as r:
                    return r.read()
            except (urllib.error.URLError, OSError) as err:
                code = getattr(err, "code", None)
                if code in (401, 403):
                    self.at = 0.0
                print(f"retry {attempt + 1} ({code or 'network'})")
                time.sleep(20 * (attempt + 1))
        return None

    def documents(self, report: str, posted_from: str) -> list[tuple[str, int]]:
        """(posted datetime, document id) for every CSV posted on or after posted_from."""
        out, page, pages = [], 1, 1
        while page <= pages:
            raw = self.get(f"{ARCHIVE}{report}?size=1000&page={page}")
            if raw is None:
                raise SystemExit("ERROR: could not list the ERCOT archive; run again later")
            data = json.loads(raw)
            pages = data["_meta"]["totalPages"]
            found = [(a["postDatetime"], int(a["docId"])) for a in data["archives"]
                     if a["postDatetime"][:10] >= posted_from
                     and "xml" not in a.get("friendlyName", "").lower()]
            out += found
            if not found:      # the archive is listed newest first
                break
            page += 1
        return sorted(out)

    def rows(self, report: str, doc_id: int) -> list[dict] | None:
        """CSV rows of one document, keys lower-cased with punctuation removed."""
        body = self.get(f"{ARCHIVE}{report}?download={doc_id}")
        if body is None or not body.startswith(b"PK"):
            return None
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            text = io.TextIOWrapper(z.open(z.namelist()[0]), "utf-8-sig")
            return [{"".join(ch for ch in k.lower() if ch.isalnum()): v for k, v in row.items()}
                    for row in csv.DictReader(text)]
