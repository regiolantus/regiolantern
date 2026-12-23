"""Client for the site: its comment sync API and its RSS feed.

Every sync call is a POST to /api/discord/comments with an `action`. IDs are strings,
since Discord's are too big for a JavaScript number.

  checkin                                     send comments that haven't reached Discord yet;
                                              answers {"threads": [{slug, thread_id, closed}]}
  register  slug, thread_id                   this thread belongs to this post
  message   thread_id, message                a message was posted or edited
  delete    thread_id, message_ids            messages were deleted
  sync      thread_id, after, through,        `messages` is everything in the thread with
            messages                          after < id <= through: store what's new or
                                              edited, remove what isn't listed
  close     thread_id                         the thread was deleted, and its messages with it
"""

from dataclasses import dataclass
from typing import Any
from xml.etree import ElementTree

import aiohttp

SYNC_PATH = "/api/discord/comments"
POST_PATH = "/ramblings/"
TIMEOUT = aiohttp.ClientTimeout(total=20)


class SiteError(Exception):
    """The site couldn't be reached, or refused the request."""


@dataclass(frozen=True)
class Post:
    slug: str
    title: str
    url: str
    summary: str


class Site:
    def __init__(self, base_url: str, token: str) -> None:
        self.base_url = base_url
        self._token = token
        self._session: aiohttp.ClientSession | None = None

    async def close(self) -> None:
        if self._session:
            await self._session.close()
            self._session = None

    def slug_of(self, url: str | None) -> str | None:
        """The post a URL points at, or None when it isn't one of the site's ramblings."""
        prefix = self.base_url + POST_PATH
        if not url or not url.startswith(prefix):
            return None
        slug = url[len(prefix) :]
        return slug if slug and not set(slug) & set("/?#") else None

    async def call(self, action: str, **fields: Any) -> dict[str, Any]:
        return await self._request(
            "POST",
            SYNC_PATH,
            lambda res: res.json(),
            json={"action": action, **fields},
            headers={"Authorization": f"Bearer {self._token}"},
        )

    async def posts(self) -> list[Post]:
        """The published ramblings, newest first."""
        xml = await self._request("GET", "/rss.xml", lambda res: res.text())
        try:
            items = ElementTree.fromstring(xml).findall("./channel/item")
        except ElementTree.ParseError as err:
            raise SiteError(f"/rss.xml can't be read: {err}") from err
        posts = []
        for item in items:
            url = item.findtext("link", "")
            if slug := self.slug_of(url):
                posts.append(Post(slug, item.findtext("title", slug), url, item.findtext("description", "")))
        return posts

    async def _request(self, method: str, path: str, read: Any, **options: Any) -> Any:
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=TIMEOUT)
        try:
            # a redirect would carry the token somewhere else
            async with self._session.request(
                method, self.base_url + path, allow_redirects=False, **options
            ) as res:
                if res.status >= 300:
                    raise SiteError(f"{method} {path} answered {res.status}")
                return await read(res)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise SiteError(f"{method} {path} failed: {type(err).__name__}") from err
