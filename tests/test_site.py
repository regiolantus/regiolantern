import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from regiolantern.site import Site, SiteError

FEED = """<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>t</title>
<item><title>B &amp; C</title><link>{base}/ramblings/b</link><description>I&apos;m here</description></item>
<item><title>A</title><link>{base}/ramblings/a</link></item></channel></rss>"""


@pytest.fixture
async def served():
    """A site on a real local server; set answers["sync"] to change what the sync route does."""
    seen = []

    async def sync(request: web.Request) -> web.Response:
        seen.append((request.headers.get("Authorization"), await request.json()))
        return answers["sync"]()

    async def rss(request: web.Request) -> web.Response:
        return web.Response(text=FEED.format(base=site.base_url), content_type="application/xml")

    answers = {"sync": lambda: web.json_response({"ok": True})}
    app = web.Application()
    app.router.add_post("/api/discord/comments", sync)
    app.router.add_get("/rss.xml", rss)
    server = TestServer(app)
    await server.start_server()
    site = Site(str(server.make_url("")).rstrip("/"), "secret")
    yield site, answers, seen
    await site.close()
    await server.close()


async def test_call_sends_the_action_and_token(served):
    site, _, seen = served
    assert await site.call("delete", thread_id="1", message_ids=["2"]) == {"ok": True}
    assert seen == [("Bearer secret", {"action": "delete", "thread_id": "1", "message_ids": ["2"]})]


@pytest.mark.parametrize(
    "answer",
    [
        lambda: web.json_response({"error": "Unauthorized"}, status=401),
        lambda: web.Response(status=302, headers={"Location": "https://elsewhere.test/"}),
        lambda: web.Response(text="<html>", content_type="text/html"),
    ],
    ids=["refused", "redirected", "not json"],
)
async def test_a_bad_answer_is_a_site_error(served, answer):
    site, answers, _ = served
    answers["sync"] = answer
    with pytest.raises(SiteError) as err:
        await site.call("checkin")
    assert "secret" not in str(err.value)


async def test_an_unreachable_site_is_a_site_error():
    site = Site("http://127.0.0.1:9", "secret")
    with pytest.raises(SiteError):
        await site.call("checkin")
    await site.close()


async def test_posts_come_from_the_feed(served):
    site, _, _ = served
    assert [(p.slug, p.title, p.summary) for p in await site.posts()] == [
        ("b", "B & C", "I'm here"),
        ("a", "A", ""),
    ]


@pytest.mark.parametrize(
    ("url", "slug"),
    [
        ("https://site.test/ramblings/jobful", "jobful"),
        ("https://site.test/ramblings/", None),
        ("https://site.test/ramblings/a/b", None),
        ("https://site.test/ramblings/a?x", None),
        ("https://site.test/about", None),
        ("https://site.test.evil/ramblings/jobful", None),
        (None, None),
    ],
)
def test_slug_of(url, slug):
    assert Site("https://site.test", "t").slug_of(url) == slug
