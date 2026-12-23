import importlib.util
import os
import sys
from types import SimpleNamespace

import pytest

# tool.py 含连字符路径无法直接包名导入，用 importlib 按路径加载
SPEC = importlib.util.spec_from_file_location(
    "tool", os.path.join(os.path.dirname(__file__), "..", "tool.py")
)
tool_mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool_mod)
Tools = tool_mod.Tools


def _user(apikey="", enabled=True):
    return {"valves": SimpleNamespace(zhihuiya_apikey=apikey, zhihuiya_enabled=enabled)}


def test_disabled_when_no_key():
    t = Tools()
    t.valves = Tools.Valves()  # zhihuiya_apikey 默认 ""
    enabled, key = t._zhihuiya_enabled_key(_user())
    assert enabled is False and key == ""


def test_enabled_with_admin_key():
    t = Tools()
    t.valves = Tools.Valves(zhihuiya_apikey="admin-key")
    enabled, key = t._zhihuiya_enabled_key(_user())
    assert enabled is True and key == "admin-key"


def test_user_key_overrides_admin():
    t = Tools()
    t.valves = Tools.Valves(zhihuiya_apikey="admin-key")
    enabled, key = t._zhihuiya_enabled_key(_user(apikey="user-key"))
    assert enabled is True and key == "user-key"


def test_user_switch_off_disables_even_with_key():
    t = Tools()
    t.valves = Tools.Valves(zhihuiya_apikey="admin-key")
    enabled, key = t._zhihuiya_enabled_key(_user(apikey="user-key", enabled=False))
    assert enabled is False


import json
from unittest.mock import AsyncMock, MagicMock, patch


def _fake_session(call_result):
    session = AsyncMock()
    session.initialize = AsyncMock()
    session.call_tool = AsyncMock(return_value=call_result)
    return session


def _text_content(payload):
    c = MagicMock()
    c.text = json.dumps(payload)
    return c


def _mcp_result(is_error, content):
    """Stand-in for mcp's CallToolResult across SDK majors.

    Sets BOTH the pre-2.0 camelCase `isError` and the 2.x snake_case
    `is_error`, mirroring how a real result object behaves on each major.
    Do not use a bare MagicMock here: it invents whichever name the code
    reads, so an attribute rename goes unnoticed.
    """
    return SimpleNamespace(is_error=is_error, isError=is_error, content=content)


@pytest.mark.asyncio
async def test_zhihuiya_call_parses_json_text():
    t = Tools()
    payload = {"success": True, "data": {"results": [{"paper_id": "p1"}]},
               "error_code": 0, "error_msg": ""}
    result = _mcp_result(False, [_text_content(payload)])
    session = _fake_session(result)

    with patch.object(tool_mod, "streamablehttp_client") as m_client, \
         patch.object(tool_mod, "ClientSession") as m_sess:
        m_client.return_value.__aenter__ = AsyncMock(return_value=("r", "w", None))
        m_client.return_value.__aexit__ = AsyncMock(return_value=False)
        m_sess.return_value.__aenter__ = AsyncMock(return_value=session)
        m_sess.return_value.__aexit__ = AsyncMock(return_value=False)

        out = await t._zhihuiya_call("search_literature", {"text": "x", "type": "all"}, "key123")

    assert out["success"] is True
    session.call_tool.assert_awaited_once()


@pytest.mark.asyncio
async def test_zhihuiya_call_raises_on_error_result():
    t = Tools()
    result = _mcp_result(
        True, [_text_content({"error_msg": "apikey not Pass and call failed!"})]
    )
    session = _fake_session(result)

    with patch.object(tool_mod, "streamablehttp_client") as m_client, \
         patch.object(tool_mod, "ClientSession") as m_sess:
        m_client.return_value.__aenter__ = AsyncMock(return_value=("r", "w", None))
        m_client.return_value.__aexit__ = AsyncMock(return_value=False)
        m_sess.return_value.__aenter__ = AsyncMock(return_value=session)
        m_sess.return_value.__aexit__ = AsyncMock(return_value=False)

        with pytest.raises(RuntimeError):
            await t._zhihuiya_call("search_literature", {"text": "x", "type": "all"}, "bad")


def test_map_paper_merges_search_and_bibliography():
    search_item = {
        "paper_id": "p1",
        "doi": "10.1/abc",
        "title": ["Some Title"],
        "author": ["Doe, John", "Roe, Jane"],
    }
    bib = {
        "publication_year": "2021",
        "publication": "Nature",
        "abstract": [{"lang": "EN", "text": "An abstract."}],
        "title": [{"lang": "EN", "text": "Some Title"}],
    }
    out = Tools._zhihuiya_map_paper(search_item, bib)
    assert out["title"] == "Some Title"
    assert out["authors"] == "Doe, John; Roe, Jane"
    assert out["published_date"] == "2021"
    assert out["abstract"] == "An abstract."
    assert out["paper_id"] == "p1"
    assert out["doi"] == "10.1/abc"
    assert out["source"] == "zhihuiya"
    assert out["pdf_url"] == ""
    assert out["citations"] == 0


def test_map_paper_handles_missing_bib_and_list_fields():
    search_item = {"paper_id": "p2", "title": ["T"], "author": []}
    out = Tools._zhihuiya_map_paper(search_item, None)
    assert out["title"] == "T"
    assert out["authors"] == ""
    assert out["abstract"] == ""
    assert out["published_date"] == ""


@pytest.mark.asyncio
async def test_zhihuiya_search_two_step_merges_abstract():
    t = Tools()
    search_resp = {
        "success": True,
        "data": {"results": [
            {"paper_id": "p1", "doi": "10.1/a", "title": ["T1"], "author": ["A"]},
            {"paper_id": "p2", "doi": "10.1/b", "title": ["T2"], "author": ["B"]},
        ]},
    }
    bib_resp = {
        "success": True,
        "data": [
            {"paper_id": "p1", "abstract": [{"lang": "EN", "text": "abs1"}],
             "publication_year": "2020"},
            {"paper_id": "p2", "abstract": [{"lang": "EN", "text": "abs2"}],
             "publication_year": "2021"},
        ],
    }
    calls = []

    async def fake_call(tool_name, args, key, timeout=30):
        calls.append((tool_name, args))
        return search_resp if tool_name == "search_literature" else bib_resp

    t._zhihuiya_call = fake_call
    papers = await t._zhihuiya_search("CRISPR", 2, "key")

    assert [c[0] for c in calls] == ["search_literature", "literature_bibliography"]
    # bibliography 批量一次调用，逗号分隔
    assert calls[1][1]["paper_id"] == "p1,p2"
    assert len(papers) == 2
    assert papers[0]["abstract"] == "abs1"
    assert papers[1]["abstract"] == "abs2"
    assert all(p["source"] == "zhihuiya" for p in papers)


