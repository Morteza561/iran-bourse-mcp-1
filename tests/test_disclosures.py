"""Regression cases for disclosures that previously returned Angular placeholders."""
import asyncio
import json

import httpx
import pytest

from iran_bourse_mcp import codal_reports as cr
from iran_bourse_mcp.api import TseApi
from iran_bourse_mcp.client import Http, UpstreamError


def form():
    fields = [
        {"Code": 1, "Caption": "مبلغ", "Value": "۰", "Unit": "2", "UnitList": [{"Value": "2", "Text": "میلیون ریال"}]},
        {"Code": 2, "Caption": "نسبت", "Value": "99", "IsUnknown": True},
        {"Code": 3, "DataType": 20, "Caption": "قبلی", "Value": "۱۲"},
    ]
    data = {"HeaderData": {"Result": {"TracingNo": 13}}, "FormData": {"Result": {"Fields": fields}}}
    return '<script>var clientDataSource = ' + json.dumps(data) + ';</script>{{ctrl.header}}<a id="hlNewVersion"> ( 14 ) </a>'


def test_disclosure_units_zero_unknown_and_links():
    out = cr.disclosure(form(), 13)
    assert "0 میلیون ریال" in out["text"] and "99" not in out["text"] and "{{" not in out["text"]
    assert out["disclosure"]["references"] == {"superseded_by": 14, "previous_tracing_no": 12}
    assert out["disclosure"]["fields"][1]["value"] is None


def test_hidden_alternate_warnings():
    html = '<div style="display: none"><div>تعلیق</div>لغو</div><input hidden><span hidden>خطا</span>شفاف سازی'
    assert cr.visible_text(html) == ("شفاف سازی", False)


def test_compare_identity_units_unknown_and_reason():
    from copy import deepcopy

    doc = cr.disclosure(form() + '<span id="ucNavigateToNextPrevLetter_lblCorrectionDesc">اصلاح مبلغ</span>')
    assert doc["disclosure"]["correction_reason"] == "اصلاح مبلغ"
    doc.update(tracing_no=13)
    doc["disclosure"].update(issuer="الف", form_code=17)
    prior = deepcopy(doc)
    prior["tracing_no"] = 12
    fields = prior["disclosure"]["fields"]
    fields[0]["unit"] = "ریال"
    fields[1]["unknown"] = False
    assert cr.compare_disclosures(prior, doc)["changed_fields"] == 2
    fields.append(fields[1])
    assert cr.compare_disclosures(prior, doc)["status"] == "ambiguous_fields"
    prior["disclosure"]["form_code"] = 18
    assert cr.compare_disclosures(prior, doc)["status"] == "different_forms"
    prior["disclosure"]["issuer"] = "ب"
    assert cr.compare_disclosures(prior, doc)["status"] == "unverified_issuer"


@pytest.mark.parametrize("bad", [
    "Object moved to here.", "{{ctrl.responseMessage}}", "var clientDataSource = {",
    "<html>partial", "var datasource = {}", "captcha", form().replace('"TracingNo": 13', '"TracingNo": 15'),
])
async def test_bad_pages_never_cached(bad, caplog, monkeypatch):
    monkeypatch.setenv("IRAN_BOURSE_CODAL_CLEARANCE", "0")
    http = Http(transport=httpx.MockTransport(lambda req: httpx.Response(200, text=bad)))
    api = TseApi(http)
    with pytest.raises(UpstreamError):
        await api.codal_page("/Reports/Decision.aspx?secret", tracing_no=13)
    assert not http._cache and "trace=13" in caplog.text and "secret" not in caplog.text
    assert bool(api._codal_blocked_until) == (bad == "captcha")
    await http.aclose()


async def test_coalesce_and_cache_disclosure():
    requests = []

    async def serve(req):
        requests.append(req)
        await asyncio.sleep(0)
        return httpx.Response(200, text=form())

    http = Http(transport=httpx.MockTransport(serve))
    api = TseApi(http)
    assert await asyncio.gather(*(api.codal_page("/Reports/Decision.aspx", tracing_no=13) for _ in range(3))) == [form()] * 3
    assert len(requests) == 1
    await http.aclose()


async def test_no_external_download_or_bad_pdf_cache():
    assert not cr.attachment_list("""<tr onclick="window.open('https://elsewhere/DownloadFile.aspx?id=1')"></tr>""")
    http = Http(transport=httpx.MockTransport(lambda req: httpx.Response(302, headers={"location": "https://elsewhere"})))
    api = TseApi(http)
    with pytest.raises(UpstreamError, match="302"):
        await api.codal_pdf("https://codal.ir/Reports/DownloadFile.aspx?id=123", 13)
    assert not http._cache
    await http.aclose()


async def test_list_then_read_without_extra_search(monkeypatch):
    from iran_bourse_mcp import server
    from iran_bourse_mcp.service import Bourse

    calls = []

    async def serve(req):
        calls.append(req.url.path)
        if req.url.host == "search.codal.ir":
            row = {"TracingNo": 13, "Url": "/Reports/Decision.aspx?x", "HasHtml": True}
            return httpx.Response(200, json={"Letters": [row]})
        return httpx.Response(200, text=form())

    b = Bourse(Http(transport=httpx.MockTransport(serve)))
    monkeypatch.setattr(server, "_service", b)
    await b.codal_filings()
    out = await b.codal_letter(13)
    assert "0 میلیون ریال" in out["text"] and len(calls) == 2
    await b.aclose()


async def test_mcp_image_block(monkeypatch):
    from iran_bourse_mcp import server

    async def render(*args):
        return {"pages": 2, "page": 1}, b"jpeg"

    monkeypatch.setattr(server.svc(), "codal_attachment", render)
    result = await server.mcp.call_tool("codal_attachment", {"tracing_no": 13, "index": 1})
    if isinstance(result, tuple):
        result = result[0]
    blocks = getattr(result, "content", result)
    assert json.loads(blocks[0].text)["pages"] == 2
    assert blocks[1].type == "image" and blocks[1].data == "anBlZw=="
