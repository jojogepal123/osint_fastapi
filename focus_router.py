"""
focus_router.py
----------------
"Focus check" ko osint_fastapi ke andar ek APIRouter ke roop me expose karta hai.
Engine (focus_app.py) wahi hai jo standalone `D:\\focus-api\\api.py` use karta tha —
sirf yahan existing app's X-API-Key auth aur rate limiter se jude hain.

Mounted at /api/focus/* in main.py.
"""

from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException, Request

import focus_app as eng
from rate_limit import limiter

router = APIRouter()


def _public(job: dict) -> dict:
    return {
        "job": job["id"],
        "value": job["value"],
        "status": job["status"],
        "done": len(job["results"]),
        "total": len(job["names"]),
        "pending": [n for n in job["names"] if n not in job["results"]],
        "found": [n for n, r in job["results"].items() if r.get("status") == "exists"],
        "elapsed": round(time.time() - job["started"], 1),
        "results": job["results"],
    }


def _resolve_names(raw) -> list[str]:
    names: list[str] = []
    if raw:
        for x in raw:
            key = str(x).strip().lower()
            n = eng.SLUG.get(key) or (x if x in eng.VERIFIED else None)
            if n and n not in names:
                names.append(n)
    if not names:
        names = list(eng.VERIFIED)
    return names


@router.get("/health")
def focus_health():
    return {"ok": True, "engine": "focus", "platforms": len(eng.VERIFIED)}


@router.get("/platforms")
def focus_platforms():
    return {
        "platforms": [
            {"name": n, "slug": eng.slug(n), "category": c}
            for c, names in eng.CATS.items()
            for n in names
        ]
    }


@router.post("/check")
@limiter.limit("5/minute")
def focus_check(request: Request, payload: dict):
    """Starts an async job (per-platform results fill in via /job/{id})."""
    value = str(payload.get("value", "")).strip()
    if not value:
        raise HTTPException(400, "value is required.")
    proxy = payload.get("proxy") or None
    names = _resolve_names(payload.get("platforms"))
    job = eng.start_job(value, names, proxy)
    return {"job": job["id"], "value": job["value"], "total": len(job["names"])}


@router.post("/check/sync")
@limiter.limit("5/minute")
def focus_check_sync(request: Request, payload: dict):
    """Backend-to-backend: starts a full job and blocks until it finishes
    (or times out), returning every platform's result."""
    value = str(payload.get("value", "")).strip()
    if not value:
        raise HTTPException(400, "value is required.")
    proxy = payload.get("proxy") or None
    timeout = float(payload.get("timeout") or 110)
    names = _resolve_names(payload.get("platforms"))
    job = eng.start_job(value, names, proxy)
    deadline = time.time() + timeout
    while job["status"] != "done" and time.time() < deadline:
        time.sleep(0.5)
    return _public(job)


@router.post("/check/{slug}")
@limiter.limit("10/minute")
def focus_check_one(request: Request, slug: str, payload: dict):
    name = eng.SLUG.get(slug)
    if not name:
        raise HTTPException(404, "platform not found.")
    value = str(payload.get("value", "")).strip()
    if not value:
        raise HTTPException(400, "value is required.")
    itype, tgt = eng.norm(value)
    r = eng.run_one(name, tgt, itype, payload.get("proxy") or None)
    r["platform"] = name
    return r


@router.get("/job/{job_id}")
def focus_job_state(job_id: str):
    job = eng.JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "job not found.")
    return _public(job)