@pytest.mark.asyncio
async def test_zhihuiya_search_skips_bibliography_when_no_ids():
    t = Tools()

    async def fake_call(tool_name, args, key, timeout=30):
        return {"success": True, "data": {"results": []}}

    t._zhihuiya_call = fake_call
    papers = await t._zhihuiya_search("nothing", 5, "key")
    assert papers == []


@pytest.mark.asyncio
async def test_search_papers_merges_zhihuiya_branch():
    t = Tools()
    t.valves = Tools.Valves(zhihuiya_apikey="k")

    backend = {"papers": [{"title": "X", "authors": "a", "published_date": "2020",
                            "source": "arxiv", "paper_id": "1", "doi": "",
                            "citations": 3, "pdf_url": "", "url": "", "abstract": "aa"}],
               "source_results": {"arxiv": 1}, "errors": {}}

    async def fake_zh_search(query, limit, key):
        return [{"title": "Z", "authors": "z", "published_date": "2021",
                 "abstract": "zz", "paper_id": "zp", "doi": "10.1/z",
                 "source": "zhihuiya", "pdf_url": "", "citations": 0, "url": ""}]

    t._papers_call = lambda *a, **k: backend
    t._zhihuiya_search = fake_zh_search

    out = json.loads(await t.search_papers("q", sources="google_scholar,zhihuiya",
                                           __user__=_user()))
    assert out["source_results"]["zhihuiya"] == 1
    sources = {p["source"] for p in out["papers"]}
    assert "zhihuiya" in sources and "arxiv" in sources


@pytest.mark.asyncio
async def test_search_papers_zhihuiya_failure_isolated():
    t = Tools()
    t.valves = Tools.Valves(zhihuiya_apikey="k")
    backend = {"papers": [], "source_results": {"arxiv": 0}, "errors": {}}

    async def boom(query, limit, key):
        raise RuntimeError("智慧芽连接失败: 401")

    t._papers_call = lambda *a, **k: backend
    t._zhihuiya_search = boom

    out = json.loads(await t.search_papers("q", sources="google_scholar,zhihuiya",
                                           __user__=_user()))
    assert "zhihuiya" in out["errors"]
    assert out["source_results"]["zhihuiya"] == 0


@pytest.mark.asyncio
async def test_search_papers_zhihuiya_not_called_when_disabled():
    t = Tools()
    t.valves = Tools.Valves()  # 无 key
    called = []

    async def fake_zh_search(query, limit, key):
        called.append(1)
        return []

    t._papers_call = lambda *a, **k: {"papers": [], "source_results": {}, "errors": {}}
    t._zhihuiya_search = fake_zh_search

    out = json.loads(await t.search_papers("q", sources="zhihuiya", __user__=_user()))
    assert called == []
    assert "zhihuiya" not in out["source_results"]


@pytest.mark.asyncio
async def test_read_paper_zhihuiya_returns_abstract():
    t = Tools()
    t.valves = Tools.Valves(zhihuiya_apikey="k")
    bib = {"success": True, "data": [{
        "paper_id": "p1",
        "title": [{"lang": "EN", "text": "T"}],
        "abstract": [{"lang": "EN", "text": "Full abstract text."}],
        "publication": "Nature", "publication_year": "2021",
    }]}

    async def fake_call(tool_name, args, key, timeout=30):
        assert tool_name == "literature_bibliography"
        return bib

    t._zhihuiya_call = fake_call
    out = await t.read_paper(source="zhihuiya", paper_id="p1", __user__=_user())
    assert "Full abstract text." in out


@pytest.mark.asyncio
async def test_read_paper_zhihuiya_no_key_returns_hint():
    t = Tools()
    t.valves = Tools.Valves()  # 无 key
    out = json.loads(await t.read_paper(source="zhihuiya", paper_id="p1",
                                        __user__=_user()))
    assert "error" in out


@pytest.mark.asyncio
async def test_read_paper_zhihuiya_noabstract_keeps_specific_error():
    t = Tools()
    t.valves = Tools.Valves(zhihuiya_apikey="k")

    async def fake_call(tool_name, args, key, timeout=30):
        return {"success": True, "data": [{"paper_id": "p1", "abstract": []}]}

    def boom_mcp(*a, **k):
        raise AssertionError("mcpo must not be called for zhihuiya")

    t._zhihuiya_call = fake_call
    t._papers_call = boom_mcp  # prove no wasted backend call
    out = json.loads(await t.read_paper(source="zhihuiya", paper_id="p1",
                                        __user__=_user()))
    assert "智慧芽无可用 abstract" in out.get("error", "")


@pytest.mark.asyncio
async def test_zhihuiya_call_redacts_apikey_in_error():
    t = Tools()
    with patch.object(tool_mod, "streamablehttp_client") as m_client:
        m_client.side_effect = RuntimeError(
            "httpx.ConnectError: https://connect.zhihuiya.com/eba075/mcp?apikey=secret123"
        )
        with pytest.raises(RuntimeError) as exc:
            await t._zhihuiya_call("search_literature", {"text": "x"}, "secret123")
    msg = str(exc.value)
    assert "apikey=***" in msg
    assert "secret123" not in msg


@pytest.mark.asyncio
async def test_search_papers_keeps_zhihuiya_when_backend_fails():
    t = Tools()
    t.valves = Tools.Valves(zhihuiya_apikey="k")

    def boom_mcp(*a, **k):
        raise RuntimeError("后端 search_papers 挂了")

    async def fake_zh_search(query, limit, key):
        return [{"title": "Z", "authors": "z", "published_date": "2021",
                 "abstract": "zz", "paper_id": "zp", "doi": "10.1/z",
                 "source": "zhihuiya", "pdf_url": "", "citations": 0, "url": ""}]

    t._papers_call = boom_mcp
    t._zhihuiya_search = fake_zh_search

    out = json.loads(await t.search_papers("q", sources="google_scholar,zhihuiya",
                                           __user__=_user()))
    assert "backend" in out["errors"]
    assert out["source_results"]["zhihuiya"] == 1
    assert {p["source"] for p in out["papers"]} == {"zhihuiya"}


