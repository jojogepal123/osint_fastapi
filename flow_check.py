"""
flow_check.py
-------------
Generic account-recovery flow checker (headless Edge).

Har target ek config hai (targets.json):
  url, input(selector), submit(selector/enter), exists[], not_exists[],
  accepts (email/phone/both), category

Flow: page kholo -> identifier daalo -> submit -> response text se decide karo.
Koi OTP aapke account par nahi bhejta (sirf check).

Public: run(value, names, input_type, proxy=None) -> list[dict]
  dict: {"platform","status","masked","detail"}
"""

import json
import os
import re

from browser_check import HAVE, sync_playwright, _new_page, _masked

_HERE = os.path.dirname(os.path.abspath(__file__))


def load_targets():
    with open(os.path.join(_HERE, "targets.json"), "r", encoding="utf-8") as f:
        return json.load(f)["targets"]


INPUT_SEL = ("input[type=email]:visible, input[type=tel]:visible, "
             "input[name*=email i]:visible, input[name*=user i]:visible, "
             "input[name*=identifier i]:visible, input[name*=login i]:visible, "
             "input[type=text]:visible")


def _first_input(page, hint, timeout=12000):
    # hint selector pehle, phir generic
    if hint:
        try:
            el = page.locator(hint).first
            el.wait_for(timeout=timeout)
            return el
        except Exception:
            pass
    el = page.locator(INPUT_SEL).first
    el.wait_for(timeout=timeout)
    return el


def _submit(page, t):
    # configured text pehle
    if t.get("submit_text"):
        try:
            page.get_by_role("button", name=t["submit_text"]).first.click(timeout=6000)
            return True
        except Exception:
            pass
    if t.get("submit"):
        try:
            page.locator(t["submit"]).first.click(timeout=6000)
            return True
        except Exception:
            pass
    try:
        page.locator("button[type=submit]:visible").first.click(timeout=5000)
        return True
    except Exception:
        pass
    try:
        page.get_by_role("button").filter(
            has_text=__import__("re").compile("continue|next|send|reset|email me|submit|log in|sign in",
                                              __import__("re").I)).first.click(timeout=5000)
        return True
    except Exception:
        pass
    page.keyboard.press("Enter")
    return True


def _one(page, t, value, want_phone):
    page.goto(t["url"], wait_until="domcontentloaded", timeout=45000)
    if t.get("pre_click"):
        try:
            page.get_by_text(t["pre_click"]).first.click(timeout=6000)
            page.wait_for_timeout(2500)
        except Exception:
            pass
    try:
        el = _first_input(page, t.get("input"))
    except Exception:
        # login modal ho sakta hai — Login/Sign In click karke retry
        for label in ("Login", "Log in", "Sign In", "Sign in", "Account", "My Account"):
            try:
                page.get_by_text(label, exact=False).first.click(timeout=2500)
                page.wait_for_timeout(1800)
                el = _first_input(page, t.get("input"), timeout=5000)
                break
            except Exception:
                el = None
        if el is None:
            txt = page.inner_text("body")
            low = txt.lower()
            if "something went wrong" in low or "captcha" in low or "too many" in low:
                return {"status": "rate_limited", "masked": [], "detail": "Site ne block/limit diya (region?)"}
            return {"status": "error", "masked": [], "detail": "form nahi mila (region/limit ho sakta hai)"}
    el.fill(value)
    if t.get("password_field"):
        try:
            page.locator(t["password_field"]).first.fill(t.get("password_value", "FinCheck#123"))
        except Exception:
            pass
    _submit(page, t)
    page.wait_for_timeout(t.get("wait", 2500))
    txt = page.inner_text("body")
    low = txt.lower()
    url = page.url
    for pat in t.get("not_exists", []):
        if pat.lower() in low:
            return {"status": "not_exists", "masked": [], "detail": f"'{pat}' mila (account nahi)"}
    m = _masked(txt)
    if m:
        return {"status": "exists", "masked": m, "detail": "Account hints mile"}
    for pat in t.get("exists", []):
        if pat.lower() in low:
            return {"status": "exists", "masked": [], "detail": f"'{pat}' mila"}
    if "captcha" in low or "something went wrong" in low or "too many" in low:
        return {"status": "rate_limited", "masked": [], "detail": "Site ne captcha/limit diya"}
    return {"status": "unknown", "masked": [], "detail": "Result parse nahi hua"}


def run(value, names, input_type, proxy=None):
    targets = {t["name"]: t for t in load_targets()}
    results = []
    for name in names:
        t = targets.get(name)
        if not t:
            continue
        accepts = t.get("accepts", "email")
        if (input_type == "email" and accepts == "phone") or (input_type == "phone" and accepts == "email"):
            results.append({"platform": name, "status": "skipped", "masked": [],
                            "detail": f"ye sirf {accepts} leta hai"})
            continue
        if not HAVE:
            results.append({"platform": name, "status": "error", "masked": [], "detail": "playwright nahi"})
            continue
        try:
            with sync_playwright() as p:
                b, pg = _new_page(p, proxy)
                r = _one(pg, t, value, input_type == "phone")
                r["platform"] = name
                r["certain"] = not t.get("generic")
                if t.get("generic") and r["status"] == "exists":
                    r["detail"] = (r["detail"] + " (site generic message — pakka nahi)").strip()
                results.append(r)
                b.close()
        except Exception as e:
            results.append({"platform": name, "status": "error", "masked": [],
                            "detail": f"{type(e).__name__}: {str(e)[:80]}"})
    return results
