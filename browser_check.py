"""
browser_check.py
----------------
Headless Edge (Playwright) se Facebook / Instagram ka account-recovery check.
Yahi sabse reliable hai kyunki ye asli browser fingerprint use karta hai.

Public API:
    check_facebook(value) -> dict
    check_instagram(value) -> dict
dict: {"status": exists|not_exists|unknown|rate_limited|error, "masked": [...], "detail": "..."}
"""

import re

try:
    from playwright.sync_api import sync_playwright
    HAVE = True
except Exception:
    sync_playwright = None
    HAVE = False

EDGE_PATHS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

_EMAIL_MASK = re.compile(r"[A-Za-z0-9.*]{0,6}\*+[^\s@]*@[^\s]+")
_PHONE_MASK = re.compile(r"\+[*\d][*\d]{5,}")
_FULL_PHONE = re.compile(r"\+\d{8,15}")


def _masked(text):
    out = []
    for m in _EMAIL_MASK.findall(text) + _PHONE_MASK.findall(text):
        if m not in out:
            out.append(m)
    return out[:5]


def _edge():
    import os
    for p in EDGE_PATHS:
        if os.path.exists(p):
            return p
    return None


def _new_page(playwright, proxy=None, state=None):
    exe = _edge()
    kw = {"executable_path": exe, "headless": True,
          "args": ["--disable-blink-features=AutomationControlled"]}
    if proxy:
        kw["proxy"] = {"server": proxy}
    browser = playwright.chromium.launch(**kw)
    ckw = {"locale": "en-US", "user_agent": UA}
    if state:
        import os
        sp = state if os.path.isabs(state) else os.path.join(os.path.dirname(os.path.abspath(__file__)), "state", state + ".json")
        if os.path.exists(sp):
            ckw["storage_state"] = sp
    ctx = browser.new_context(**ckw)
    ctx.add_init_script("""
        Object.defineProperty(navigator,'webdriver',{get:()=>undefined});
        Object.defineProperty(navigator,'languages',{get:()=>['en-US','en']});
        Object.defineProperty(navigator,'plugins',{get:()=>[1,2,3,4,5]});
        window.chrome = window.chrome || { runtime: {} };
    """)
    return browser, ctx.new_page()


def _result(status, text="", detail="", url=""):
    return {"status": status, "masked": _masked(text), "detail": detail, "url": url}


def check_facebook(value, proxy=None):
    if not HAVE:
        return {"status": "error", "masked": [], "detail": "playwright install nahi hai"}
    urls = ("https://www.facebook.com/login/identify?ctx=recover",
            "https://www.facebook.com/login/identify")
    last = {"status": "unknown", "masked": [], "detail": "Result parse nahi hua"}
    for attempt, url in enumerate(urls):
        try:
            with sync_playwright() as p:
                b, pg = _new_page(p, proxy)
                pg.goto(url, wait_until="domcontentloaded", timeout=45000)
                inp = pg.locator("input[type=text]").first
                inp.wait_for(timeout=25000)
                inp.fill(value)
                try:
                    pg.get_by_role("button", name="Continue").click(timeout=6000)
                except Exception:
                    inp.press("Enter")
                txt = ""
                cur = pg.url
                for _ in range(14):
                    pg.wait_for_timeout(1000)
                    cur = pg.url
                    txt = pg.inner_text("body")
                    low = txt.lower()
                    if "recover/initiate" in cur or "checkpoint" in cur:
                        break
                    if _masked(txt):
                        break
                    if "no account found" in low or "no search results" in low or "couldn't find" in low:
                        break
                low = txt.lower()
                m = _masked(txt)
                if "recover/initiate" in cur:
                    return _result("exists", txt, "Account mila (recovery page)", cur)
                if m:
                    return _result("exists", txt, "Account hints mile", cur)
                if "no account found" in low or "no search results" in low or "couldn't find" in low:
                    return _result("not_exists", txt, "Is value ka account nahi mila", cur)
                if "checkpoint" in cur or "temporarily blocked" in low or "confirm your identity" in low:
                    last = _result("rate_limited", txt, "Facebook checkpoint — thodi der baad", cur)
                    continue
                if "invalid" in low or "enter a valid" in low:
                    return _result("invalid", txt, "Facebook ne value reject ki", cur)
                last = _result("unknown", txt, "Result parse nahi hua", cur)
        except Exception as e:
            last = {"status": "error", "masked": [], "detail": f"{type(e).__name__}: {str(e)[:90]}"}
    return last