@pytest.mark.asyncio
async def test_zhihuiya_search_degrades_when_bibliography_fails():
    t = Tools()
    search_resp = {
        "success": True,
        "data": {"results": [
            {"paper_id": "p1", "doi": "10.1/a", "title": ["T1"], "author": ["A"]},
        ]},
    }

    async def fake_call(tool_name, args, key, timeout=30):
        if tool_name == "search_literature":
            return search_resp
        raise RuntimeError("literature_bibliography 富化失败")

    t._zhihuiya_call = fake_call
    papers = await t._zhihuiya_search("CRISPR", 2, "key")

    assert len(papers) == 1
    assert papers[0]["paper_id"] == "p1"
    assert papers[0]["title"] == "T1"
    assert papers[0]["abstract"] == ""


@pytest.mark.asyncio
async def test_zhihuiya_call_uses_custom_url():
    t = Tools()
    payload = {"status": "success", "data": {"docs": []}}
    result = _mcp_result(False, [_text_content(payload)])
    session = _fake_session(result)
    captured = {}

    def fake_client(url):
        captured["url"] = url
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=("r", "w", None))
        cm.__aexit__ = AsyncMock(return_value=False)
        return cm

    with patch.object(tool_mod, "streamablehttp_client", side_effect=fake_client), \
         patch.object(tool_mod, "ClientSession") as m_sess:
        m_sess.return_value.__aenter__ = AsyncMock(return_value=session)
        m_sess.return_value.__aexit__ = AsyncMock(return_value=False)
        await t._zhihuiya_call("search_patent", {"semantic_query": "x"}, "KEY9",
                               url=Tools._PATSNAP_MCP_URL)

    assert captured["url"] == "https://connect.zhihuiya.com/2b0355/logic-mcp?apikey=KEY9"


def test_patsnap_url_constant_distinct_from_zhihuiya():
    assert "2b0355/logic-mcp" in Tools._PATSNAP_MCP_URL
    assert "eba075" in Tools._ZHIHUIYA_MCP_URL


def test_patsnap_map_patent_full():
    doc = {
        "patent_number": "US11530424B1", "title": "CRISPR system",
        "ipc": "C12N15/90", "legal_status": "active",
        "application_date": 20190930, "publication_date": 20221220,
        "cited_count": 5, "jurisdiction": "US",
        "assignees": ["UNIV A", "UNIV B"], "inventors": ["DOE, J."],
        "url": "https://eureka...", "view_url": "https://analytics...",
    }
    out = Tools._patsnap_map_patent(doc)
    assert out["patent_number"] == "US11530424B1"
    assert out["title"] == "CRISPR system"
    assert out["legal_status"] == "active"
    assert out["application_date"] == "20190930"
    assert out["publication_date"] == "20221220"
    assert out["cited_count"] == 5
    assert out["assignees"] == "UNIV A; UNIV B"
    assert out["inventors"] == "DOE, J."
    assert out["jurisdiction"] == "US"
    assert out["url"] == "https://eureka..."


def test_patsnap_map_patent_missing_fields():
    out = Tools._patsnap_map_patent({"patent_number": "X1"})
    assert out["patent_number"] == "X1"
    assert out["title"] == "" and out["assignees"] == ""
    assert out["application_date"] == "" and out["cited_count"] == 0


@pytest.mark.asyncio
async def test_search_patents_disabled_no_key():
    t = Tools()
    t.valves = Tools.Valves()  # 无 key
    out = json.loads(await t.search_patents("x", __user__=_user()))
    assert "error" in out


@pytest.mark.asyncio
async def test_read_patent_disabled_no_key():
    t = Tools()
    t.valves = Tools.Valves()  # 无 key
    out = json.loads(await t.read_patent("US1", __user__=_user()))
    assert "error" in out


def test_variants_strip_quotes_and_boolean():
    v = tool_mod._make_query_variants('"early signal drop" glucose sensor OR biosensor')
    assert v["original"] == '"early signal drop" glucose sensor OR biosensor'
    assert '"' not in v["core"]
    # 布尔运算符（任意大小写）都被剥离，且不误伤其它词
    tokens = v["core"].split()
    assert "or" not in tokens and "and" not in tokens and "not" not in tokens
    assert "early signal drop" in v["core"] and "glucose" in v["core"] and "biosensor" in v["core"]
    # 不误伤含 or/and 子串的词
    v2 = tool_mod._make_query_variants("sensor and standard")
    assert "sensor" in v2["core"].split() and "standard" in v2["core"].split()
    assert "and" not in v2["core"].split()


def test_variants_strip_en_noise_words():
    v = tool_mod._make_query_variants("what are the latest advances in glucose biosensor")
    core = v["core"].lower()
    for noise in ("what", "are", "the", "latest", "advances", "in"):
        assert f" {noise} " not in f" {core} "
    assert "glucose" in core and "biosensor" in core


def test_variants_chinese_noise_and_cjk():
    v = tool_mod._make_query_variants("最新的葡萄糖传感器怎么样")
    assert "最新" not in v["core"] and "怎么样" not in v["core"]
    assert "葡萄糖" in v["core"] and "传感器" in v["core"]


def test_variants_no_change_when_clean():
    v = tool_mod._make_query_variants("electropolymerization glucose sensor")
    assert v["core"] == "electropolymerization glucose sensor"
    assert v["original"] == v["core"]


def test_variants_all_noise_falls_back_to_original():
    v = tool_mod._make_query_variants("what are the")
    assert v["core"]  # 非空
    assert isinstance(v["core"], str)


def test_source_groups():
    assert tool_mod.LITERAL_SOURCES == frozenset({"zhihuiya", "doaj"})
    assert "hal" in tool_mod.DIRECT_SOURCES and "zhihuiya" in tool_mod.DIRECT_SOURCES
    assert "pubmed" in tool_mod.DIRECT_SOURCES and "pmc" in tool_mod.DIRECT_SOURCES


@pytest.mark.asyncio
async def test_hal_search_maps_fields():
    t = Tools()
    hal_resp = {"response": {"docs": [{
        "halId_s": "hal-001", "title_s": ["Glucose Biosensor"],
        "authFullName_s": ["Doe J.", "Roe K."], "abstract_s": ["An abstract."],
        "doiId_s": "10.1/hal", "publicationDateY_i": 2021,
        "fileMain_s": "https://hal/x.pdf", "uri_s": "https://hal/record",
    }]}}
    fake = MagicMock()
    fake.json.return_value = hal_resp
    fake.raise_for_status = MagicMock()

    with patch.object(tool_mod.requests, "get", return_value=fake) as mget:
        papers = await t._hal_search("glucose biosensor", 3)
    assert mget.called
    p = papers[0]
    assert p["paper_id"] == "hal:hal-001"
    assert p["title"] == "Glucose Biosensor"
    assert p["authors"] == "Doe J.; Roe K."
    assert p["published_date"] == "2021"
    assert p["doi"] == "10.1/hal"
    assert p["pdf_url"] == "https://hal/x.pdf"
    assert p["source"] == "hal"


