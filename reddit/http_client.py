"""curl_cffi session: Chrome TLS impersonation, IPv4 only."""
from __future__ import annotations

from curl_cffi import CurlOpt
from curl_cffi.requests import AsyncSession

PROFILES = ["chrome", "chrome131", "chrome124", "chrome120"]


class HttpClient:
    def __init__(self, connect_timeout: float = 10.0, read_timeout: float = 15.0,
                 cookies: dict[str, str] | None = None) -> None:
        self._timeout = (connect_timeout, read_timeout)
        self._idx = 0
        self._s = AsyncSession(curl_options={CurlOpt.IPRESOLVE: 1}, cookies=cookies or None)

    @property
    def profile(self) -> str:
        return PROFILES[self._idx]

    def rotate_profile(self) -> str:
        self._idx = (self._idx + 1) % len(PROFILES)
        return self.profile

    async def fetch(self, url: str, accept: str | None = None) -> tuple[int, str]:
        h = {"Accept-Language": "en-US,en;q=0.9"}
        if accept:
            h["Accept"] = accept
        r = await self._s.get(url, impersonate=self.profile, timeout=self._timeout, headers=h)
        return r.status_code, r.text

    async def close(self) -> None:
        await self._s.close()


class NodeClient:
    """One long-lived session through a SOCKS node (cookies persist). Recreated only by reset()."""

    def __init__(self, port: int | str, profiles: list[str], connect_timeout: float = 10.0, read_timeout: float = 15.0,
                 cookies: dict[str, str] | None = None) -> None:
        self.port = port
        self._cookies = cookies or None
        self._profiles = list(profiles) or ["chrome"]
        self._idx = 0
        self._timeout = (connect_timeout, read_timeout)
        self.resets = 0
        self.last_headers: dict[str, str] = {}
        self._s = self._new()

    def _new(self) -> AsyncSession:
        url = self.port if isinstance(self.port, str) else f"socks5h://127.0.0.1:{self.port}"  # str = full proxy URL
        return AsyncSession(proxies={"http": url, "https": url}, curl_options={CurlOpt.IPRESOLVE: 1}, cookies=self._cookies)

    @property
    def profile(self) -> str:
        return self._profiles[self._idx]

    def set_cookies(self, cookies: dict[str, str]) -> None:
        """Account session for this node; kept across reset()."""
        self._cookies = dict(cookies) or None
        if cookies:
            self._s.cookies.update(cookies)

    def set_profile(self, name: str) -> None:
        if name in self._profiles:
            self._idx = self._profiles.index(name)

    def rotate_profile(self) -> str:
        self._idx = (self._idx + 1) % len(self._profiles)
        return self.profile

    async def fetch(self, url: str, accept: str | None = None) -> tuple[int, str, int]:
        h = {"Accept-Language": "en-US,en;q=0.9"}
        if accept:
            h["Accept"] = accept
        r = await self._s.get(url, impersonate=self.profile, timeout=self._timeout, headers=h)
        self.last_headers = {k.lower(): v for k, v in r.headers.items()}
        return r.status_code, r.text, len(r.content)

    async def reset(self) -> None:
        """Drop the session (cookies too). Call only after repeated network errors / quarantine."""
        old, self._s = self._s, self._new()
        self.resets += 1
        try:
            await old.close()
        except Exception:  # noqa: BLE001
            pass

    async def close(self) -> None:
        try:
            await self._s.close()
        except Exception:  # noqa: BLE001
            pass
