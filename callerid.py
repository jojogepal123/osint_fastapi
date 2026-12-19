"""
callerid.py
-----------
Caller-ID aggregate (number ke liye). Kaam:
 - Truecaller: "Name found" flag (naam sign-in ke bina lock hota hai)
 - Tellows: carrier + score
 - Websearch caller-sites (truecaller/tellows/telspy/...) hits
 - jahan snippets me naam mile, unhe nikaalo (best-effort)

Koi login/OTP nahi.
"""

import json
import os
import re
import urllib.request

import websearch

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"}
_HERE = os.path.dirname(os.path.abspath(__file__))


def _state(name):
    p = os.path.join(_HERE, "state", name + ".json")
    return p if os.path.exists(p) else None


def _get(url):
    px = os.environ.get("RESI_PROXY") or os.environ.get("FINCHECK_PROXY")
    handlers = []
    if px:
        handlers.append(urllib.request.ProxyHandler({"http": px, "https": px}))
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(urllib.request.Request(url, headers=UA), timeout=20) as r:
            return r.read().decode("utf-8", "replace")
    except Exception:
        return ""


IPR_TOKEN = "6f2f56afc765fc943f6078ccd54d1c962dae8a845f06730300e6284cab3f"


def _ipr(url):
    try:
        req = urllib.request.Request("https://scrape.iproyal.com/v1/scrape",
            data=json.dumps({"source": "universal", "url": url, "markdown": True, "main_content_only": True}).encode(),
            headers={"Authorization": "Bearer " + IPR_TOKEN, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=100) as r:
            d = json.loads(r.read().decode())
        return d["results"][0]["content"] or ""
    except Exception:
        return ""


def _browser_text(url, state):
    try:
        from playwright.sync_api import sync_playwright
        import browser_check as bc
    except Exception:
        return ""
    try:
        with sync_playwright() as p:
            b, pg = bc._new_page(p, os.environ.get("RESI_PROXY"), state)
            pg.goto(url, wait_until="domcontentloaded", timeout=40000)
            pg.wait_for_timeout(4500)
            txt = pg.inner_text("body")
            b.close()
        return txt
    except Exception:
        return ""


def _strip(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


STOP = set("the and for from this that with your call calls called number phone india spam unknown truecaller "
           "tellows score contact admin marketing design all bookings built search home login sign free report "
           "comments review reviews more details view data lookup reverse result results about privacy terms "
           "mobile landline carrier airtel jio vodafone idea vi bsnl mtnl network operator name names "
           "continue post email website send cancel submit already receive code enter next back done".split())


def _names_from(texts):
    out, seen = [], set()
    for t in texts:
        for m in re.findall(r"\b([A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,}){0,2})\b", t):
            k = m.lower()
            words = [w for w in k.split() if w not in STOP and len(w) >= 3]
            if not words or len(words) > 2 or len(m) > 28:
                continue
            if k in STOP or k in seen:
                continue
            seen.add(k)
            out.append(m)
    return out[:8]


def check(number_cc, proxy=None):
    num = re.sub(r"\D", "", number_cc)
    res = {"platform": "Caller ID", "masked": [], "certain": True,
           "names": [], "sources": [], "results": []}

    tstate = _state("truecaller")
    tc = _browser_text(f"https://www.truecaller.com/who-called-me/{num}", "truecaller") if tstate else _get(f"https://www.truecaller.com/who-called-me/{num}")
    tc_low = tc.lower()
    name_found = "name found" in tc_low
    tc_name = ""
    if tstate and tc:
        for m in re.findall(r"^([A-Z][A-Za-z .'\-]{2,40})$", tc, re.M):
            if m.lower() not in STOP and not m.lower().startswith(("caller", "truecaller")):
                tc_name = m.strip()
                break
        if tc_name:
            name_found = True
    if "no name found" in tc_low or "wasn't found" in tc_low:
        name_found = False
    if tc:
        res["sources"].append("Truecaller")
        res["results"].append({"title": "Truecaller", "url": f"https://www.truecaller.com/who-called-me/{num}"})

    tl = _strip(_get(f"https://www.tellows.in/num/%2B{num}"))
    if tl:
        res["sources"].append("Tellows")
        res["results"].append({"title": "Tellows", "url": f"https://www.tellows.in/num/%2B{num}"})
        sc = re.search(r"score:\s*([\d.]+)", tl, re.I)
        if sc:
            res["sources"].append(f"Tellows score {sc.group(1)}")
        car = re.search(r"Who calls from \d+\s+([A-Za-z &]+?)\s*\?", tl)
        if car:
            res["sources"].append(car.group(1).strip())

    sstate = _state("syncme")
    sm = _browser_text(f"https://sync.me/search/?number=%2B{num}", "syncme") if sstate else _get(f"https://sync.me/search/?number=%2B{num}")
    if sm:
        res["sources"].append("Sync.me")
        res["results"].append({"title": "Sync.me", "url": f"https://sync.me/search/?number=%2B{num}"})
        if "looking up this number" in sm.lower() or "search result" in sm.lower():
            res["sources"].append("Sync.me result")

    ws = websearch.search(number_cc, limit=8)
    text_pool = []
    for r in ws["results"]:
        text_pool += [r["title"], r["snippet"]]
        if any(d in r["url"] for d in ("truecaller", "tellows", "telspy", "whocalled", "sync.me")):
            res["results"].append(r)
    names = _names_from(text_pool)
    if tc_name:
        names = [tc_name] + [x for x in names if x.lower() != tc_name.lower()]

    seen, uniq = set(), []
    for x in res["results"]:
        if x["url"] in seen:
            continue
        seen.add(x["url"])
        uniq.append(x)
    res["results"] = uniq

    ts = _strip(_get(f"https://www.telspy.org/phonenumber/%2B{num}"))
    if ts:
        res["sources"].append("Telspy")
        res["results"].append({"title": "Telspy", "url": f"https://www.telspy.org/phonenumber/%2B{num}"})
        car2 = re.search(r"Calls by ([A-Za-z &]+?) from", ts)
        if car2:
            res["sources"].append(car2.group(1).strip())

    # baaki caller sites API se (scrape blocked the) — naam nikaalo
    found_api = False
    SITES = [("WhoCalledMe", f"https://www.whocalledme.com/{num}.html"),
             ("WhoCallsMe", f"https://www.whocallsme.com/Phone-Number.aspx/{num[-10:]}"),
             ("NumLookup", f"https://www.numlookup.com/?number=%2B{num}"),
             ("SpyDialer", f"https://www.spydialer.com/default.aspx?phone={num[-10:]}"),
             ("PhoneNumberInfo", f"https://www.phone-number.info/{num}/"),
             ("PhoneOwner", f"https://www.phoneowner.info/Number.aspx/{num}"),
             ("CallerIDTest", f"https://www.calleridtest.com/results/?PhoneNumber={num[-10:]}"),
             ("CallerName", f"https://callername.com/{num}")]
    for t, u in SITES:
        res["results"].append({"title": t, "url": u, "snippet": ""})
    try:
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            texts = list(ex.map(lambda p: (p[0], _ipr(p[1])), SITES))
    except Exception:
        texts = [(t, _ipr(u)) for t, u in SITES]
    for t, txt2 in texts:
        if txt2:
            found_api = True
            text_pool.append(txt2[:5000])
            res["sources"].append(t)

    names = _names_from(text_pool)
    if tc_name:
        names = [tc_name] + [x for x in names if x.lower() != tc_name.lower()]

    exists = name_found or tl or ws["count"] > 0 or found_api
    res["status"] = "exists" if exists else "not_exists"
    res["name_found"] = bool(name_found)
    res["names"] = names
    res["detail"] = ("Truecaller: " + ("naam maujood" if name_found else "pata nahi/khali") +
                     f" | Tellows: {'mila' if tl else 'nahi'} | Web hits: {ws['count']}")
    if names:
        res["detail"] += " | possible names: " + ", ".join(names[:5])
    return res