@pytest.mark.asyncio
async def test_hal_search_error_raises():
    t = Tools()
    with patch.object(tool_mod.requests, "get", side_effect=Exception("conn fail")):
        with pytest.raises(RuntimeError):
            await t._hal_search("x", 3)


@pytest.mark.asyncio
async def test_search_papers_splits_literal_vs_semantic():
    t = Tools()
    t.valves = Tools.Valves()
    backend_calls = []

    def fake_mcp(tool, args, timeout=180):
        backend_calls.append(dict(args))
        return {"papers": [], "source_results": {}, "errors": {}}

    async def fake_hal(q, limit):
        return [{"title": "H", "authors": "", "published_date": "2020",
                 "abstract": "", "paper_id": "hal:1", "doi": "",
                 "source": "hal", "pdf_url": "", "citations": 0, "url": ""}]

    t._papers_call = fake_mcp
    t._hal_search = fake_hal
    # doaj(字面) + google_scholar(语义) + hal(直连) + zhihuiya 未启用
    out = json.loads(await t.search_papers(
        '"early signal drop" glucose sensor OR biosensor',
        sources="doaj,google_scholar,hal", __user__=_user()))
    # core!=original → 后端应被调两次：一次 original(语义 google_scholar)，一次 core(字面 doaj)
    queries = sorted(c["query"] for c in backend_calls)
    srcs = sorted(c["sources"] for c in backend_calls)
    assert len(backend_calls) == 2
    assert any('"early signal drop"' in c["query"] for c in backend_calls)  # original
    assert any('OR' not in c["query"] and '"' not in c["query"] for c in backend_calls)  # core
    # hal 走直连，不进后端 sources
    assert all("hal" not in c["sources"] for c in backend_calls)
    assert out["source_results"]["hal"] == 1


@pytest.mark.asyncio
async def test_search_papers_single_call_when_core_equals_original():
    t = Tools()
    t.valves = Tools.Valves()
    calls = []
    t._papers_call = lambda tool, args, timeout=180: (calls.append(dict(args)), {"papers": [], "source_results": {}, "errors": {}})[1]
    await t.search_papers("glucose biosensor", sources="google_scholar,doaj", __user__=_user())
    # 无引号/布尔/噪声 → core==original → 只调一次后端
    assert len(calls) == 1
    assert calls[0]["query"] == "glucose biosensor"


@pytest.mark.asyncio
async def test_search_papers_passes_biorxiv_category():
    """biorxiv/medrxiv 已直连（v2.9）：category 透传给 _rxiv_search，后端不被调用。"""
    t = Tools()
    t.valves = Tools.Valves()
    calls = []
    t._papers_call = lambda tool, args, timeout=180: (calls.append(dict(args)), {"papers": [], "source_results": {}, "errors": {}})[1]
    seen = {}

    async def fake_rxiv(server, category, limit):
        seen[server] = category
        return []
    t._rxiv_search = fake_rxiv

    await t.search_papers("glucose", sources="biorxiv,medrxiv",
                          biorxiv_category="biochemistry",
                          medrxiv_category="epidemiology", __user__=_user())
    assert seen == {"biorxiv": "biochemistry", "medrxiv": "epidemiology"}
    assert calls == []  # 纯直连，不调后端


@pytest.mark.asyncio
async def test_all_mode_rxiv_requires_category():
    """all 模式下 biorxiv/medrxiv 不传 category 不启用（全学科浏览=噪声）。"""
    t = Tools()
    t.valves = Tools.Valves()
    t._papers_call = lambda tool, args, timeout=180: {"papers": [], "source_results": {}, "errors": {}}
    seen = []

    async def fake_rxiv(server, category, limit):
        seen.append(server)
        return []
    t._rxiv_search = fake_rxiv

    def boom(url, params=None, headers=None, timeout=None, **_):
        raise ConnectionError("no network in test")
    monkey = pytest.MonkeyPatch()
    monkey.setattr(tool_mod.requests, "get", boom)
    await t.search_papers("glucose", sources="all", __user__=_user())
    monkey.undo()
    assert seen == []  # 无 category → 两个 rxiv 都不启用


@pytest.mark.asyncio
async def test_hal_search_skips_empty_title_and_id():
    t = Tools()
    hal_resp = {"response": {"docs": [
        {"halId_s": "", "title_s": ["No Id"]},                       # 空 id → 跳过
        {"halId_s": "hal-2", "title_s": []},                          # 空 title → 跳过
        {"halId_s": "hal-3", "title_s": ["Good"], "authFullName_s": ["A"],
         "abstract_s": ["part1", "part2"], "doiId_s": ["10.1/x", "10.1/y"],
         "publicationDateY_i": 2022, "fileMain_s": "", "uri_s": ""},
    ]}}
    fake = MagicMock(); fake.json.return_value = hal_resp; fake.raise_for_status = MagicMock()
    with patch.object(tool_mod.requests, "get", return_value=fake):
        papers = await t._hal_search("q", 5)
    assert len(papers) == 1
    assert papers[0]["paper_id"] == "hal:hal-3"
    assert papers[0]["abstract"] == "part1 part2"   # 多段拼接
    assert papers[0]["doi"] == "10.1/x"             # list 取首


@pytest.mark.asyncio
async def test_search_papers_all_mode_excludes_direct_sources():
    t = Tools()
    t.valves = Tools.Valves()
    calls = []
    t._papers_call = lambda tool, args, timeout=180: (calls.append(dict(args)), {"papers": [], "source_results": {}, "errors": {}})[1]
    async def fake_hal(q, limit):
        return []
    t._hal_search = fake_hal

    def boom(url, params=None, headers=None, timeout=None, **_):
        raise ConnectionError("no network in test")
    monkey = pytest.MonkeyPatch()
    monkey.setattr(tool_mod.requests, "get", boom)
    await t.search_papers("glucose biosensor", sources="all", __user__=_user())
    monkey.undo()
    # 后端 sources 不得是裸 "all"（后端 "all" 隐含 hal 等直连源），也不得含直连源
    assert calls, "all_mode 应有后端调用"
    for c in calls:
        assert c["sources"] != "all", "后端不得收到裸 all"
        for direct in ("hal", "zhihuiya", "patsnap"):
            assert direct not in {s.strip() for s in c["sources"].split(",")}


