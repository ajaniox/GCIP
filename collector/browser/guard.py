"""Session guard: detects pages that need a person (login, verification, access problems).

The collector never tries to solve a challenge or bypass a restriction; it pauses
and asks you to complete it.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class GuardState(str, Enum):
    OK = "ok"
    LOGIN_REQUIRED = "login_required"
    VERIFICATION = "verification"          # captcha / human check / bot challenge
    ACCESS_DENIED = "access_denied"        # subscription / permission message
    SITE_LIMIT = "site_limit"              # Barchart says the download limit is reached


@dataclass
class GuardResult:
    state: GuardState
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.state == GuardState.OK

    @property
    def needs_person(self) -> bool:
        return self.state in (GuardState.LOGIN_REQUIRED, GuardState.VERIFICATION, GuardState.ACCESS_DENIED)


VERIFICATION_TEXT = (
    "verify you are human", "verify that you are human", "are you a robot", "i'm not a robot",
    "complete the security check", "checking your browser", "press & hold", "press and hold",
    "unusual traffic", "captcha",
)
ACCESS_TEXT = (
    "access denied", "403 forbidden", "this feature is available to premier members",
    "upgrade to barchart premier", "become a premier member to", "your subscription has expired",
)
LOGIN_TEXT = (
    "log in to your account", "sign in to your account", "please log in", "please sign in",
    "you must be logged in", "login required",
)
LIMIT_TEXT = (
    "download limit", "maximum number of downloads", "exceeded your daily",
)
CHALLENGE_FRAMES = ("recaptcha", "hcaptcha", "challenges.cloudflare.com", "captcha-delivery", "perimeterx", "arkoselabs")


def classify(url: str, text: str, frame_urls: list[str]) -> GuardResult:
    """Pure function so it can be unit-tested without a browser."""
    u = (url or "").lower()
    t = (text or "").lower()[:20000]
    for f in frame_urls:
        fl = (f or "").lower()
        if any(m in fl for m in CHALLENGE_FRAMES):
            return GuardResult(GuardState.VERIFICATION, f"challenge frame: {f[:120]}")
    if any(m in t for m in VERIFICATION_TEXT):
        hit = next(m for m in VERIFICATION_TEXT if m in t)
        return GuardResult(GuardState.VERIFICATION, f"page text: {hit!r}")
    if "/login" in u or "/signin" in u or "/sign-in" in u:
        return GuardResult(GuardState.LOGIN_REQUIRED, f"redirected to {url}")
    if any(m in t for m in LOGIN_TEXT):
        hit = next(m for m in LOGIN_TEXT if m in t)
        return GuardResult(GuardState.LOGIN_REQUIRED, f"page text: {hit!r}")
    if any(m in t for m in ACCESS_TEXT):
        hit = next(m for m in ACCESS_TEXT if m in t)
        return GuardResult(GuardState.ACCESS_DENIED, f"page text: {hit!r}")
    if any(m in t for m in LIMIT_TEXT):
        hit = next(m for m in LIMIT_TEXT if m in t)
        return GuardResult(GuardState.SITE_LIMIT, f"page text: {hit!r}")
    return GuardResult(GuardState.OK)


def check_page(page) -> GuardResult:
    """Inspect a live Playwright page."""
    try:
        url = page.url
        # Only visible text, so hidden marketing copy does not trigger false alarms.
        text = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
        frames = [f.url for f in page.frames]
    except Exception as e:  # page closed or navigating
        return GuardResult(GuardState.OK, f"guard could not read page: {e}")
    return classify(url, text, frames)
