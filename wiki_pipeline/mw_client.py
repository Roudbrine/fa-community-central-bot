"""Zero-dependency MediaWiki Action API client with cookie jar, retries, and CSRF handling."""

from __future__ import annotations

import http.client
import http.cookiejar
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .config import DEFAULT_TARGET_API, USER_AGENT


class MediaWikiError(RuntimeError):
    """Raised when the MediaWiki API returns an error payload."""

    def __init__(self, code: str, info: str) -> None:
        super().__init__(f"{code}: {info}")
        self.code = code
        self.info = info


class MediaWikiClient:
    """MediaWiki Action API client supporting BotPassword login and transient retries."""

    def __init__(
        self,
        api_url: str = DEFAULT_TARGET_API,
        proxy: str | None = None,
        retries: int = 8,
        timeout: int = 45,
    ) -> None:
        self.api_url = api_url
        self.retries = retries
        self.timeout = timeout
        self._csrf_token: str | None = None

        handlers: list[urllib.request.BaseHandler] = [
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        ]
        if proxy:
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        self._opener = urllib.request.build_opener(*handlers)

    def request(self, params: dict[str, str], method: str = "POST") -> dict[str, Any]:
        """Send an API request with exponential backoff on transient errors."""
        encoded = urllib.parse.urlencode(params).encode("utf-8")
        last_err: Exception | None = None

        for attempt in range(1, self.retries + 1):
            try:
                if method == "GET":
                    url = f"{self.api_url}?{encoded.decode('utf-8')}"
                    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                else:
                    req = urllib.request.Request(
                        self.api_url,
                        data=encoded,
                        headers={
                            "User-Agent": USER_AGENT,
                            "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
                        },
                    )
                with self._opener.open(req, timeout=self.timeout) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
            except (
                urllib.error.URLError,
                http.client.HTTPException,
                TimeoutError,
                ConnectionError,
                json.JSONDecodeError,
            ) as exc:
                last_err = exc
                wait = min(30.0, 2.0 ** (attempt - 1))
                print(f"  [network retry {attempt}/{self.retries}] {exc} -> waiting {wait:.1f}s", flush=True)
                time.sleep(wait)
                continue

            if "error" in payload:
                err = payload["error"]
                code = str(err.get("code", "unknown"))
                info = str(err.get("info", "Unknown API error"))
                if code in {"ratelimited", "maxlag", "readonly"} and attempt < self.retries:
                    wait = min(60.0, 5.0 * attempt)
                    print(f"  [API {code}] waiting {wait:.1f}s before retry...", flush=True)
                    time.sleep(wait)
                    continue
                raise MediaWikiError(code, info)

            return payload

        raise RuntimeError(f"Request failed after {self.retries} retries: {last_err}")

    def login(self, username: str, password: str) -> None:
        """Authenticate using a MediaWiki BotPassword or account credentials."""
        token_resp = self.request(
            {"action": "query", "meta": "tokens", "type": "login", "format": "json", "formatversion": "2"},
            method="GET",
        )
        login_token = token_resp["query"]["tokens"]["logintoken"]

        login_resp = self.request(
            {
                "action": "login",
                "lgname": username,
                "lgpassword": password,
                "lgtoken": login_token,
                "format": "json",
                "formatversion": "2",
            }
        )
        login_data = login_resp.get("login", {})
        if login_data.get("result") != "Success":
            reason = login_data.get("reason", login_data)
            raise RuntimeError(f"Login failed: {reason}")

        self.refresh_csrf_token()

    def refresh_csrf_token(self) -> str:
        """Fetch and cache a fresh CSRF token."""
        resp = self.request(
            {"action": "query", "meta": "tokens", "type": "csrf", "format": "json", "formatversion": "2"},
            method="GET",
        )
        self._csrf_token = resp["query"]["tokens"]["csrftoken"]
        return self._csrf_token

    def with_csrf(self, fn: Any) -> Any:
        if not self._csrf_token:
            self.refresh_csrf_token()
        try:
            return fn(self._csrf_token)
        except MediaWikiError as exc:
            if exc.code == "badtoken":
                self.refresh_csrf_token()
                return fn(self._csrf_token)
            raise