@pytest.mark.asyncio
async def test_all_mode_split_gives_literal_sources_core():
    t = Tools(); t.valves = Tools.Valves()
    calls = []
    t._papers_call = lambda tool, args, timeout=180: (calls.append(dict(args)), {"papers": [], "source_results": {}, "errors": {}})[1]
    async def fake_hal(q, limit): return []
    t._hal_search = fake_hal

    def boom(url, params=None, headers=None, timeout=None, **_):
        raise ConnectionError("no network in test")
    monkey = pytest.MonkeyPatch()
    monkey.setattr(tool_mod.requests, "get", boom)
    # 长自然语言 → core!=original → all_mode 拆分
    await t.search_papers("what are the latest advances in zero knowledge proof systems",
                          sources="all", __user__=_user())
    monkey.undo()
    assert len(calls) == 2
    by_q = {c["query"]: c["sources"] for c in calls}
    core_q = [q for q in by_q if "latest" not in q and "what" not in q][0]
    orig_q = [q for q in by_q if q != core_q][0]
    # 字面组用 core，且只含 doaj（后端仅剩的字面源）
    lit_srcs = set(by_q[core_q].split(","))
    assert lit_srcs == {"doaj"}
    # 语义组用 original，且不含 doaj；v2.9 起 semantic/openalex/crossref/
    # europepmc/core/iacr/biorxiv/medrxiv 均已直连，不进后端
    sem_srcs = set(by_q[orig_q].split(","))
    assert sem_srcs == {"google_scholar", "ssrn", "unpaywall", "citeseerx", "base", "acm"}
    assert "hal" not in sem_srcs  # 直连源不进后端


@pytest.mark.asyncio
async def test_direct_only_sources_skip_backend():
    t = Tools(); t.valves = Tools.Valves()
    calls = []
    t._papers_call = lambda tool, args, timeout=180: (calls.append(dict(args)), {"papers": [], "source_results": {}, "errors": {}})[1]
    async def fake_hal(q, limit): return []
    t._hal_search = fake_hal
    await t.search_papers("glucose biosensor", sources="hal", __user__=_user())
    assert calls == []  # 只请直连源 → 不调后端


def test_default_sources_exclude_biorxiv_medrxiv():
    """biorxiv/medrxiv 已移出默认源（学科近30天浏览，非关键词检索，避免误导）。"""
    ds = Tools.UserValves().default_sources
    tokens = {s.strip() for s in ds.split(",")}
    assert "biorxiv" not in tokens and "medrxiv" not in tokens
    # 主力检索源仍在
    for keep in ("arxiv", "pubmed", "semantic", "openalex", "hal"):
        assert keep in tokens


def test_default_sources_include_zenodo_not_ieee():
    """zenodo 已加入默认源（v2.5.3 直连修复）；ieee/firecrawl 在默认列表但配 key/url 才启用。"""
    ds = Tools.UserValves().default_sources
    tokens = {s.strip() for s in ds.split(",")}
    assert "zenodo" in tokens      # 直连修复后可用，加入默认
    assert "ieee" in tokens        # 默认列表成员；未配 key 时静默跳过（want_ieee 双条件）
    assert "firecrawl" in tokens   # 默认列表成员；未配 firecrawl_base_url 时静默跳过
    assert "dblp" in tokens        # 直连修复后仍在默认
    assert "pubmed" in tokens and "pmc" in tokens  # v2.6 直连（绕后端无 timeout 挂起 bug）


def test_distill_core_terms_truncates_long_query():
    q = "initiated chemical vapor deposition iCVD conformal polymer film room temperature biosensor coating"
    core = tool_mod._make_query_variants(q)["core"]
    d = tool_mod._distill_core_terms(core, max_terms=5)
    assert len(d.split()) <= 5
    # 专业词（长词/缩写）应保留
    assert "deposition" in d or "icvd" in d or "chemical" in d
    # 泛化词被砍
    for g in ("coating", "film", "sensor", "room", "temperature", "conformal"):
        assert g not in d.split()


def test_distill_core_terms_short_query_unchanged():
    core = "glucose biosensor"
    assert tool_mod._distill_core_terms(core, max_terms=5) == "glucose biosensor"


def test_distill_preserves_order_and_no_dup():
    core = "plasma polymerization room temperature conformal thin film biomedical coating"
    d = tool_mod._distill_core_terms(core, max_terms=5)
    toks = d.split()
    assert len(toks) == len(set(toks))  # 无重复
    core_toks = core.split()
    idx = [core_toks.index(t) for t in toks]
    assert idx == sorted(idx)  # 原顺序保持


@pytest.mark.asyncio
async def test_search_papers_adds_query_adapted_hint():
    t = Tools(); t.valves = Tools.Valves()
    t._papers_call = lambda tool, args, timeout=180: {"papers": [], "source_results": {}, "errors": {}}
    async def fake_zh(q, limit, key):
        return []
    t._zhihuiya_search = fake_zh
    t2_valves = _user(apikey="k")
    t.valves = Tools.Valves(zhihuiya_apikey="k")
    long_q = "what are the latest advances in initiated chemical vapor deposition iCVD conformal polymer film coating sensor"
    out = json.loads(await t.search_papers(long_q, sources="zhihuiya,doaj,google_scholar", __user__=_user()))
    assert "query_adapted" in out
    # 字面源的查询应被截断到 ≤5 词
    for s, qq in out["query_adapted"].items():
        assert len(qq.split()) <= 5


# ---------------- NCBI 直连（pubmed/pmc，v2.6）----------------

_ESEARCH_XML = """<?xml version="1.0"?>
<eSearchResult><Count>2</Count><IdList><Id>111</Id><Id>222</Id></IdList></eSearchResult>"""

