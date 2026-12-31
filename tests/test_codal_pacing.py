import asyncio
from datetime import datetime, timezone
from email.utils import format_datetime

import httpx
import pytest

from iran_bourse_mcp import pacing, shape
from iran_bourse_mcp.api import TseApi
from iran_bourse_mcp.client import Http, UpstreamError


@pytest.mark.parametrize("kind", ["search", "page", "pdf", "excel"])
async def test_one_attempt_and_retry_after(kind):
    calls = []

    def send(request):
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": "120"})

    http = Http(transport=httpx.MockTransport(send))
    api = TseApi(http)

    async def load():
        if kind == "search":
            return await api.codal_search()
        return await api._codal_fetch(
            "https://www.codal.ir/test", 1, pdf=kind == "pdf", excel=kind == "excel"
        )

    for reason in ("http_429", "cooldown"):
        with pytest.raises(UpstreamError) as err:
            await load()
        assert err.value.reason == reason
        assert err.value.retry_after >= 119
    assert len(calls) == 1 and not api._codal_blocked_until
    assert not http._cache and http.codal.factor == 2
    await http.aclose()


@pytest.mark.parametrize("status", [403, 429, 503])
async def test_verification_preserves_host_deadlines(status):
    p = pacing.Pacer()
    request = httpx.Request("GET", "https://excel.codal.ir/test")
    await p.headers(httpx.Response(status, request=request, headers={"Retry-After": "120"}))
    p.outcome("excel.codal.ir", "captcha", 300)
    p.outcome("www.codal.ir", "captcha", 300)
    p.clear_pause("www.codal.ir", "excel.codal.ir")
    assert set(p.report()["cooldown_seconds"]) == {"excel.codal.ir"}
    with pytest.raises(UpstreamError) as err:
        await p.before(request)
    assert err.value.reason == "cooldown" and 119 <= err.value.retry_after <= 120


def test_retry_date(monkeypatch):
    monkeypatch.setattr(pacing, "tehran_now", lambda: datetime(2026, 1, 1, 3, 30))
    assert (
        pacing.retry_seconds(format_datetime(datetime(2026, 1, 1, 0, 2, tzinfo=timezone.utc)))
        == 120
    )
    assert pacing.retry_seconds("nonsense") is None


async def test_priority_and_recovery():
    p = pacing.Pacer()
    order = []

    async def call(bg):
        pacing.background.set(bg)
        async with p.slot():
            order.append(bg)

    async with p.slot():
        low = asyncio.create_task(call(True))
        await asyncio.sleep(0)
        high = asyncio.create_task(call(False))
        await asyncio.sleep(0)
    await asyncio.gather(low, high)
    assert order == [False, True]
    p.outcome("codal.ir", "captcha", 300)
    for _ in range(20):
        p.outcome("codal.ir", "valid")
    assert p.factor == 1 and p.report()["valid_pct"] == 95.2


async def test_redirect_pacing_and_captcha(monkeypatch):
    monkeypatch.setenv("IRAN_BOURSE_CODAL_CLEARANCE", "0")
    calls = []

    def send(req):
        calls.append(asyncio.get_running_loop().time())
        if len(calls) == 1:
            return httpx.Response(302, headers={"Location": "/destination"})
        return httpx.Response(200, text="کد امنیتی")

    h = Http(transport=httpx.MockTransport(send))
    h.codal.base = 0.03
    api = TseApi(h)
    with pytest.raises(UpstreamError) as err:
        await api.codal_page("/start")
    assert err.value.reason == "captcha" and calls[1] - calls[0] >= 0.025
    assert not h._cache and h.codal.stats["www.codal.ir"]["captcha"] == 1
    await h.aclose()


async def test_known_pdf_trailer_only():
    head = b"%PDF-1.4\nxref\n0 1\n0000000000 65535 f\ntrailer\n<<>>\nstartxref\n9\n%%EOF"
    tail = b"\n<!DOCTYPE html><title>Thread was being aborted.</title>" + b"x" * 1200
    bodies = iter([head + tail, head + b"\n<html>error", head.replace(b"\n9\n", b"\n1\n") + tail])
    h = Http(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, stream=httpx.ByteStream(next(bodies)))
        )
    )
    api = TseApi(h)
    url = "https://codal.ir/Reports/DownloadFile.aspx?id="
    assert await api.codal_pdf(url + "1", 1) == head
    for i in [2, 3]:
        with pytest.raises(UpstreamError):
            await api.codal_pdf(url + str(i), i)
    await h.aclose()


def test_html_export():
    doc = b'<html xmlns:x="urn:schemas-microsoft-com:office:excel"><table class="rayanDynamicStatement"><tr><td rowspan="2">A</td><td>12</td></tr><tr><td>34<script>bad()</script></td></tr></table></html>'
    assert shape.workbook_cells(doc)["cells"] == {
        "table1!A1": "A",
        "table1!B1": "12",
        "table1!B2": "34",
    }
    for bad in [
        doc[:-8],
        doc.replace(b"12", b"captcha"),
        doc.replace(b'rowspan="2"', b'rowspan="-1"'),
    ]:
        with pytest.raises(ValueError):
            shape.workbook_cells(bad)
