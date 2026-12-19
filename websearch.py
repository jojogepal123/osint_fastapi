"""
websearch.py
------------
Number/email ko web par dhoondho (DuckDuckGo HTML + Bing fallback) aur SIRF
exact-match results lautaao (title/url/snippet me value hona chahiye).

Koi OTP/login nahi — public search.
"""

import html
import json
import re
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")


def _fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read().decode("utf-8", "replace")
    except Exception:
        return ""


def _clean(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", s))).strip()


def _ddg(q):
    body = _fetch("https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(q))
    out = []
    for m in re.finditer(r'result__a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', body, re.S):
        href = m.group(1)
        if "uddg=" in href:
            href = urllib.parse.unquote(re.search(r"uddg=([^&]+)", href).group(1))
        title = _clean(m.group(2))
        out.append({"title": title, "url": href, "snippet": ""})
    snips = [_clean(s) for s in re.findall(r'result__snippet[^>]*>(.*?)</a>', body, re.S)]
    for i, s in enumerate(snips):
        if i < len(out):
            out[i]["snippet"] = s
    return out


def _bing(q):
    body = _fetch("https://www.bing.com/search?q=" + urllib.parse.quote(q) + "&setlang=en")
    out = []
    for block in re.findall(r'<li class="b_algo"[^>]*>(.*?)</li>', body, re.S):
        a = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not a:
            continue
        sn = re.search(r'<p[^>]*>(.*?)</p>', block, re.S)
        url = html.unescape(a.group(1))
        if "u=a1" in url:
            try:
                import base64
                b64 = url.split("u=a1")[1].split("&")[0]
                b64 += "=" * (-len(b64) % 4)
                url = base64.urlsafe_b64decode(b64).decode("utf-8", "replace")
            except Exception:
                pass
        out.append({"title": _clean(a.group(2)), "url": url,
                    "snippet": _clean(sn.group(1)) if sn else ""})
    return out


def _norm(value):
    return value.strip().lower().lstrip("+")


IPR_TOKEN = "6f2f56afc765fc943f6078ccd54d1c962dae8a845f06730300e6284cab3f"


def _ipr_google(q):
    try:
        req = urllib.request.Request("https://scrape.iproyal.com/v1/scrape",
            data=json.dumps({"source": "google", "query": q}).encode(),
            headers={"Authorization": "Bearer " + IPR_TOKEN, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as r:
            data = json.loads(r.read().decode())
        org = data["results"][0]["content"].get("organic", [])
        return [{"title": o.get("title", ""), "url": o.get("url", ""),
                 "snippet": o.get("description", "") or o.get("source", "")} for o in org]
    except Exception:
        return []


def _google(q, value):
    """Google (browser, gbv=1). Body me number mila toh snippet + links lautaao."""
    try:
        from playwright.sync_api import sync_playwright
        import browser_check as bc
    except Exception:
        return []
    num = re.sub(r"\D", "", value)
    if len(num) < 10:
        return []
    out = []
    try:
        with sync_playwright() as p:
            b, pg = bc._new_page(p)
            pg.goto("https://www.google.com/search?q=" + urllib.parse.quote(q) + "&gbv=1&hl=en",
                    wait_until="domcontentloaded", timeout=40000)
            pg.wait_for_timeout(4000)
            txt = pg.inner_text("body")
            if "unusual traffic" in txt.lower():
                b.close()
                return []
            blobd = re.sub(r"\D", "", txt)
            if num[-10:] in blobd:
                txtd = txt
                # number ke aas-paas ka snippet
                m = re.search(re.escape(num[-10:]), re.sub(r"\D", "", txtd))
                snip = re.sub(r"\s+", " ", txtd)[:260]
                for mm in re.finditer(r"(?:\+?91[\s\-]?)?9\d{4}[\s\-]?\d{5}", txt):
                    snip = re.sub(r"\s+", " ", txt[max(0, mm.start() - 80): mm.start() + 160])
                    break
                out.append({"title": "Google result", "url": "https://www.google.com/search?q=" + urllib.parse.quote(q),
                            "snippet": snip})
                links = pg.eval_on_selector_all("a[href^='http']",
                    "els=>els.map(a=>({t:a.innerText.trim(),h:a.href})).filter(x=>x.t.length>2&&!x.h.includes('google.'))")
                for x in links[:8]:
                    out.append({"title": x["t"][:120], "url": x["h"], "snippet": ""})
            b.close()
    except Exception:
        pass
    if out and len(out) == 1 and "did not match" in out[0]["snippet"]:
        return []
    return out


def search(value, limit=12):
    value = value.strip()
    digits = re.sub(r"\D", "", value)
    if digits and len(digits) >= 10:
        d10 = digits[-10:]
        queries = ['"' + d10 + '"', '"' + d10[:5] + " " + d10[5:] + '"', '"+91' + d10 + '"']
    else:
        queries = ['"' + value + '"']
    raw = []
    for q in queries:
        raw += _ipr_google(q)
        if raw:
            break
    if not raw and digits and len(digits) >= 10:
        for q in queries:
            raw += _google(q, value)
            if raw:
                break
    seen_q = set()
    for q in queries:
        if q in seen_q:
            continue
        seen_q.add(q)
        raw += _bing(q)
    if not raw:
        raw = _ddg(queries[0])
    val = _norm(value)
    vald = re.sub(r"\D", "", value)
    seen, out = set(), []
    for r in raw:
        blob = (r["title"] + " " + r["url"] + " " + r["snippet"]).lower()
        blobd = re.sub(r"\D", "", blob)
        hit = (val in blob.replace("+", "").replace(" ", "")
               or (vald and len(vald) >= 10 and vald[-10:] in blobd))
        if not hit:
            continue
        if r["url"] in seen:
            continue
        seen.add(r["url"])
        out.append(r)
        if len(out) >= limit:
            break
    return {"count": len(out), "results": out}