_EFETCH_XML = """<?xml version="1.0"?>
<PubmedArticleSet>
<PubmedArticle>
  <MedlineCitation>
    <PMID>111</PMID>
    <Article>
      <ArticleTitle>Continuous <i>glucose</i> monitoring sensor biofouling</ArticleTitle>
      <AuthorList><Author><LastName>Smith</LastName><Initials>J</Initials></Author></AuthorList>
      <Abstract><AbstractText>In vivo biofouling <b>degrades</b> sensor signal.</AbstractText></Abstract>
      <Journal><JournalIssue><PubDate><Year>2021</Year></PubDate></JournalIssue></Journal>
    </Article>
  </MedlineCitation>
  <PubmedData><ArticleIdList>
    <ArticleId IdType="pubmed">111</ArticleId>
    <ArticleId IdType="doi">10.1000/xyz111</ArticleId>
    <ArticleId IdType="pmc">PMC999</ArticleId>
  </ArticleIdList></PubmedData>
</PubmedArticle>
<PubmedArticle>
  <MedlineCitation>
    <PMID>222</PMID>
    <Article>
      <ArticleTitle>Second paper</ArticleTitle>
      <Abstract><AbstractText>abstract two</AbstractText></Abstract>
    </Article>
  </MedlineCitation>
  <PubmedData><ArticleIdList><ArticleId IdType="pubmed">222</ArticleId></ArticleIdList></PubmedData>
</PubmedArticle>
</PubmedArticleSet>"""


class _FakeResp:
    def __init__(self, content, status=200):
        self.content = content.encode()
        self.status_code = status
    def raise_for_status(self):
        if self.status_code >= 400:
            import requests as _rq
            raise _rq.exceptions.HTTPError(f"HTTP {self.status_code}")


def _fake_eutils_get(url, params=None, headers=None, timeout=None):
    """模拟 eutils：esearch 返回 2 个 id，efetch 返回 2 篇文章。"""
    assert url.startswith("http://eutils.ncbi.nlm.nih.gov/")  # 必须走 HTTP 而非 HTTPS
    assert timeout == 20
    if "esearch" in url:
        return _FakeResp(_ESEARCH_XML)
    return _FakeResp(_EFETCH_XML)


@pytest.mark.asyncio
async def test_pubmed_search_direct_parses_results():
    t = Tools(); t.valves = Tools.Valves()
    monkey = pytest.MonkeyPatch()
    monkey.setattr(tool_mod.requests, "get", _fake_eutils_get)
    papers = await t._pubmed_search("glucose sensor", 5)
    monkey.undo()
    assert len(papers) == 2
    p = papers[0]
    assert p["source"] == "pubmed"
    assert p["paper_id"] == "pubmed:111"
    assert p["doi"] == "10.1000/xyz111"
    assert p["pdf_url"].endswith("PMC999/pdf/")
    assert "glucose" in p["title"] and "<i>" not in p["title"]  # 子标签文本已拼接
    assert p["authors"] == "Smith J"
    assert p["published_date"] == "2021"
    assert "biofouling" in p["abstract"] and "<b>" not in p["abstract"]
    # 第二篇无 PMCID → 无 pdf_url，但保留
    assert papers[1]["paper_id"] == "pubmed:222"
    assert papers[1]["pdf_url"] == ""


@pytest.mark.asyncio
async def test_pmc_search_direct_uses_pmcid():
    t = Tools(); t.valves = Tools.Valves()
    monkey = pytest.MonkeyPatch()

    jats = """<?xml version="1.0"?>
<pmc-articleset>
<article><front><article-meta>
  <article-id pub-id-type="pmcid">PMC13437042</article-id>
  <article-id pub-id-type="doi">10.1093/rb/rbae001</article-id>
  <title-group><article-title>Implantable <italic>glucose</italic> sensors: biofouling</article-title></title-group>
  <contrib-group><contrib contrib-type="author"><name><surname>Wang</surname><given-names>Li</given-names></name></contrib></contrib-group>
  <abstract><p>In vivo biofouling limits CGM lifetime.</p></abstract>
  <pub-date><year>2024</year></pub-date>
</article-meta></front></article>
<article><front><article-meta>
  <article-id pub-id-type="doi">10.x/no-pmc</article-id>
  <title-group><article-title>no pmcid should be skipped</article-title></title-group>
</article-meta></front></article>
</pmc-articleset>"""

    def fake_get(url, params=None, headers=None, timeout=None):
        if "esearch" in url:
            return _FakeResp(_ESEARCH_XML)
        return _FakeResp(jats)

    monkey.setattr(tool_mod.requests, "get", fake_get)
    papers = await t._pmc_search("glucose sensor", 5)
    monkey.undo()
    assert len(papers) == 1  # 无 PMCID 的第二篇被跳过
    p = papers[0]
    assert p["source"] == "pmc"
    assert p["paper_id"] == "pmc:PMC13437042"
    assert p["doi"] == "10.1093/rb/rbae001"
    assert "pmc/articles/PMC13437042" in p["url"]
    assert p["pdf_url"].endswith("PMC13437042/pdf/")
    assert "glucose" in p["title"] and "<italic>" not in p["title"]
    assert p["authors"] == "Wang Li"
    assert p["published_date"] == "2024"


@pytest.mark.asyncio
async def test_pubmed_not_sent_to_backend():
    """pubmed/pmc 是直连源：不进后端 sources，后端批次不含它们。"""
    t = Tools(); t.valves = Tools.Valves()
    calls = []
    t._papers_call = lambda tool, args, timeout=180: (calls.append(dict(args)), {"papers": [], "source_results": {}, "errors": {}})[1]
    t._pubmed_search = lambda q, n, u=None: _async_ret([_paper_pubmed()])
    t._pmc_search = lambda q, n, u=None: _async_ret([])
    out = json.loads(await t.search_papers("glucose sensor biofouling", sources="google_scholar,pubmed,pmc"))
    assert calls, "google_scholar 应走后端"
    for c in calls:
        assert "pubmed" not in c["sources"] and "pmc" not in c["sources"]
    assert out["source_results"].get("pubmed") == 1
    assert any(p["paper_id"] == "pubmed:111" for p in out["papers"])


def _paper_pubmed():
    return {"title": "x", "authors": "", "published_date": "", "abstract": "",
            "paper_id": "pubmed:111", "doi": "", "source": "pubmed", "pdf_url": "",
            "citations": 0, "url": ""}


async def _async_ret(v):
    return v


# ---------------- read_paper fallback 链（v2.7）----------------

def test_normalize_read_source_pmid_prefix():
    t = Tools()
    src, pid = t._normalize_read_source("firecrawl", "pmid:40403180")
    assert src == "pubmed" and pid == "40403180"

def test_normalize_read_source_arxiv_prefix():
    t = Tools()
    src, pid = t._normalize_read_source("tavily", "arxiv:2010.03192")
    assert src == "arxiv" and pid == "2010.03192"

def test_normalize_read_source_unknown_prefix_passthrough():
    t = Tools()
    src, pid = t._normalize_read_source("firecrawl", "web:xyz")
    assert src == "web" and pid == "xyz"
    # 无前缀原样
    src2, pid2 = t._normalize_read_source("openalex", "W4384820579")
    assert src2 == "openalex" and pid2 == "W4384820579"


