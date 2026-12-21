"""
The online AI members of the council: Groq (GPT-OSS), Qwen and Gemini.

Groq and Qwen both run on Groq, so one Groq key gives two votes. Each member
gets the same market summary and answers UP or DOWN with a score. A vote is an
opinion: it cannot place, size or approve anything.

Free plans allow few requests (Groq listed 10 a minute and 100 a day per model
in December 2026). So the scanner may only use part of the day's requests, the
rest is kept for the ASK button, and answers are reused for a few minutes.
"""
import json
import os
import re
import threading
import time
from collections import deque

import requests

from . import config
from .core.security import redact

TIMEOUT = 25
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"

# Checked against the providers' own model pages on 2026-12-21. The setting
# (GROQ_MODEL, QWEN_MODEL, GEMINI_MODEL) is tried first, then these in order.
MODELS = {
    "groq": ("GROQ_API_KEY", "GROQ_MODEL", ("openai/gpt-oss-120b", "openai/gpt-oss-20b")),
    "qwen": ("GROQ_API_KEY", "QWEN_MODEL", ("qwen/qwen3.8-27b",)),
    "gemini": ("GEMINI_API_KEY", "GEMINI_MODEL",
               ("gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite")),
}
AUTO_PER_DAY = 70           # requests the scanner may use, per member
AUTO_GAP = 30               # seconds between two scanner requests
REUSE = 600                 # seconds an answer is reused by the scanner

_lock = threading.Lock()
_status, _auto, _paused, _answers = {}, {}, {}, {}


class _Gone(Exception):
    """The provider no longer offers this model."""


def _key(name):
    return getattr(config, MODELS[name][0], "")


def configured():
    return any(_key(n) for n in MODELS)


def models(name):
    chosen = os.getenv(MODELS[name][1], "").strip()
    return tuple(dict.fromkeys(([chosen] if chosen else []) + list(MODELS[name][2])))


def status():
    return {n: _status.get(n, "untested" if _key(n) else "no API key") for n in MODELS}


def reset():
    with _lock:
        for d in (_status, _auto, _paused, _answers):
            d.clear()


def parse(text):
    """The JSON answer inside a reply, or None."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    for body in (m.group(0), m.group(0).replace("'", '"')):
        try:
            js = json.loads(body)
            return js if isinstance(js, dict) else None
        except ValueError:
            continue
    return None


def _post(name, model, prompt):
    if name == "gemini":
        # the limit includes the model's own thinking, so it has to be generous
        return requests.post(GEMINI_URL.format(model), timeout=TIMEOUT,
                             headers={"x-goog-api-key": _key(name)},
                             json={"contents": [{"parts": [{"text": prompt}]}],
                                   "generationConfig": {"maxOutputTokens": 2048}})
    body = {"model": model, "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2, "max_completion_tokens": 1024}
    if model.startswith("openai/gpt-oss"):
        body.update(reasoning_effort="low", include_reasoning=False)
    elif model.startswith("qwen/qwen3.8"):
        body.update(reasoning_effort="none", reasoning_format="hidden")
    return requests.post(GROQ_URL, timeout=TIMEOUT, json=body,
                         headers={"Authorization": f"Bearer {_key(name)}"})


def _call(name, model, prompt):
    r = _post(name, model, prompt)
    if r.status_code == 404 or (r.status_code == 400 and "decommissioned" in r.text):
        raise _Gone(f"{model} is no longer offered")
    if r.status_code == 429:
        try:
            wait = float(r.headers.get("retry-after", 60))
        except ValueError:
            wait = 60.0
        wait = min(3600.0, max(1.0, wait))
        _paused[name] = time.time() + wait
        raise RuntimeError(f"request limit reached, try again in {wait:.0f} s")
    if r.status_code in (401, 403) or "API key not valid" in (r.text or ""):
        raise RuntimeError("the API key was refused")
    if r.status_code != 200:
        raise RuntimeError(f"{model}: HTTP {r.status_code}: {r.text[:100]}")
    js = r.json()
    if name == "gemini":
        text = "".join(p.get("text", "") for p in js["candidates"][0]["content"]["parts"])
    else:
        text = js["choices"][0]["message"]["content"]
    answer = parse(text)
    if not answer:
        raise RuntimeError(f"{model}: the reply could not be read")
    return answer


def ask(name, prompt, market="", auto=False):
    """(answer, error, model, reused). `auto` marks a request by the scanner."""
    if not _key(name):
        return None, "no API key", None, False
    now = time.time()
    with _lock:
        old = _answers.get((name, market))
        if auto and old and now - old[0] < REUSE:
            return old[1], None, old[2], True
        if _paused.get(name, 0) > now:
            return None, f"request limit reached, try again in {_paused[name] - now:.0f} s", None, False
        if auto:
            used = _auto.setdefault(name, deque())
            while used and now - used[0] > 86400:
                used.popleft()
            if len(used) >= AUTO_PER_DAY:
                return None, "scanner's daily share is used up; ASK still works", None, False
            if used and now - used[-1] < AUTO_GAP:
                return None, "waiting between requests", None, False
            used.append(now)
    err = "no model available"
    for model in models(name):
        try:
            answer = _call(name, model, prompt)
        except _Gone as e:
            err = str(e)
            continue
        except Exception as e:
            err = redact(e)[:160]
            break
        with _lock:
            _status[name] = f"ok ({model})"
            _answers[(name, market)] = (now, answer, model)
        return answer, None, model, False
    _status[name] = err
    return None, err, None, False


def ask_all(prompt, market="", auto=False):
    """Every member at once: {name: (answer, error, model, reused)}."""
    out = {}

    def run(n):
        out[n] = ask(n, prompt, market, auto)

    threads = [threading.Thread(target=run, args=(n,)) for n in MODELS]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return {n: out[n] for n in MODELS}
