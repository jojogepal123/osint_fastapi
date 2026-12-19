"""
social_check.py
---------------
Social platforms par number/email registration check karne ka best-effort module.

Har platform ka apna checker hai jo uske "forgot password / account recovery"
flow ko emulate karta hai aur, jahan platform deta hai, MASKED hint
(jaise ********91 *******@gmail.com) return karta hai.

IMPORTANT REALITY:
- Ye UNOFFICIAL endpoints hain (koi official public API nahi).
- Datacenter IP / zyada requests par platforms 429/403/400 de sakte hain.
- Jahan parse nahi hota, wahan status "unknown" aata hai (guess nahi karte).

Status: exists | not_exists | unknown | rate_limited | error
"""

import http.cookiejar
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

SEC_NAV = {"sec-ch-ua": '"Chromium";v="120"', "sec-fetch-dest": "document",
           "sec-fetch-mode": "navigate", "sec-fetch-site": "none"}


class SocialResult:
    def __init__(self, platform, status, masked=None, detail="", method="recovery"):
        self.platform = platform
        self.status = status
        self.masked = masked or []
        self.detail = detail
        self.method = method

    def to_dict(self):
        return {"app": self.platform, "status": self.status,
                "masked": self.masked, "detail": self.detail, "method": self.method}


class Session:
    """Ek cookie-jar based session, optional proxy ke saath (browser jaisa)."""

    def __init__(self, proxy=None):
        self.proxy = proxy
        self.cj = http.cookiejar.CookieJar()
        self._build()

    def _build(self):
        handlers = [urllib.request.HTTPCookieProcessor(self.cj)]
        if self.proxy:
            if self.proxy.startswith("socks"):
                try:
                    import socks  # PySocks
                    from sockshandler import SocksiPyHandler  # PySocks ke saath
                    u = urllib.parse.urlparse(self.proxy)
                    kw = {"rdns": True}
                    if u.username:
                        kw["username"] = urllib.parse.unquote(u.username)
                    if u.password:
                        kw["password"] = urllib.parse.unquote(u.password)
                    handlers.append(SocksiPyHandler(socks.SOCKS5, u.hostname, u.port, **kw))
                except Exception:
                    pass  # PySocks na ho toh direct
            else:
                handlers.append(urllib.request.ProxyHandler(
                    {"http": self.proxy, "https": self.proxy}))
        self.opener = urllib.request.build_opener(*handlers)

    def req(self, url, data=None, headers=None, method=None):
        h = {"User-Agent": UA, "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"}
        if headers:
            h.update(headers)
        if isinstance(data, dict):
            data = urllib.parse.urlencode(data).encode()
            h["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(url, data=data, headers=h, method=method)
        try:
            with self.opener.open(req, timeout=25) as resp:
                return resp.status, resp.geturl(), resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, url, e.read().decode("utf-8", "replace")
        except Exception as e:
            return None, url, f"ERR {e}"

    def cookie(self, name):
        return next((c.value for c in self.cj if c.name == name), None)


def _masked_in_text(text):
    """Text se masked email/phone patterns nikaalo."""
    out = set()
    for m in re.findall(r"[*\u2022]{1,}[^\s<>\"']{0,4}@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", text):
        out.add(m)
    for m in re.findall(r"[*\u2022]{2,}[\d*]{2,}", text):
        if len(m) >= 4:
            out.add(m)
    return sorted(out)[:5]


# ---------------------------------------------------------------------------
# INSTAGRAM (verified flow: JS challenge solve + account_recovery_send_ajax)
# ---------------------------------------------------------------------------

def check_instagram(s, value):
    st, _, body = s.req("https://www.instagram.com/accounts/password/reset/",
                        headers={"X-IG-App-ID": "936619743392459"})
    ch = re.search(r"fetch\('([^']+)'", body)
    if ch:
        s.req("https://www.instagram.com" + ch.group(1), data=b"", method="POST", headers={
            "X-IG-App-ID": "936619743392459", "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
            "Referer": "https://www.instagram.com/accounts/password/reset/"})
        st, _, body = s.req("https://www.instagram.com/accounts/password/reset/",
                            headers={"X-IG-App-ID": "936619743392459"})
    m = re.search(r'"csrf_token":"([^"]+)"', body)
    tok = m.group(1) if m else s.cookie("csrftoken")
    if not tok:
        return SocialResult("Instagram", "error", detail="CSRF token nahi mila (blocked?)")
    st, _, b = s.req("https://www.instagram.com/api/v1/web/accounts/account_recovery_send_ajax/",
                     data={"email_or_username": value, "recaptcha_challenge_field": ""},
                     headers={"X-IG-App-ID": "936619743392459", "X-CSRFToken": tok,
                              "X-Requested-With": "XMLHttpRequest", "sec-fetch-mode": "cors",
                              "sec-fetch-site": "same-origin",
                              "Referer": "https://www.instagram.com/accounts/password/reset/"})
    if st == 429:
        return SocialResult("Instagram", "rate_limited", detail="Instagram ne rate-limit kiya, thodi der baad try karein")
    if st != 200:
        return SocialResult("Instagram", "error", detail=f"HTTP {st}")
    try:
        data = json.loads(b)
    except Exception:
        data = {}
    masked = data.get("masked_emails") or data.get("masked_email") or []
    if isinstance(masked, str):
        masked = [masked]
    cp = data.get("contact_point")
    msg = (data.get("message") or "").lower()
    not_found = (data.get("status") == "fail" or "no " in msg
                 or "couldn't find" in msg or "not found" in msg)
    if not_found and not masked:
        return SocialResult("Instagram", "not_exists", detail="Is value ka account nahi mila")
    if masked or cp:
        return SocialResult("Instagram", "exists", masked=masked,
                            detail=f"Account mila (contact: {cp or 'email/phone'})")
    return SocialResult("Instagram", "unknown", detail="Response parse nahi hua", masked=_masked_in_text(b))


# ---------------------------------------------------------------------------
# FACEBOOK (identify flow; result mostly JS-render, best-effort signal)
# ---------------------------------------------------------------------------

def check_facebook(s, value):
    s.req("https://www.facebook.com/", headers={"Accept": "text/html", **SEC_NAV})
    st, _, body = s.req("https://www.facebook.com/login/identify",
                        headers={"Accept": "text/html", **SEC_NAV,
                                 "Referer": "https://www.facebook.com/"})
    lsd = re.search(r'"lsd":\{"name":"lsd","value":"([^"]+)"', body)
    jz = re.search(r"jazoest=(\d+)", body)
    if not lsd:
        return SocialResult("Facebook", "unknown", detail="Form token nahi mila (blocked?)")
    data = {"email": value, "did_submit": "Search", "lsd": lsd.group(1),
            "jazoest": jz.group(1) if jz else "", "__a": "1"}
    st, final, body = s.req("https://www.facebook.com/login/identify", data=data,
                            headers={"Accept": "text/html", **SEC_NAV,
                                     "Referer": "https://www.facebook.com/login/identify",
                                     "Origin": "https://www.facebook.com"})
    if st == 429:
        return SocialResult("Facebook", "rate_limited", detail="Facebook ne rate-limit kiya")
    if st not in (200, 302):
        return SocialResult("Facebook", "error", detail=f"HTTP {st}")
    low = body.lower()
    if "recover/initiate" in final or "recover/initiate" in low:
        return SocialResult("Facebook", "exists", masked=_masked_in_text(body),
                            detail="Account mila (recovery page)")
    if "no search results" in low or "no account found" in low or "no accounts" in low:
        return SocialResult("Facebook", "not_exists", detail="Is value ka account nahi mila")
    # clue: result mostly client-render hota hai
    masked = _masked_in_text(body)
    if masked:
        return SocialResult("Facebook", "exists", masked=masked, detail="Account ke hints mile")
    return SocialResult("Facebook", "unknown",
                        detail="Page load hua par result client-side hai; agar 'recovery' page dikhe toh account hai")


# ---------------------------------------------------------------------------
# TINDER (account_recovery endpoint)
# ---------------------------------------------------------------------------

def check_tinder(s, phone):
    if not phone:
        return SocialResult("Tinder", "error", detail="Tinder check ke liye phone number chahiye")
    H = {"platform": "web", "app-session-id": "fincheck",
         "persistent-device-uuid": "11111111-1111-1111-1111-111111111111",
         "tinder-version": "3.0.0", "x-supported-image-formats": "webp",
         "Content-Type": "application/json", "Accept": "application/json"}
    st, _, b = s.req("https://api.gotinder.com/v3/auth/account_recovery",
                     data=json.dumps({"account_identifier": phone}).encode(), headers=H)
    if st == 429:
        return SocialResult("Tinder", "rate_limited", detail="Tinder ne rate-limit kiya")
    if st == 404:
        return SocialResult("Tinder", "unknown", detail="Endpoint abhi 404 de raha hai (region/token gating)")
    if st != 200:
        return SocialResult("Tinder", "error", detail=f"HTTP {st}")
    try:
        data = json.loads(b)
    except Exception:
        data = {}
    masked = _masked_in_text(b)
    return SocialResult("Tinder", "exists" if data else "unknown",
                        masked=masked, detail="Recovery response mila")


# ---------------------------------------------------------------------------
# X / TWITTER (begin_password_reset)
# ---------------------------------------------------------------------------

def check_x(s, value):
    BEARER = ("AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D1Zv7ttfk8LF81"
              "IUq16cHjhLTvJu4FA33AGWWjCpTnA")
    st, _, b = s.req("https://api.x.com/1.1/guest/activate.json", data=b"",
                     headers={"Authorization": "Bearer " + BEARER})
    gt = re.search(r'"guest_token":"(\d+)"', b)
    if not gt:
        return SocialResult("X", "unknown", detail="Guest token nahi mila")
    st, _, b = s.req("https://api.x.com/1.1/account/begin_password_reset.json",
                     data={"account_identifier": value},
                     headers={"Authorization": "Bearer " + BEARER,
                              "x-guest-token": gt.group(1)})
    if st == 429:
        return SocialResult("X", "rate_limited", detail="X ne rate-limit kiya")
    try:
        data = json.loads(b)
    except Exception:
        data = None
    if data is None:
        return SocialResult("X", "unknown", detail=f"HTTP {st} (endpoint shift)")
    if st == 200:
        masked = [data.get("masked_email"), data.get("masked_phone")]
        masked = [m for m in masked if m]
        return SocialResult("X", "exists", masked=masked,
                            detail=f"Account mila (contact: {data.get('contact_point') or 'email/phone'})")
    if st == 404:
        return SocialResult("X", "not_exists", detail="Is value ka account nahi mila")
    return SocialResult("X", "unknown", detail=f"HTTP {st}")


# ---------------------------------------------------------------------------
# PI NETWORK (best-effort probe)
# ---------------------------------------------------------------------------

def check_pi(s, phone):
    if not phone:
        return SocialResult("Pi Network", "unknown", detail="Pi check ke liye phone number chahiye")
    candidates = [
        ("https://api.minepi.com/v2/users/exists", "GET"),
        ("https://api.minepi.com/v2/auth/phone/check", "GET"),
        ("https://api.minepi.com/v2/auth/check", "GET"),
    ]
    for url, method in candidates:
        st, _, b = s.req(url, headers={"Accept": "application/json"})
        if st == 200:
            try:
                data = json.loads(b)
            except Exception:
                data = b
            return SocialResult("Pi Network", "exists", masked=_masked_in_text(b),
                                detail=f"Response: {str(data)[:120]}")
    return SocialResult("Pi Network", "unknown",
                        detail="Pi ka public route abhi nahi mila (app-only API)")


CHECKERS = {
    "Instagram": "instagram",
    "Facebook": "facebook",
    "Tinder": "tinder",
    "X": "x",
    "Twitter": "x",
    "Pi Network": "pi",
}


class ProxyPool:
    """Proxy list ko round-robin rotate karta hai."""

    def __init__(self, items=None):
        self.items = [p.strip() for p in (items or []) if p and p.strip()]
        self.i = 0

    def __len__(self):
        return len(self.items)

    def next(self):
        if not self.items:
            return None
        p = self.items[self.i % len(self.items)]
        self.i += 1
        return p


def load_proxies(extra=None, path=None):
    """
    Proxies load karo: env FINCHECK_PROXIES (comma/newline), file, aur CLI args.
    Format: http://host:port  ya  http://user:pass@host:port  ya  socks5://host:port
    """
    items = []
    env = os.environ.get("FINCHECK_PROXIES", "")
    if env:
        items += [x for x in re.split(r"[,\n;]+", env) if x.strip()]
    if path and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                items += [ln.strip() for ln in f if ln.strip() and not ln.startswith("#")]
        except Exception:
            pass
    if extra:
        items += list(extra)
    seen, out = set(), []
    for p in items:
        p = p.strip()
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return out


def run(value, apps, input_type, proxies=None, retries=2):
    """
    Diye gaye apps me se sirf supported social apps ko live check karo.
    Har platform ke liye alag proxy (rotation) + rate-limit/error par retry.
    Returns: {app_name: SocialResult}
    """
    phone = ("+" + value) if input_type == "phone" else None
    email = value if input_type == "email" else None
    target = email or phone
    pool = ProxyPool(proxies or [])
    results = {}
    first = True
    for name in apps:
        key = CHECKERS.get(name)
        if not key:
            continue
        if not first:
            time.sleep(1.5)   # bursts kam karne ke liye
        first = False

        attempts = retries + 1 if pool else 1
        res = None
        for attempt in range(attempts):
            proxy = pool.next()          # rotate proxy
            s = Session(proxy)
            try:
                if key == "instagram":
                    res = check_instagram(s, target)
                elif key == "facebook":
                    res = check_facebook(s, target)
                elif key == "tinder":
                    res = check_tinder(s, phone)
                elif key == "x":
                    res = check_x(s, target)
                elif key == "pi":
                    res = check_pi(s, phone)
            except Exception as e:
                res = SocialResult(name, "error", detail=str(e))
            # sirf retry-worthy statuses par agla proxy try karo
            if res and res.status in ("rate_limited", "error") and attempt < attempts - 1:
                if proxy:
                    res.detail = (res.detail + f" (proxy retry {attempt+2})").strip()
                time.sleep(0.8)
                continue
            break
        if res:
            results[name] = res
    return results


if __name__ == "__main__":
    import sys
    val = sys.argv[1] if len(sys.argv) > 1 else "9876543210"
    itype = "email" if "@" in val else "phone"
    names = sys.argv[2:] or ["Instagram", "Facebook", "Tinder", "X", "Pi Network"]
    out = run(val, names, itype)
    for n, r in out.items():
        print(json.dumps(r.to_dict(), ensure_ascii=False))