def test_is_unsupported_msg_detects_metadata_only():
    # 后端 crossref/pubmed 的"不支持"提示（>200 字符、含特征词）必须判为不支持
    crossref_msg = ("CrossRef papers cannot be read directly through this tool. "
                    "CrossRef is a citation database that provides metadata about academic papers. "
                    "Only metadata and abstracts are available through CrossRef's API. "
                    "To access the full text, please use the paper's DOI or URL.")
    pubmed_msg = ("PubMed papers cannot be read directly through this tool. "
                  "Only metadata and abstracts are available through PubMed's API. "
                  "Please use the paper's DOI or URL to access the full text online.")
    assert Tools._is_unsupported_msg(crossref_msg) is True
    assert Tools._is_unsupported_msg(pubmed_msg) is True
    # 真实全文（长、无特征词）不判为不支持
    real = ("Introduction " + "lorem ipsum dolor sit amet " * 300)
    assert Tools._is_unsupported_msg(real) is False


def test_is_web_junk():
    t = Tools()
    assert t._is_web_junk("") is True
    assert t._is_web_junk("short") is True
    assert t._is_web_junk("Just a moment... " + "x" * 600) is True
    assert t._is_web_junk("# Real Title\n\n" + ("content body " * 100)) is False


@pytest.mark.asyncio
async def test_read_paper_pubmed_falls_back_to_jina():
    """pubmed 后端仅元数据提示 → 必须降级到网页抓取，不返回提示文本。"""
    t = Tools(); t.valves = Tools.Valves()
    # 后端 read_pubmed_paper 返回"不支持"提示
    t._papers_call = lambda *a, **k: ("PubMed papers cannot be read directly through this tool. "
                                   "Only metadata and abstracts are available through PubMed's API. "
                                   "Please use the paper's DOI or URL to access the full text online.")
    async def fake_web(url, u=None):
        assert "pubmed.ncbi.nlm.nih.gov/40403180" in url
        return "jina", "# Title\n\n" + ("abstract content " * 60)
    t._web_read_fallback = fake_web
    out = await t.read_paper(source="pubmed", paper_id="40403180", __user__={})
    assert out.startswith("[经 jina 网页抓取全文")
    assert "cannot be read directly" not in out


@pytest.mark.asyncio
async def test_read_paper_crossref_doi_uses_unpaywall_then_web():
    """crossref（DOI）无 pdf_url：Unpaywall OA 链接非 PDF 时回退网页抓取 OA 链接。"""
    t = Tools(); t.valves = Tools.Valves()
    t._papers_call = lambda *a, **k: ("CrossRef papers cannot be read directly through this tool. "
                                   "Only metadata and abstracts are available.")
    t._resolve_oa_pdf = lambda doi: _async_ret("https://www.sciencedirect.com/science/article/pii/X/pdf")
    # OA PDF 下载失败（非 PDF）
    def boom_get(*a, **k):
        raise RuntimeError("not pdf")
    monkey = pytest.MonkeyPatch()
    monkey.setattr(tool_mod.requests, "get", boom_get)
    seen = {}
    async def fake_web(url, u=None):
        seen["url"] = url
        return "firecrawl", "# Paper\n\n" + ("full text " * 80)
    t._web_read_fallback = fake_web
    out = await t.read_paper(source="crossref", paper_id="10.1016/j.x.2020.1", __user__={})
    monkey.undo()
    assert seen["url"].endswith("/pdf")  # 抓的是 OA 链接而非 doi.org
    assert out.startswith("[经 firecrawl 网页抓取 OA 全文")


# ---------- v2.9.17：上游 v3 接口迁移（search_patent/fetch_patent）+ 错误解包 ----------

def _taskgroup_of(exc: BaseException) -> BaseException:
    """构造与 mcp 客户端一致的嵌套 ExceptionGroup 包装（模拟线上真实形态）。"""
    return ExceptionGroup("unhandled errors in a TaskGroup", [
        ExceptionGroup("unhandled errors in a TaskGroup", [exc])
    ])


@pytest.mark.asyncio
async def test_zhihuiya_call_unwraps_taskgroup_to_real_error():
    """鉴权失败时 mcp 客户端抛嵌套 ExceptionGroup；错误信息必须露出真实原因
    （apikey auth error!），而不是无信息的 "unhandled errors in a TaskGroup"。"""
    t = Tools()
    with patch.object(tool_mod, "streamablehttp_client") as m_client:
        m_client.side_effect = _taskgroup_of(RuntimeError("apikey auth error!"))
        with pytest.raises(RuntimeError) as exc:
            await t._zhihuiya_call("search_literature", {"text": "x"}, "k")
    msg = str(exc.value)
    assert "apikey auth error!" in msg
    assert "unhandled errors in a TaskGroup" not in msg


@pytest.mark.asyncio
async def test_zhihuiya_call_unwrap_adds_inner_exception_type():
    """解包后错误必须带因（LESSONS #7）：内层异常类型名要出现在消息里。"""
    t = Tools()
    with patch.object(tool_mod, "streamablehttp_client") as m_client:
        m_client.side_effect = _taskgroup_of(ValueError("some inner cause"))
        with pytest.raises(RuntimeError) as exc:
            await t._zhihuiya_call("patsnap_x", {}, "k")
    msg = str(exc.value)
    assert "ValueError" in msg and "some inner cause" in msg


@pytest.mark.asyncio
async def test_zhihuiya_call_plain_error_not_double_wrapped():
    """普通异常（无 ExceptionGroup 包装）保持原样，不出现重复的异常类型前缀。"""
    t = Tools()
    with patch.object(tool_mod, "streamablehttp_client") as m_client:
        m_client.side_effect = RuntimeError("httpx.ConnectError: connection refused")
        with pytest.raises(RuntimeError) as exc:
            await t._zhihuiya_call("search_literature", {"text": "x"}, "k")
    msg = str(exc.value)
    assert "connection refused" in msg
    assert "RuntimeError: RuntimeError" not in msg


@pytest.mark.asyncio
async def test_zhihuiya_call_unwrapped_error_still_redacts_key():
    """解包路径不能绕过脱敏（LESSONS #97：脱敏先于截断）。"""
    t = Tools()
    with patch.object(tool_mod, "streamablehttp_client") as m_client:
        m_client.side_effect = _taskgroup_of(
            RuntimeError("apikey auth error! url=https://connect.zhihuiya.com/eba075/mcp?apikey=secret123"))
        with pytest.raises(RuntimeError) as exc:
            await t._zhihuiya_call("search_literature", {"text": "x"}, "secret123")
    msg = str(exc.value)
    assert "apikey=***" in msg
    assert "secret123" not in msg