def check_apple(value, proxy=None):
    if not HAVE:
        return {"status": "error", "masked": [], "detail": "playwright install nahi hai"}
    URL = "https://iforgot.apple.com/password/verify/appleid"
    try:
        with sync_playwright() as p:
            b, pg = _new_page(p, proxy)
            el = None
            for _ in range(2):
                try:
                    pg.goto(URL, wait_until="domcontentloaded", timeout=45000)
                    el = pg.locator("input[type=text]:visible").first
                    el.wait_for(timeout=20000)
                    break
                except Exception:
                    el = None
                    continue
            if el is None:
                b.close()
                return {"status": "unknown", "masked": [],
                        "detail": "Apple challenge pass nahi hua — dobara/proxy se try karo"}
            el.fill(value)
            pg.keyboard.press("Enter")
            pg.wait_for_timeout(7000)
            txt = pg.inner_text("body")
            low = txt.lower().replace("\u2019", "'")
            if ("doesn't exist" in low or "couldn't find" in low or "not found" in low
                    or "incorrect" in low or "not a valid" in low or "did not match" in low):
                return _result("not_exists", txt, "Apple ID nahi mila", pg.url)
            if ("password" in low or "verification code" in low or "enter the code" in low
                    or "trusted" in low or pg.locator("input[type=password]").count()):
                return _result("exists", txt, "Apple ID mila (password/2FA step)", pg.url)
            return _result("unknown", txt, "Result parse nahi hua", pg.url)
    except Exception:
        return {"status": "unknown", "masked": [],
                "detail": "Apple page load nahi hua (yahan blocked) — apne net/proxy se try karo"}


def check_google(value, proxy=None):
    if not HAVE:
        return {"status": "error", "masked": [], "detail": "playwright install nahi hai"}
    last = {"status": "unknown", "masked": [], "detail": "Result parse nahi hua"}
    for _try in range(2):
        try:
            with sync_playwright() as p:
                b, pg = _new_page(p, proxy)
                pg.goto("https://accounts.google.com/signin", wait_until="domcontentloaded", timeout=45000)
                el = pg.locator("input[type=email], input[name=identifier], input[type=text]").first
                el.wait_for(timeout=20000)
                el.fill(value)
                pg.keyboard.press("Enter")
                # challenge/pwd ya error ka intezaar (max 12s)
                for _i in range(12):
                    pg.wait_for_timeout(1000)
                    if "challenge" in pg.url or pg.locator("input[type=password]").count():
                        break
                    low0 = pg.inner_text("body").lower()
                    if "couldn't find" in low0:
                        break
                txt = pg.inner_text("body")
                low = txt.lower().replace("\u2019", "'").replace("\u2018", "'")
                m = _masked(txt)
                if "couldn't find this account" in low or "couldn't find your google account" in low or "couldn't find" in low:
                    return _result("not_exists", txt, "Account nahi mila", pg.url)
                if ("challenge/pwd" in pg.url or "enter your password" in low or "show password" in low
                        or pg.locator("input[type=password]").count()):
                    r = _result("exists", txt, "Account mila (password step)", pg.url)
                    if m:
                        r["masked"] = m
                    return r
                if m:
                    return _result("exists", txt, "Account hints mile", pg.url)
                if "captcha" in low or "unusual traffic" in low or "try again" in low:
                    last = _result("rate_limited", txt, "Google ne captcha/limit diya", pg.url)
                    continue
                last = _result("unknown", txt, "Result parse nahi hua", pg.url)
        except Exception as e:
            last = {"status": "error", "masked": [], "detail": f"{type(e).__name__}: {str(e)[:80]}"}
    return last


