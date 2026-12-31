import sqlite3
from contextlib import closing
from unittest.mock import AsyncMock

import httpx
import pytest

from iran_bourse_mcp import codal_cache
from iran_bourse_mcp.client import Http, UpstreamError
from iran_bourse_mcp.service import Bourse


async def test_restart_without_upstream(tmp_path, monkeypatch):
    path = tmp_path / "cache.sqlite"
    monkeypatch.setenv("IRAN_BOURSE_CODAL_DB", str(path))
    calls = []

    async def serve(req):
        calls.append(req.url.path)
        if req.url.host == "search.codal.ir":
            return httpx.Response(200, json={"Letters": [
                {"TracingNo": 17, "Url": "/Reports/Decision.aspx?serial=17", "HasHtml": True}
            ]})
        return httpx.Response(200, text="<html><body>گزارش تست</body></html>")

    for _ in range(2):
        app = Bourse(Http(transport=httpx.MockTransport(serve)))
        assert (await app.codal_letter(17))["text"] == "گزارش تست"
        await app.aclose()
    assert len(calls) == 2
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE codal_v1 SET body=x'0012' WHERE key LIKE 'codal:%'")
    app = Bourse(Http(transport=httpx.MockTransport(serve)))
    out = await app.codal_batch([17, 17])
    assert len(out["results"]) == 1 and not out["retry"]
    assert len(calls) == 3
    await app.aclose()


async def test_invalid_page_and_expiration(tmp_path, monkeypatch):
    monkeypatch.setenv("IRAN_BOURSE_CODAL_CLEARANCE", "0")
    monkeypatch.setenv("IRAN_BOURSE_CODAL_DB", str(tmp_path / "cache.db"))
    http = Http(transport=httpx.MockTransport(lambda req: httpx.Response(200, text="captcha")))
    with pytest.raises(UpstreamError):
        await Bourse(http).api.codal_page("/Reports/Decision.aspx", tracing_no=1)
    assert not await codal_cache.get("codal:1:https://www.codal.ir/Reports/Decision.aspx")
    await http.aclose()
    await codal_cache.save([("old", b"dead")], -1)
    assert not await codal_cache.get("old")
    monkeypatch.setattr(codal_cache, "MAX_BYTES", 15)
    await codal_cache.save([("a", b"one"), ("b", b"two")], 30)
    assert not await codal_cache.get("a")
    assert (await codal_cache.get("b"))[0] == b"two"


async def test_retry_after_rate_limit():
    app = Bourse()
    app.codal_letter = AsyncMock(side_effect=[
        dict(tracing_no=1, text="x"*4100), dict(tracing_no=2, tables=[{}]), UpstreamError("stop", status=429)
    ])
    batch = await app.codal_batch([1, 2, 3, 4])
    assert batch["retry"] == [3, 4] and batch["stopped"] == "rate_limited"
    assert [r["status"] for r in batch["results"]] == ["excerpt", "tables_available"]
    assert app.codal_letter.await_count == 3