@pytest.mark.asyncio
async def test_search_patents_uses_new_tool_and_args():
    """上游已删除 patsnap_search：必须调 search_patent，且不再传 source 参数。"""
    t = Tools()
    t.valves = Tools.Valves(zhihuiya_apikey="k")
    resp = {"status": "success",
            "data": {"total_hits": 100, "returned_count": 1, "docs": [
                {"patent_number": "US1", "title": "T", "legal_status": "active",
                 "application_date": 20200101, "assignees": ["A"], "cited_count": 2}]}}
    seen = {}

    async def fake_call(tool_name, args, key, timeout=30, url=None):
        seen.update(tool=tool_name, args=dict(args), url=url)
        return resp

    t._zhihuiya_call = fake_call
    out = json.loads(await t.search_patents("CRISPR", limit=5, __user__=_user()))
    assert seen["tool"] == "search_patent"
    assert "source" not in seen["args"]
    assert seen["args"]["semantic_query"] == "CRISPR"
    assert seen["args"]["limit"] == 5
    assert seen["url"] == Tools._PATSNAP_MCP_URL
    assert out["total_hits"] == 100
    assert out["patents"][0]["patent_number"] == "US1"


@pytest.mark.asyncio
async def test_search_patents_passes_sort_and_filters():
    t = Tools()
    t.valves = Tools.Valves(zhihuiya_apikey="k")
    seen = {}

    async def fake_call(tool_name, args, key, timeout=30, url=None):
        seen.update(args=dict(args))
        return {"data": {"docs": []}}

    t._zhihuiya_call = fake_call
    await t.search_patents("q", sort="-publication", filters={"jurisdiction": ["US"]},
                           __user__=_user())
    assert seen["args"]["sort"] == "-publication"
    assert seen["args"]["filters"] == {"jurisdiction": ["US"]}


@pytest.mark.asyncio
async def test_search_patents_balance_error_surfaced():
    """余额不足必须原样露出（管理员排查依据），不能被吞成泛化错误。"""
    t = Tools()
    t.valves = Tools.Valves(zhihuiya_apikey="k")

    async def fake_call(tool_name, args, key, timeout=30, url=None):
        raise RuntimeError("智慧芽 search_patent 返回错误: Insufficient balance, call failed!")

    t._zhihuiya_call = fake_call
    out = json.loads(await t.search_patents("q", __user__=_user()))
    assert "error" in out
    assert "Insufficient balance" in out["error"]


def test_patsnap_map_patent_tolerates_new_field_shapes():
    """search_patent 返回结构已实测锁定：pn 为字符串列表、title 纯字符串、
    assignees/inventors 为列表。mapper 对缺失/新旧形态做防御性兼容。"""
    doc = {
        "pn": ["US11530424B1", "US11530424"],
        "title": ["CRISPR-Cas systems"],
        "assignee": ["UNIV A"],
        "inventor": ["DOE, J."],
        "cited_count": 7,
    }
    out = Tools._patsnap_map_patent(doc)
    # patent_number 缺失 → 回落 pn（实测为字符串列表）首元素，输出恒为字符串
    assert out["patent_number"] == "US11530424B1"
    assert out["title"] == "CRISPR-Cas systems"
    assert out["assignees"] == "UNIV A"
    assert out["inventors"] == "DOE, J."
    assert out["cited_count"] == 7
    # patent_number 优先；pn 为纯字符串的历史形态也兼容
    out2 = Tools._patsnap_map_patent({"patent_number": "US1", "pn": "IGNORED"})
    assert out2["patent_number"] == "US1"
    out3 = Tools._patsnap_map_patent({"pn": "WO2020000000A1"})
    assert out3["patent_number"] == "WO2020000000A1"


@pytest.mark.asyncio
async def test_read_patent_non_dict_resp_returns_error_not_raise():
    """上游异常返回非 dict（列表/裸字符串）时返回错误 JSON，不得抛 AttributeError。"""
    t = Tools()
    t.valves = Tools.Valves(zhihuiya_apikey="k")

    async def fake_call(tool_name, args, key, timeout=30, url=None):
        return ["not", "a", "dict"]

    t._zhihuiya_call = fake_call
    out = json.loads(await t.read_patent("US1", __user__=_user()))
    assert "error" in out


@pytest.mark.asyncio
async def test_read_patent_uses_fetch_patent_markdown():
    """上游已删除 patsnap_fetch：必须调 fetch_patent（markdown），并从 response.markdown 取正文。"""
    t = Tools()
    t.valves = Tools.Valves(zhihuiya_apikey="k")
    big_md = "# Patent Details\n" + ("x" * 30000)
    resp = {"response": {"markdown": big_md}}
    seen = {}

    async def fake_call(tool_name, args, key, timeout=30, url=None):
        seen.update(tool=tool_name, args=dict(args))
        assert url == Tools._PATSNAP_MCP_URL
        return resp

    t._zhihuiya_call = fake_call
    out = await t.read_patent("US11530424B1", max_chars=1000, __user__=_user())
    assert seen["tool"] == "fetch_patent"
    assert seen["args"]["patent_id"] == "US11530424B1"
    assert seen["args"]["format"] == "markdown"
    assert out.startswith("# Patent Details")
    assert len(out) <= 1100 and "截断" in out


@pytest.mark.asyncio
async def test_read_patent_markdown_falls_back_to_top_level_field():
    """兼容 markdown 在顶层/其他嵌套位置的历史形态。"""
    t = Tools()
    t.valves = Tools.Valves(zhihuiya_apikey="k")

    async def fake_call(tool_name, args, key, timeout=30, url=None):
        return {"markdown": "# M"}

    t._zhihuiya_call = fake_call
    out = await t.read_patent("US1", __user__=_user())
    assert out == "# M"


class _WeirdException(Exception):
    """自定义异常：exceptions 属性非序列（neon 复核 minor#4 防御）。"""

    @property
    def exceptions(self):
        return None


def test_unwrap_taskgroup_tolerates_non_sequence_exceptions():
    weird = _WeirdException("boom")
    assert Tools._unwrap_taskgroup(weird) is weird
    # 单元素元组形态也能正常剥开
    eg = ExceptionGroup("g", (ValueError("inner"),))
    assert isinstance(Tools._unwrap_taskgroup(eg), ValueError)
