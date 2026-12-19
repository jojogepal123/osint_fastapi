"""
focus_app.py (fast version)
---------------------------
Purana fincheck focus engine â€” same checks, par har platform alag endpoint par
hai aur sab parallel chalte hain. Result aate hi card bhar jata hai, baaki
"pending" dikhte rehte hain.

Chalao: python focus_app.py      â†’ http://127.0.0.1:8200
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import browser_check as bc      # noqa: E402
import flow_check                # noqa: E402
import social_check              # noqa: E402
import callerid                  # noqa: E402

import threading                 # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

PORT = int(os.environ.get("PORT", "8200"))
WORKERS = int(os.environ.get("FOCUS_WORKERS", "8"))
EXEC = ThreadPoolExecutor(max_workers=WORKERS)
HTTP_EXEC = ThreadPoolExecutor(max_workers=4)
JOBS: dict[str, dict] = {}

# ---------------------------------------------------------------- browser pool
# Har worker thread apna browser ek baar launch karke reuse karta hai.
# Isse per-check ~10s ka launch bach jata hai.
_TL = threading.local()


class _KeepBrowser:
    """Wrapper jiska close() shared browser ko nahi maarta."""

    def __init__(self, browser):
        self._b = browser

    def __getattr__(self, k):
        return getattr(self._b, k)

    def close(self):
        ctx = getattr(_TL, "ctx", None)
        if ctx:
            try:
                ctx.close()
            except Exception:
                pass
            _TL.ctx = None


def _thread_page(playwright, proxy=None, state=None):
    if getattr(_TL, "pw", None) is None:
        _TL.pw = sync_playwright().start()
    if getattr(_TL, "browser", None) is None:
        kw = {"headless": True, "args": ["--disable-blink-features=AutomationControlled"]}
        exe = bc._edge()
        if exe:
            kw["executable_path"] = exe
        _TL.browser = _TL.pw.chromium.launch(**kw)
    ckw = {"locale": "en-US", "user_agent": bc.UA}
    if proxy:
        ckw["proxy"] = {"server": proxy}
    if state:
        sp = state if os.path.isabs(state) else os.path.join(str(HERE), "state", state + ".json")
        if os.path.exists(sp):
            ckw["storage_state"] = sp
    _TL.ctx = _TL.browser.new_context(**ckw)
    return _KeepBrowser(_TL.browser), _TL.ctx.new_page()


bc._new_page = _thread_page
flow_check._new_page = _thread_page


class _PwCtx:
    """`with sync_playwright()` ko humare persistent instance par le jata hai."""

    def __enter__(self):
        if getattr(_TL, "pw", None) is None:
            _TL.pw = sync_playwright().start()
        return _TL.pw

    def __exit__(self, *a):
        return False


bc.sync_playwright = lambda: _PwCtx()
flow_check.sync_playwright = lambda: _PwCtx()


def _close_ctx():
    ctx = getattr(_TL, "ctx", None)
    if ctx:
        try:
            ctx.close()
        except Exception:
            pass
        _TL.ctx = None


def prewarm():
    def one():
        try:
            _thread_page(None)
            _close_ctx()
        except Exception:
            pass

    for _ in range(WORKERS):
        EXEC.submit(one)


VERIFIED = ["Facebook", "Instagram", "Microsoft", "Zoho", "Google", "Yahoo", "Apple ID",
            "Outlook / Hotmail / Live", "Netflix", "Goodreads", "Pi Network", "Spotify",
            "JioMart", "Web / Google", "Caller ID", "PayPal", "Amazon", "X", "LinkedIn",
            "Pornhub", "xHamster", "Stripchat", "ManyVids"]

CATS = {
    "Social": ["Facebook", "Instagram", "Microsoft", "Zoho", "Google", "Yahoo", "Apple ID",
               "Outlook / Hotmail / Live", "Pi Network", "Spotify", "X", "LinkedIn"],
    "Entertainment": ["Netflix", "Goodreads"],
    "Adult": ["Pornhub", "xHamster", "Stripchat", "ManyVids"],
    "Shopping": ["JioMart", "Amazon"],
    "Finance": ["PayPal"],
    "Web / Caller ID": ["Web / Google", "Caller ID"],
}

MS_MAIL = ("outlook.", "hotmail.", "live.", "msn.")


def norm(value):
    v = value.strip()
    if "@" in v:
        return "email", v.lower()
    d = re.sub(r"\D", "", v)
    if v.startswith("+"):
        return "phone", "+" + d
    if len(d) == 10:
        return "phone", "+91" + d
    return "phone", "+" + d


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


SLUG = {slug(n): n for n in VERIFIED}
def check_jiomart(value: str, proxy: str | None = None) -> dict:
    """Bina OTP: JioMart user-exists API (app token page se)."""
    _jitter()
    if "@" in value:
        q = value
    else:
        d = re.sub(r"\D", "", value)
        if d.startswith("91") and len(d) == 12:
            d = d[2:]
        if len(d) != 10:
            return {"status": "invalid", "masked": [], "detail": "10-digit mobile ya email"}
        q = "91" + d
    try:
        with _PwCtx() as p:
            b = p.chromium.launch(executable_path=bc._edge(), headless=True,
                                  args=["--disable-blink-features=AutomationControlled"])
            ctx = b.new_context(locale="en-IN", user_agent=bc.UA)
            if proxy:
                ctx.close()
                ctx = b.new_context(locale="en-IN", user_agent=bc.UA, proxy={"server": proxy})
            pg = ctx.new_page()
            pg.goto("https://www.jiomart.com/", wait_until="domcontentloaded", timeout=45000)
            pg.wait_for_timeout(2500)
            out = pg.evaluate(
                """async (q) => {
                    const d = window.APP_DATA || {};
                    if (!d.applicationID || !d.applicationToken) return {s: 0, b: 'no token'};
                    const tok = btoa(`${d.applicationID}:${d.applicationToken}`);
                    const r = await fetch('/api/service/application/user/authentication/v1.0/user-exists?q=' + encodeURIComponent(q),
                        {headers: {accept: 'application/json', Authorization: 'Bearer ' + tok}});
                    return {s: r.status, b: (await r.text()).slice(0, 300)};
                }""", q)
            b.close()
            exists = None
            try:
                payload = json.loads(out.get("b", "") or "{}")
                exists = payload.get("user_exists")
            except Exception:
                pass
            if out.get("s") == 200 and exists is True:
                return {"status": "exists", "masked": [] if "@" in value else [q],
                        "detail": "JioMart account mila"}
            if out.get("s") == 200 and exists is False:
                return {"status": "not_exists", "masked": [], "detail": "Is value par JioMart account nahi hai"}
            if out.get("s") == 400:
                return {"status": "invalid", "masked": [], "detail": "JioMart ne value reject ki"}
            return {"status": "unknown", "masked": [], "detail": f"JioMart parse nahi hua ({out.get('s')})"}
    except Exception as e:
        return {"status": "error", "masked": [], "detail": f"{type(e).__name__}: {str(e)[:90]}"}


SPECIAL = {"Facebook": bc.check_facebook,
           "Instagram": bc.check_instagram,
           "Microsoft": bc.check_microsoft,
           "Zoho": bc.check_zoho,
           "Google": bc.check_google,
           "Yahoo": bc.check_google,
           "Apple ID": lambda t, p=None: check_apple(t),
           "Outlook / Hotmail / Live": lambda t, p=None: ms_mail(t, p),
           "Web / Google": lambda t, p=None: web_check(t),
           "JioMart": lambda t, p=None: check_jiomart(t),
           "PayPal": lambda t, p=None: check_paypal(t),
           "Amazon": lambda t, p=None: check_amazon(t),
           "X": lambda t, p=None: check_x(t),
           "LinkedIn": lambda t, p=None: check_linkedin(t),
           "Pornhub": lambda t, p=None: check_pornhub(t),
           "xHamster": lambda t, p=None: check_xhamster(t),
           "Stripchat": lambda t, p=None: check_stripchat(t),
           "ManyVids": lambda t, p=None: check_manyvids(t),
           "Caller ID": lambda t, p=None: callerid.check(t)}


def ms_mail(tgt, proxy=None):
    if tgt and "@" in tgt:
        dom = tgt.split("@")[-1].lower()
        if not dom.startswith(MS_MAIL):
            return {"status": "skipped", "masked": [], "certain": True,
                    "detail": "sirf outlook/hotmail/live email ya phone"}
    return bc.check_microsoft(tgt, proxy)


def web_check(tgt):
    import websearch
    r = websearch.search(tgt)
    if r["count"]:
        return {"status": "exists", "masked": [], "certain": True,
                "detail": f'{r["count"]} web results mile', "results": r["results"]}
    return {"status": "not_exists", "masked": [], "certain": True,
            "detail": "Web par koi exact match nahi", "results": []}


_MASK_RE = re.compile(r"(\+91[\s\dâ€¢*]{5,}|[A-Za-z0-9.*â€¢]{0,8}[â€¢*]{2,}[^\s@]*@[A-Za-z0-9.-]+\.[a-z]{2,})")


def masks(text: str):
    text = re.sub(r"[\u200e\u200f\u202a-\u202e]", "", text or "")
    out = []
    for m in _MASK_RE.findall(text):
        m = re.sub(r"\s+", " ", m).strip().strip(",")
        if m and m not in out:
            out.append(m)
    return out[:5]


def _headful():
    b = None
    return b


def check_apple(value: str, proxy: str | None = None) -> dict:
    """iforgot root -> Reset Password -> masked trusted hints. 503 par fallback."""
    if not ("@" in value or re.fullmatch(r"\+?\d{10,13}", value.strip())):
        return {"status": "skipped", "masked": [], "detail": "Apple ID email ya mobile daalo"}
    last = "Apple ne jawab nahi diya (503) â€” thodi der baad"
    for _ in range(2):
        try:
            with _PwCtx() as p:
                b = p.chromium.launch(executable_path=bc._edge(), headless=True,
                                      args=["--disable-blink-features=AutomationControlled"])
                ctx = b.new_context(locale="en-US", user_agent=bc.UA)
                if proxy:
                    ctx.close()
                    ctx = b.new_context(locale="en-US", user_agent=bc.UA, proxy={"server": proxy})
                pg = ctx.new_page()
                pg.goto("https://iforgot.apple.com/", wait_until="domcontentloaded", timeout=45000)
                pg.wait_for_timeout(4000)
                try:
                    pg.get_by_text("Reset Password").first.click(timeout=10000)
                except Exception:
                    pass
                el = None
                for _i in range(6):
                    pg.wait_for_timeout(2500)
                    if "503" not in pg.inner_text("body")[:40] and \
                            pg.locator("#account_name_text_field, input[type=email], input[type=text]").count():
                        el = pg.locator("#account_name_text_field, input[type=email], input[type=text]").first
                        break
                if el is None:
                    b.close()
                    continue
                el.fill(value)
                try:
                    pg.get_by_role("button", name="Continue").first.click(timeout=6000)
                except Exception:
                    el.press("Enter")
                pg.wait_for_timeout(9000)
                txt = pg.inner_text("body")
                low = txt.lower()
                m = masks(pg.locator("body").text_content() or txt)
                b.close()
                if m or "trusted" in low or "enter the code" in low or "how to continue" in low:
                    return {"status": "exists", "masked": m, "certain": True,
                            "detail": "Apple ID mila (recovery options)"}
                if "valid apple id" in low or "couldn't find" in low or "no apple" in low or "not recognized" in low:
                    return {"status": "not_exists", "masked": [], "certain": True,
                            "detail": "Is email ka Apple ID nahi mila"}
                if "too many" in low or "try again later" in low:
                    return {"status": "rate_limited", "masked": [], "detail": "Apple ne limit diya"}
                return {"status": "unknown", "masked": m, "detail": "Apple ne clear jawab nahi diya"}
        except Exception as e:
            last = f"{type(e).__name__}: {str(e)[:70]}"
    return {"status": "unknown", "masked": [], "detail": last}


def _jitter():
    import random
    import time as _t
    _t.sleep(random.uniform(0.4, 1.6))


def check_x(value: str, proxy: str | None = None) -> dict:
    """X/Twitter password reset: email/username â†’ Confirm account step."""
    if "@" not in value and not re.fullmatch(r"[A-Za-z0-9_]{2,20}", value.strip()):
        return {"status": "skipped", "masked": [], "detail": "X par email ya username"}
    _jitter()
    try:
        with _PwCtx() as p:
            b = p.chromium.launch(executable_path=bc._edge(), headless=True,
                                  args=["--disable-blink-features=AutomationControlled"])
            ctx = b.new_context(locale="en-US", user_agent=bc.UA)
            if proxy:
                ctx.close()
                ctx = b.new_context(locale="en-US", user_agent=bc.UA, proxy={"server": proxy})
            pg = ctx.new_page()
            r = pg.goto("https://x.com/account/begin_password_reset", wait_until="domcontentloaded", timeout=45000)
            if r and r.status >= 400 and r.status != 404:
                b.close()
                return {"status": "rate_limited", "masked": [], "detail": f"X blocked ({r.status})"}
            el = pg.locator("input[name=username_or_email], input[type=text]").first
            el.wait_for(timeout=20000)
            el.fill(value)
            pg.get_by_role("button", name="Continue").first.click(timeout=8000)
            pg.wait_for_timeout(5000)
            txt = pg.inner_text("body")
            low = txt.lower()
            m = _masked_or_bullet(txt)
            tel = pg.locator("input[name=challenge_response]").count() > 0
            b.close()
            if "confirm your account" in low or tel:
                return {"status": "exists", "masked": m, "detail": "X account mila (phone confirm step)"}
            if "couldn't find" in low or "couldn't find an active" in low or "no account" in low:
                return {"status": "not_exists", "masked": [], "detail": "Is value ka X account nahi mila"}
            if "captcha" in low or "rate limit" in low or "try again" in low:
                return {"status": "rate_limited", "masked": [], "detail": "X ne limit/captcha diya"}
            return {"status": "unknown", "masked": m, "detail": "X ne clear jawab nahi diya"}
    except Exception as e:
        return {"status": "error", "masked": [], "detail": f"{type(e).__name__}: {str(e)[:90]}"}


def check_amazon(value: str, proxy: str | None = None) -> dict:
    """Amazon sign-in: email/mobile â†’ OTP/masked ya 'no account found'."""
    _jitter()
    try:
        with _PwCtx() as p:
            b = p.chromium.launch(executable_path=bc._edge(), headless=True,
                                  args=["--disable-blink-features=AutomationControlled"])
            ctx = b.new_context(locale="en-IN", user_agent=bc.UA)
            if proxy:
                ctx.close()
                ctx = b.new_context(locale="en-IN", user_agent=bc.UA, proxy={"server": proxy})
            pg = ctx.new_page()
            el = None
            for _try in range(3):
                pg.goto("https://www.amazon.in/", wait_until="domcontentloaded", timeout=45000)
                pg.wait_for_timeout(3000)
                try:
                    gate = pg.locator("button[type=submit]:has-text('Continue shopping')")
                    if gate.count():
                        gate.first.click(timeout=4000)
                        pg.wait_for_selector("#nav-link-accountList", timeout=10000)
                    elif pg.get_by_text("Continue shopping", exact=False).count():
                        pg.get_by_text("Continue shopping", exact=False).first.click(timeout=3000)
                        pg.wait_for_timeout(2500)
                    pg.locator("#nav-link-accountList").first.click(timeout=8000)
                except Exception:
                    pass
                for _i in range(10):
                    pg.wait_for_timeout(1000)
                    if pg.locator("input#ap_email, input[type=email], input[type=text]").count():
                        el = pg.locator("input#ap_email, input[type=email], input[type=text]").first
                        break
                if el:
                    break
            if el is None:
                b.close()
                return {"status": "rate_limited", "masked": [], "detail": "Amazon sign-in form nahi khula â€” dobara"}
            el.fill(value)
            try:
                pg.locator("#continue, input[type=submit], button:has-text('Continue')").first.click(timeout=8000)
            except Exception:
                el.press("Enter")
            pg.wait_for_timeout(7000)
            txt = pg.inner_text("body")
            low = txt.lower()
            try:
                errs = " ".join(pg.locator("#auth-error-message-box, .a-alert-content").all_inner_texts()).lower()
            except Exception:
                errs = ""
            m = _masked_or_bullet(txt)
            shot = ""
            b.close()
            if any(x in low or x in errs for x in ("no account found", "cannot find", "couldn't find",
                                                   "not registered", "isn't registered", "new to amazon")):
                return {"status": "not_exists", "masked": [], "detail": "Amazon: ye email/number registered nahi"}
            if m or "otp" in low or "password" in low or "verification" in low:
                return {"status": "exists", "masked": m, "detail": "Amazon account mila"}
            if "captcha" in low or "characters" in low or "robot" in low:
                return {"status": "rate_limited", "masked": [], "detail": "Amazon ne captcha diya â€” dobara"}
            return {"status": "unknown", "masked": m, "detail": "Amazon: " + re.sub(r"\s+", " ", txt)[:110]}
    except Exception as e:
        return {"status": "error", "masked": [], "detail": f"{type(e).__name__}: {str(e)[:90]}"}


def check_linkedin(value: str, proxy: str | None = None) -> dict:
    """LinkedIn request-password-reset: masked email reveal."""
    if "@" not in value:
        return {"status": "skipped", "masked": [], "detail": "LinkedIn par email"}
    _jitter()
    for _try in range(2):
        try:
            with _PwCtx() as p:
                b = p.chromium.launch(executable_path=bc._edge(), headless=True,
                                      args=["--disable-blink-features=AutomationControlled"])
                ctx = b.new_context(locale="en-US", user_agent=bc.UA)
                if proxy:
                    ctx.close()
                    ctx = b.new_context(locale="en-US", user_agent=bc.UA, proxy={"server": proxy})
                pg = ctx.new_page()
                r = pg.goto("https://www.linkedin.com/uas/request-password-reset", wait_until="domcontentloaded", timeout=45000)
                pg.wait_for_timeout(4000)
                if not pg.locator("input[type=email], input[type=text]").count():
                    b.close()
                    continue
                el = pg.locator("input[type=email], input[type=text]").first
                el.fill(value)
                el.press("Enter")
                pg.wait_for_timeout(6000)
                txt = pg.inner_text("body")
                low = txt.lower()
                m = _masked_or_bullet(txt)
                b.close()
                if m or "sent" in low or "reset" in low:
                    return {"status": "exists", "masked": m, "detail": "LinkedIn account mila (reset link)"}
                if "couldn't find" in low or "no account" in low or "not associated" in low:
                    return {"status": "not_exists", "masked": [], "detail": "Is email ka LinkedIn account nahi mila"}
                if "captcha" in low or "security" in low:
                    return {"status": "rate_limited", "masked": [], "detail": "LinkedIn ne captcha diya"}
                return {"status": "unknown", "masked": m, "detail": "LinkedIn ne clear jawab nahi diya"}
        except Exception as e:
            err = f"{type(e).__name__}: {str(e)[:80]}"
    return {"status": "rate_limited", "masked": [], "detail": "LinkedIn 999/block â€” proxy ya baad me"}


def _masked_or_bullet(text: str):
    return masks(text)[:5]


def _adult(name, url, sel, submit_sel, value, proxy=None):
    """Adult sites: zyadatar generic 'mail bhej diya' dete hain — honest status."""
    _jitter()
    args = ["--disable-blink-features=AutomationControlled",
            "--enable-features=DnsOverHttps",
            "--dns-over-https-templates=https://cloudflare-dns.com/dns-query"]
    out = {"status": "unknown", "masked": [], "detail": f"{name}: clear jawab nahi"}
    for _try in range(2):
        try:
            with _PwCtx() as p:
                b = p.chromium.launch(executable_path=bc._edge(), headless=True, args=args)
                ctx = b.new_context(locale="en-US", user_agent=bc.UA)
                if proxy:
                    ctx.close()
                    ctx = b.new_context(locale="en-US", user_agent=bc.UA, proxy={"server": proxy})
                pg = ctx.new_page()
                r = pg.goto(url, wait_until="domcontentloaded", timeout=45000)
                if r and r.status >= 400:
                    b.close()
                    out = {"status": "rate_limited", "masked": [], "detail": f"{name}: page blocked ({r.status})"}
                    continue
                el = pg.locator(sel).first
                el.wait_for(timeout=20000)
                el.fill(value)
                try:
                    pg.locator(submit_sel).first.click(timeout=6000)
                except Exception:
                    el.press("Enter")
                pg.wait_for_timeout(7000)
                txt = pg.inner_text("body")
                low = txt.lower()
                m = masks(txt)
                b.close()
                if "captcha" in low or "turnstile" in low or "verification" in low:
                    out = {"status": "rate_limited", "masked": m, "detail": f"{name}: captcha — dobara ya proxy"}
                    continue
                if "not found" in low or "not registered" in low or "no account" in low or "isn't registered" in low:
                    return {"status": "not_exists", "masked": [], "detail": f"{name}: ye email registered nahi"}
                if "already" in low or "taken" in low or "in use" in low:
                    return {"status": "exists", "masked": m, "detail": f"{name}: account maujood"}
                if "will be sent" in low or "if an account" in low or "reset" in low or "restore" in low:
                    return {"status": "unknown", "masked": m,
                            "detail": f"{name}: generic — email registered ho to reset mail jayega"}
                out = {"status": "unknown", "masked": m, "detail": f"{name}: clear jawab nahi"}
        except Exception as e:
            out = {"status": "error", "masked": [], "detail": f"{name}: {type(e).__name__}: {str(e)[:80]}"}
    return out


def check_pornhub(value, proxy=None):
    return _adult("Pornhub", "https://www.pornhub.org/front/lost_password",
                  "input[name=email]", "button[type=submit], input[type=submit]", value, proxy)


def check_xhamster(value, proxy=None):
    return _adult("xHamster", "https://xhamster.com/password-recovery",
                  "input[name=email]", "button[type=submit]", value, proxy)


def check_stripchat(value, proxy=None):
    return _adult("Stripchat", "https://stripchat.com/forgot-password",
                  "#forgot_password_login_or_email", "button[type=submit]", value, proxy)


def check_manyvids(value, proxy=None):
    return _adult("ManyVids", "https://www.manyvids.com/forgot-password",
                  "input[type=text]", "button:has-text('SUBMIT')", value, proxy)


def check_paypal(value: str, proxy: str | None = None) -> dict:
    """Password-recovery flow: masked phone/email reveal."""
    if "@" not in value and not value.strip().startswith("+"):
        return {"status": "invalid", "masked": [], "detail": "email ya +91 number daalo"}
    try:
        with _PwCtx() as p:
            b = p.chromium.launch(executable_path=bc._edge(), headless=True,
                                  args=["--disable-blink-features=AutomationControlled"])
            ctx = b.new_context(locale="en-IN", user_agent=bc.UA)
            if proxy:
                ctx.close()
                ctx = b.new_context(locale="en-IN", user_agent=bc.UA, proxy={"server": proxy})
            pg = ctx.new_page()
            pg.goto("https://www.paypal.com/in/signin", wait_until="domcontentloaded", timeout=60000)
            pg.wait_for_timeout(5000)
            el = pg.locator("input[type=email], input#email, input[name=login_email]").first
            el.wait_for(timeout=20000)
            el.fill(value)
            pg.get_by_role("button", name="Next").first.click(timeout=8000)
            pg.wait_for_timeout(4500)
            first_txt = pg.inner_text("body")
            first_low = first_txt.lower()
            base_exists = pg.locator("input[type=password]").count() > 0
            if "check your info" in first_low:
                b.close()
                return {"status": "not_exists", "masked": [], "certain": True,
                        "detail": "PayPal: ye email/number registered nahi"}
            if "haven't confirmed your mobile" in first_low or "haven’t confirmed your mobile" in first_low:
                b.close()
                return {"status": "not_exists", "masked": [], "certain": True,
                        "detail": "PayPal: ye mobile registered nahi"}
            if "@" not in value:
                exists = pg.locator("input[type=password]").count() > 0
                b.close()
                return ({"status": "exists", "masked": [], "certain": True,
                         "detail": "PayPal account mila (mobile, password step)"} if exists else
                        {"status": "not_exists", "masked": [], "certain": True,
                         "detail": "PayPal: ye mobile registered nahi"})
            pg.get_by_role("link", name="Forgotten password?").first.click(timeout=8000)
            for _i in range(25):
                pg.wait_for_timeout(1000)
                btxt = pg.inner_text("body").lower()
                if ("how to continue" in btxt or "check your info" in btxt
                        or "before resetting" in btxt or pg.locator("input[type=email]").count()):
                    break
            # phone daala ho to recovery page phir email/username maangta hai — dobara daalo
            try:
                again = pg.locator("input[type=email], input#email")
                if again.count():
                    again.first.fill(value)
                    pg.get_by_role("button", name="Next").first.click(timeout=6000)
                    pg.wait_for_timeout(7000)
            except Exception:
                pass
            txt = pg.inner_text("body")
            low = txt.lower()
            m = masks(pg.locator("body").text_content() or txt)
            b.close()
            if "check your info" in low:
                return {"status": "not_exists", "masked": [], "certain": True,
                        "detail": "PayPal: ye email/number registered nahi"}
            if m or "how to continue" in low or "before resetting" in low:
                return {"status": "exists", "masked": m, "certain": True,
                        "detail": "PayPal account mila (masked recovery options)"}
            if "security challenge" in low or "captcha" in low:
                return {"status": "rate_limited", "masked": [], "detail": "PayPal ne captcha diya â€” dobara"}
            if base_exists:
                return {"status": "exists", "masked": m, "certain": True,
                        "detail": "PayPal account mila (password step)"}
            return {"status": "not_exists", "masked": [], "certain": True,
                    "detail": "PayPal: ye email/number registered nahi"}
    except Exception as e:
        return {"status": "error", "masked": [], "detail": f"{type(e).__name__}: {str(e)[:90]}"}



def run_one(name: str, tgt: str, itype: str, proxy: str | None) -> dict:
    """Ek platform. Same semantics jo purane engine me the."""
    try:
        if name in SPECIAL:
            r = SPECIAL[name](tgt, proxy)
            r = dict(r)
            r["certain"] = True
        elif name == "Tinder":
            r = social_check.check_tinder(social_check.Session(proxy),
                                          tgt if itype == "phone" else tgt).to_dict()
            r["certain"] = False
        else:
            out = flow_check.run(tgt, [name], itype, proxy)
            r = out[0] if out else {"status": "error", "masked": [], "detail": "target nahi mila"}
    except Exception as e:
        r = {"status": "error", "masked": [], "detail": f"{type(e).__name__}: {str(e)[:100]}"}
    finally:
        _close_ctx()
    if name in ("Facebook", "Instagram", "Microsoft", "Google", "Yahoo", "Apple ID", "JioMart"):
        r["certain"] = True
    return r


def worker(job_id: str, name: str, proxy: str | None):
    job = JOBS.get(job_id)
    if not job:
        return
    t0 = time.time()
    r = run_one(name, job["target"], job["itype"], proxy)
    r.update({"platform": name, "at": time.strftime("%H:%M:%S"),
              "ms": int((time.time() - t0) * 1000)})
    job["results"][name] = r
    if len(job["results"]) >= len(job["names"]):
        job["status"] = "done"
        job["finished"] = time.time()


def start_job(value: str, names: list[str], proxy: str | None, single: str | None = None):
    itype, tgt = norm(value)
    jid = uuid.uuid4().hex[:12]
    job = {"id": jid, "value": value, "target": tgt, "itype": itype,
           "names": names, "started": time.time(), "status": "running",
           "results": {}, "proxy": bool(proxy)}
    JOBS[jid] = job
    for n in names:
        pool = HTTP_EXEC if n in ("Caller ID", "Web / Google") else EXEC
        pool.submit(worker, jid, n, proxy)
    return job


def view(job):
    pending = [n for n in job["names"] if n not in job["results"]]
    found = [n for n, r in job["results"].items() if r.get("status") == "exists"]
    return {"job": job["id"], "value": job["value"], "status": job["status"],
            "done": len(job["results"]), "total": len(job["names"]),
            "pending": pending, "found": found,
            "elapsed": round(time.time() - job["started"], 1), "results": job["results"]}


# ---------------------------------------------------------------- Truecaller bulk
def bulk_truecaller(numbers):
    import concurrent.futures

    def one(n):
        num = re.sub(r"\D", "", n)
        if len(num) < 10:
            return {"number": n, "status": "invalid"}
        num = num[-10:]
        txt = callerid._ipr(f"https://www.truecaller.com/who-called-me/91{num}").lower()
        if not txt:
            return {"number": "+91" + num, "status": "unknown"}
        if "name found" in txt and "no name found" not in txt:
            return {"number": "+91" + num, "status": "exists", "detail": "Truecaller: naam maujood"}
        if "no name found" in txt:
            return {"number": "+91" + num, "status": "not_exists"}
        return {"number": "+91" + num, "status": "unknown"}

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        return list(ex.map(one, numbers))


PAGE = r"""<!DOCTYPE html><html lang="hi"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Focus check</title><link rel="icon" href="data:,">
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:'Segoe UI',Arial;background:#0b1220;color:#e2e8f0;padding:20px}
.w{max-width:960px;margin:0 auto}h1{color:#38bdf8;font-size:20px}.sub{color:#94a3b8;font-size:12px;margin:2px 0 14px}
.r{display:flex;gap:9px}input{flex:1;padding:13px;border-radius:9px;border:1px solid #475569;background:#0f172a;color:#e2e8f0;font-size:16px}
button{background:#0ea5e9;color:#fff;border:0;padding:13px 20px;border-radius:9px;font-weight:700;cursor:pointer}
button:disabled{background:#475569;cursor:wait}
.cat{margin:16px 0 7px;color:#7dd3fc;font-size:11px;text-transform:uppercase;letter-spacing:1px}
.g{display:grid;grid-template-columns:repeat(auto-fit,minmax(205px,1fr));gap:9px}
.c{background:#111c30;border:1px solid #24324a;border-radius:10px;padding:11px}
.c h3{font-size:13px;margin-bottom:6px;display:flex;justify-content:space-between;align-items:center;gap:6px}
.d{color:#94a3b8;font-size:11.5px;word-break:break-word}
.b{padding:2px 8px;border-radius:999px;font-size:10.5px;font-weight:700;white-space:nowrap}
.yes{background:#14532d;color:#86efac}.no{background:#7f1d1d;color:#fca5a5}
.chk{background:#713f12;color:#fde047}.err{background:#4c1d95;color:#c4b5fd}.skip{background:#334155;color:#94a3b8}
.pend{background:#1e293b;color:#93c5fd}
.mask{color:#fca5a5;font-family:monospace;font-size:11.5px;margin-top:4px}
.spin{width:11px;height:11px;border:2px solid #334155;border-top-color:#38bdf8;border-radius:50%;display:inline-block;animation:s .7s linear infinite}
@keyframes s{to{transform:rotate(360deg)}}
pre{background:#0f172a;border:1px solid #24324a;border-radius:9px;padding:11px;font-size:11.5px;color:#a7f3d0;max-height:320px;overflow:auto;margin-top:8px;white-space:pre-wrap;word-break:break-word}
.mu{color:#64748b;font-size:12px;margin:14px 0 6px}
#bar{height:3px;background:#16202f;border-radius:3px;overflow:hidden;margin:10px 0;display:none}
#bar.on{display:block}#bar i{display:block;height:100%;width:0;background:#0ea5e9;transition:width .4s}
</style></head><body><div class="w">
<h1>Focus check â€” live</h1>
<div class="sub">Number (+91...) ya email. Sab platforms alag-alag endpoint par, parallel. Result aate hi dikhega, baaki pending.</div>
<div class="r"><input id="v" placeholder="+919876543210  ya  user@gmail.com" autofocus><button id="go">Check all</button></div>
<input id="px" placeholder="optional proxy http://host:port (ek)" style="width:100%;margin-top:8px">
<div id="bar"><i></i></div>
<div class="mu" id="sum">idle</div>
<div id="out"></div>
<div class="mu">JSON (live)</div><pre id="j">{ }</pre>
<div class="r" style="margin-top:8px"><button id="dl" disabled>Download JSON</button></div>
<div class="mu">Bulk Truecaller (max 500 Â· 1 credit each)</div>
<textarea id="bn" placeholder="ek line me ek number, ya comma" style="width:100%;height:80px;background:#0f172a;color:#e2e8f0;border:1px solid #475569;border-radius:8px;padding:8px"></textarea>
<button id="bg" style="margin-top:8px">Bulk check</button>
<div id="bout" style="margin-top:9px;font-size:12.5px"></div>
</div><script>
const CATS = __CATS__;
const SLUG = __SLUG__;
const RSLUG = Object.fromEntries(Object.entries(SLUG).map(([s,n])=>[n,s]));
const B={exists:['yes','EXISTS'],not_exists:['no','NOT FOUND'],unknown:['chk','UNKNOWN'],rate_limited:['err','LIMIT'],error:['err','ERROR'],skipped:['skip','SKIPPED'],invalid:['err','INVALID'],pending:['pend','PENDING']};
let job=null,timer=null,cards={};
const E=(t,c,x)=>{const e=document.createElement(t);if(c)e.className=c;if(x!==undefined)e.textContent=x;return e};
function build(){const out=document.getElementById('out');out.innerHTML='';cards={};
 for(const cat in CATS){out.append(E('div','cat',cat));const g=E('div','g');
  for(const name of CATS[cat]){const c=E('div','c');c.id='c-'+name;const h=E('h3');
   const nm=E('span','',name);const st=E('span','b pend','PENDING');nm.style.cursor='pointer';nm.title='sirf ye platform dobara check';nm.onclick=()=>runOne(name);h.append(nm,st);
   c.append(h,E('div','d','â€”'));g.append(c);cards[name]=c}
  out.append(g)}}
function paint(name,r){const c=cards[name];if(!c)return;const d=c.querySelector('.d');const st=c.querySelector('.b');
 d.innerHTML='';if(!r){st.className='b pend';st.textContent='PENDING';d.textContent='â€”';return}
 const [cls,txt]=B[r.status]||['skip',r.status];st.className='b '+cls;st.textContent=txt;
 if(r.detail)d.append(E('div','',r.detail));if(r.masked&&r.masked.length)d.append(E('div','mask','masked: '+r.masked.join(', ')));
 if(r.results&&r.results.length){for(const x of r.results.slice(0,4)){const a=E('a','','â†— '+(x.title||'link'));a.href=x.url;a.target='_blank';a.style.color='#7dd3fc';a.style.display='block';d.append(a)}}
 if(r.certain===false&&r.status==='exists')d.append(E('div','','(generic â€” pakka nahi)'))}
async function go(){const v=document.getElementById('v').value.trim();if(!v)return;
 const b=document.getElementById('go');b.disabled=true;b.textContent='Checking...';
 document.getElementById('dl').disabled=true;document.getElementById('bar').classList.add('on');
 build();for(const n in cards)paint(n,{status:'pending',detail:'chal rahaâ€¦'});
 try{const r=await fetch('/api/check',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({value:v,proxy:document.getElementById('px').value.trim()})});
  const x=await r.json();if(!r.ok)throw new Error(x.error||'fail');job=x.job;if(timer)clearInterval(timer);timer=setInterval(poll,600);await poll()}
 catch(e){document.getElementById('sum').textContent='ERR '+e}finally{b.disabled=false;b.textContent='Check all'}}
async function poll(){if(!job)return;const r=await fetch('/api/job/'+job);if(!r.ok)return;const x=await r.json(); for(const n in x.results)paint(n,x.results[n]);
 for(const n of x.pending)paint(n,{status:'pending',detail:'chal rahaâ€¦'});
 const pct=Math.max(4,x.done/Math.max(x.total,1)*100);document.getElementById('bar').firstChild.style.width=pct+'%';
 document.getElementById('sum').textContent=`${x.value} Â· ${x.done}/${x.total} done Â· found ${x.found.length} Â· ${x.elapsed}s`;
 document.getElementById('j').textContent=JSON.stringify({value:x.value,status:x.status,found:x.found,pending:x.pending,results:x.results},null,1);
 if(x.status==='done'){clearInterval(timer);timer=null;document.getElementById('dl').disabled=false;
  document.getElementById('dl').onclick=()=>location='/api/job/'+job+'/json';document.getElementById('bar').classList.remove('on')}}
async function runOne(name){const v=document.getElementById('v').value.trim();if(!v)return;
 paint(name,{status:'pending',detail:'chal rahaâ€¦'});
 try{const r=await fetch('/api/check/'+RSLUG[name],{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({value:v,proxy:document.getElementById('px').value.trim()})});
  paint(name,await r.json())}catch(e){paint(name,{status:'error',detail:String(e)})}}
document.getElementById('go').onclick=go;
document.getElementById('v').onkeydown=e=>{if(e.key==='Enter')go()};
document.getElementById('bg').onclick=async()=>{const bv=document.getElementById('bn').value.trim(),bo=document.getElementById('bout');
 if(!bv){bo.textContent='numbers daalo';return}bo.textContent='bulk chal raha...';
 try{const r=await fetch('/bulk',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({numbers:bv})});
  const j=await r.json();const d=(j.results||[]).filter(x=>x.status==='exists');
  bo.innerHTML=`<b>checked ${j.count} | found ${d.length}</b><br>`+d.map(x=>'âœ… '+x.number).join('<br>')+`<details><summary>JSON</summary><pre>${JSON.stringify(j.results,null,2)}</pre></details>`}
 catch(e){bo.textContent='ERR '+e}};
build();
</script></body></html>"""

PAGE = PAGE.replace("__CATS__", json.dumps(CATS)).replace("__SLUG__", json.dumps(SLUG))


class H(BaseHTTPRequestHandler):
    def _j(self, code, obj, extra=None):
        b = json.dumps(obj, ensure_ascii=False).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(b)
        except (ConnectionAbortedError, BrokenPipeError):
            pass

    def _html(self, text):
        b = text.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass

    def do_GET(self):
        p = self.path.split("?")[0]
        if p in ("/", "/index.html"):
            return self._html(PAGE)
        if p == "/api/health":
            return self._j(200, {"ok": True, "port": PORT, "workers": WORKERS})
        if p == "/api/targets":
            return self._j(200, {"verified": VERIFIED, "cats": CATS, "slugs": SLUG})
        if p.startswith("/api/job/"):
            tail = p[len("/api/job/"):].split("/")
            job = JOBS.get(tail[0])
            if not job:
                return self._j(404, {"error": "job nahi mila"})
            if len(tail) > 1 and tail[1] == "json":
                doc = {"value": job["value"], "status": job["status"], "started": job["started"],
                       "finished": job.get("finished"), "found": [n for n, r in job["results"].items() if r.get("status") == "exists"],
                       "pending": [n for n in job["names"] if n not in job["results"]],
                       "results": job["results"]}
                return self._j(200, doc, {"Content-Disposition": f'attachment; filename="focus-{job["id"]}.json"'})
            return self._j(200, view(job))
        return self._j(404, {"error": "no"})

    def do_POST(self):
        p = self.path.split("?")[0]
        try:
            n = int(self.headers.get("Content-Length") or 0)
            d = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._j(400, {"error": "bad json"})

        if p == "/bulk":
            nums = [x for x in re.split(r"[\s,;]+", str(d.get("numbers", ""))) if x][:500]
            return self._j(200, {"count": len(nums), "results": bulk_truecaller(nums)})

        if p.startswith("/api/check/"):
            key = p[len("/api/check/"):]
            name = SLUG.get(key)
            if not name:
                return self._j(404, {"error": "platform nahi mila"})
            v = str(d.get("value", ""))
            if not v.strip():
                return self._j(400, {"error": "value daalo"})
            itype, tgt = norm(v)
            r = run_one(name, tgt, itype, d.get("proxy") or None)
            r["platform"] = name
            return self._j(200, r)

        if p == "/api/check":
            v = str(d.get("value", "")).strip()
            if not v:
                return self._j(400, {"error": "number ya email daalo"})
            job = start_job(v, list(VERIFIED), d.get("proxy") or None)
            return self._j(200, {"job": job["id"], "total": len(VERIFIED)})

        return self._j(404, {"error": "no"})


if __name__ == "__main__":
    prewarm()
    print(f"focus (fast) -> http://127.0.0.1:{PORT}")
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