def check_zoho(value, proxy=None):
    if not HAVE:
        return {"status": "error", "masked": [], "detail": "playwright install nahi hai"}
    try:
        with sync_playwright() as p:
            b, pg = _new_page(p, proxy)
            pg.goto("https://accounts.zoho.com/signin", wait_until="domcontentloaded", timeout=45000)
            el = pg.locator("input[name=LOGIN_ID], input[type=email], input[type=text]").first
            el.wait_for(timeout=20000)
            el.fill(value)
            pg.keyboard.press("Enter")
            pg.wait_for_timeout(5000)
            txt = pg.inner_text("body")
            low = txt.lower()
            if "cannot be found" in low or "account cannot be found" in low or "doesn't exist" in low:
                return _result("not_exists", txt, "Zoho account nahi mila", pg.url)
            if pg.locator("input[type=password]").count() or "password" in low:
                return _result("exists", txt, "Zoho account mila (password step)", pg.url)
            return _result("unknown", txt, "Result parse nahi hua", pg.url)
    except Exception as e:
        return {"status": "error", "masked": [], "detail": f"{type(e).__name__}: {str(e)[:80]}"}


def check_microsoft(value, proxy=None):
    if not HAVE:
        return {"status": "error", "masked": [], "detail": "playwright install nahi hai"}
    try:
        with sync_playwright() as p:
            b, pg = _new_page(p, proxy)
            pg.goto("https://login.live.com/", wait_until="domcontentloaded", timeout=45000)
            el = pg.locator("input[type=email], input[name=loginfmt], input[type=text]").first
            el.wait_for(timeout=20000)
            el.fill(value)
            pg.keyboard.press("Enter")
            pg.wait_for_timeout(5000)
            txt = pg.inner_text("body")
            low = txt.lower()
            if "couldn't find a microsoft account" in low or "couldn't find" in low or "doesn't exist" in low:
                return _result("not_exists", txt, "Is value ka Microsoft account nahi mila", pg.url)
            m = _masked(txt)
            if m or "verify your email" in low or "we'll send a code" in low:
                return _result("exists", txt, "Account connected (masked email mila)", pg.url)
            if pg.locator("input[type=password]").count() or "enter password" in low:
                return _result("exists", txt, "Microsoft account mila (password step)", pg.url)
            if "sign in to your account" in low or "stay signed in" in low:
                return _result("exists", txt, "Microsoft account mila", pg.url)
            return _result("unknown", txt, "Result parse nahi hua", pg.url)
    except Exception as e:
        return {"status": "error", "masked": [], "detail": f"{type(e).__name__}: {str(e)[:80]}"}


def check_instagram(value, proxy=None):
    if not HAVE:
        return {"status": "error", "masked": [], "detail": "playwright install nahi hai"}
    try:
        with sync_playwright() as p:
            b, pg = _new_page(p, proxy)
            pg.goto("https://www.instagram.com/accounts/password/reset/",
                    wait_until="domcontentloaded", timeout=45000)
            inp = pg.locator("input[type=text]").first
            inp.wait_for(timeout=25000)
            inp.fill(value)
            try:
                pg.get_by_role("button", name="Continue").click(timeout=8000)
            except Exception:
                pg.keyboard.press("Enter")
            pg.wait_for_timeout(5000)
            txt = pg.inner_text("body")
            url = pg.url
            low = txt.lower()
            m = _masked(txt)
            if m:
                return _result("exists", txt, "Instagram account hints mile", url)
            if "something went wrong" in low:
                return _result("rate_limited", txt, "Instagram ne error diya (IP limit) — proxy/baad me", url)
            if "no users found" in low or "couldn't find" in low or "no account" in low:
                return _result("not_exists", txt, "Is value ka account nahi mila", url)
            if "enter the code" in low or "sent" in low or "confirm" in low:
                return _result("exists", txt, "Reset code page aaya", url)
            return _result("unknown", txt, "Result parse nahi hua", url)
    except Exception as e:
        return {"status": "error", "masked": [], "detail": f"{type(e).__name__}: {str(e)[:90]}"}
