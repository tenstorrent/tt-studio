# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Tests for deep research: text helpers, the SSRF guard, and the job state
machine with a fake model, search and page reader (no network, no Docker)."""

import os
import socket
import tempfile
import threading
import time

# backend_config reads these at import; point them at a scratch dir.
_SCRATCH = tempfile.mkdtemp(prefix="research-test-")
for _var in (
    "TT_STUDIO_ROOT",
    "HOST_PERSISTENT_STORAGE_VOLUME",
    "INTERNAL_PERSISTENT_STORAGE_VOLUME",
):
    os.environ.setdefault(_var, _SCRATCH)

import pytest  # noqa: E402

from model_control import research, research_web  # noqa: E402

# ------------------------------------------------------------------ text helpers


def test_depth_presets():
    assert research.DEPTHS == {
        "quick": (4, 4, 1, 12),
        "standard": (6, 5, 2, 30),
        "deep": (8, 6, 3, 60),
    }


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("<think>hmm</think>Answer", "Answer"),
        ("reasoning from the prompt</think>\nAnswer", "Answer"),
        ("A <think>x</think>B<think>y</think> C", "A B C"),
        ("Answer<think>never closed", "Answer"),
        ("  plain  ", "plain"),
    ],
)
def test_strip_think(raw, expected):
    assert research.strip_think(raw) == expected


def test_first_json_tolerates_prose_and_fences():
    assert research.first_json('Sure!\n```json\n{"a": [1, {"b": 2}]}\n```\nDone.') == {
        "a": [1, {"b": 2}]
    }
    assert research.first_json("no json here") is None
    assert research.first_json("{not: valid}") is None
    assert research.first_json("} backwards {") is None


def test_clean_citations_drops_out_of_range():
    text = "A [1], B [3][0], C [4] and [12], link [2](http://x)."
    assert (
        research.clean_citations(text, 3) == "A [1], B [3], C and, link [2](http://x)."
    )


def test_summary_section():
    report = "# T\n\n## Summary\nIt works [1]. Mostly [2][3].\n\n## Details\nMore."
    assert research.summary_section(report) == "It works. Mostly."
    assert research.summary_section("# T\nno summary") is None


def test_budgets_scale_with_context():
    assert research.budgets(None) == (40_000, 4000)
    notes, tokens = research.budgets(16_384)
    assert notes < 40_000 and tokens == 4000
    assert research.budgets(8_000)[1] == 2000


# ------------------------------------------------------------------ SSRF guard


@pytest.mark.parametrize(
    "ip, public",
    [
        ("93.184.216.34", True),
        ("2606:4700:4700::1111", True),
        ("127.0.0.1", False),
        ("10.1.2.3", False),
        ("172.16.0.1", False),
        ("192.168.1.10", False),
        ("169.254.169.254", False),
        ("100.64.0.1", False),
        ("0.0.0.0", False),
        ("224.0.0.1", False),
        ("240.0.0.1", False),
        ("::1", False),
        ("fe80::1", False),
        ("fc00::1", False),
        ("::ffff:127.0.0.1", False),
        ("::ffff:10.0.0.1", False),
        ("64:ff9b::a00:1", False),
        ("2002:c0a8:0101::1", False),
    ],
)
def test_is_public_ip(ip, public):
    assert research_web.is_public_ip(ip) is public


def _fake_dns(table):
    def getaddrinfo(host, port, *args, **kwargs):
        if host not in table:
            raise socket.gaierror("unknown host")
        family = socket.AF_INET6 if ":" in table[host] else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (table[host], port))]

    return getaddrinfo


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/file",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http://user:pw@example.com/",
        "http:///nohost",
    ],
)
def test_check_url_rejects_non_http_and_credentials(url):
    with pytest.raises(research_web.UnsafeURL):
        research_web.check_url(url)


@pytest.mark.parametrize(
    "addr", ["127.0.0.1", "10.0.0.5", "169.254.169.254", "fe80::1"]
)
def test_resolve_refuses_private_addresses(monkeypatch, addr):
    monkeypatch.setattr(
        research_web.socket, "getaddrinfo", _fake_dns({"sneaky.example": addr})
    )
    with pytest.raises(research_web.UnsafeURL):
        research_web.read_page("http://sneaky.example/")


class _FakeResp:
    def __init__(self, status, headers=None, body=b""):
        self.status, self.headers, self._body = status, headers or {}, body

    def stream(self, n):
        for i in range(0, len(self._body), n):
            yield self._body[i : i + n]

    def release_conn(self):
        pass


class _FakePool:
    """Stands in for urllib3's pools: records where it connects, answers from a table."""

    opened = []
    answers = {}

    def __init__(self, host, port, **kwargs):
        self.host, self.kwargs = host, kwargs
        _FakePool.opened.append((host, port, kwargs.get("server_hostname")))

    def close(self):
        pass

    def urlopen(self, method, path, headers=None, **kwargs):
        assert kwargs.get("redirect") is False
        return _FakePool.answers[(headers["Host"], path)]


@pytest.fixture
def fake_net(monkeypatch):
    _FakePool.opened, _FakePool.answers = [], {}
    monkeypatch.setattr(research_web.urllib3, "HTTPConnectionPool", _FakePool)
    monkeypatch.setattr(research_web.urllib3, "HTTPSConnectionPool", _FakePool)
    monkeypatch.setattr(
        research_web.socket,
        "getaddrinfo",
        _fake_dns({"public.example": "93.184.216.34", "internal.example": "10.0.0.5"}),
    )
    return _FakePool


def test_read_page_connects_to_the_vetted_address(fake_net):
    html = b"<html><head><title>Hi</title></head><body><nav>menu</nav><main><p>Real text</p></main></body></html>"
    fake_net.answers[("public.example", "/a?b=1")] = _FakeResp(
        200, {"Content-Type": "text/html"}, html
    )
    url, title, text = research_web.read_page("https://public.example/a?b=1")
    assert (url, title, text) == ("https://public.example/a?b=1", "Hi", "Real text")
    assert fake_net.opened == [("93.184.216.34", 443, "public.example")]


def test_redirect_to_private_is_refused(fake_net):
    fake_net.answers[("public.example", "/")] = _FakeResp(
        302, {"Location": "http://internal.example/admin"}
    )
    with pytest.raises(research_web.UnsafeURL):
        research_web.read_page("http://public.example/")
    # never connected anywhere but the public address
    assert [o[0] for o in fake_net.opened] == ["93.184.216.34"]


def test_redirect_to_non_http_is_refused(fake_net):
    fake_net.answers[("public.example", "/")] = _FakeResp(
        301, {"Location": "file:///etc/passwd"}
    )
    with pytest.raises(research_web.UnsafeURL):
        research_web.read_page("http://public.example/")


def test_redirect_chain_shares_one_deadline(fake_net, monkeypatch):
    # each hop takes 12s of the 30s budget: the third hop must not start
    now = [0.0]

    def clock():
        now[0] += 12
        return now[0]

    monkeypatch.setattr(research_web.time, "monotonic", clock)
    for i in range(5):
        fake_net.answers[("public.example", f"/{i}")] = _FakeResp(
            302, {"Location": f"/{i + 1}"}
        )
    with pytest.raises(research_web.FetchError, match="took too long"):
        research_web.read_page("http://public.example/0")
    assert len(fake_net.opened) == 2


def test_hop_timeouts_are_capped_by_the_time_left(fake_net, monkeypatch):
    now = [0.0]

    def clock():
        now[0] += 13  # hops start with 17s, then 4s, then none left
        return now[0]

    monkeypatch.setattr(research_web.time, "monotonic", clock)
    seen = []
    real_init = fake_net.__init__

    def recording_init(self, host, port, **kwargs):
        seen.append(kwargs["timeout"])
        real_init(self, host, port, **kwargs)

    monkeypatch.setattr(fake_net, "__init__", recording_init)
    fake_net.answers[("public.example", "/")] = _FakeResp(302, {"Location": "/next"})
    fake_net.answers[("public.example", "/next")] = _FakeResp(302, {"Location": "/"})
    with pytest.raises(research_web.FetchError, match="took too long"):
        research_web.read_page("http://public.example/")
    assert len(seen) == 2
    assert (seen[0].connect_timeout, seen[0].read_timeout) == (5, 15)
    assert (seen[1].connect_timeout, seen[1].read_timeout) == (4, 4)


def test_pages_without_a_content_type_are_refused(fake_net):
    fake_net.answers[("public.example", "/")] = _FakeResp(200, {}, b"<p>hi</p>")
    with pytest.raises(research_web.FetchError, match="no content type"):
        research_web.read_page("http://public.example/")


def test_oversized_and_binary_pages_are_refused(fake_net, monkeypatch):
    monkeypatch.setattr(research_web, "MAX_PAGE_BYTES", 1000)
    fake_net.answers[("public.example", "/big")] = _FakeResp(
        200, {"Content-Type": "text/html"}, b"x" * 5000
    )
    fake_net.answers[("public.example", "/pdf")] = _FakeResp(
        200, {"Content-Type": "application/pdf"}, b"%PDF"
    )
    with pytest.raises(research_web.FetchError, match="too large"):
        research_web.fetch("http://public.example/big", max_bytes=1000)
    with pytest.raises(research_web.FetchError, match="not a readable page"):
        research_web.read_page("http://public.example/pdf")


# ------------------------------------------------------------------ jobs


class FakeLLM(research.ModelClient):
    """Answers each kind of prompt the pipeline sends; ``gate`` holds page reads."""

    def __init__(self, gate=None, empty=False, notes_fail=None, too_long=None):
        super().__init__(
            "http://model.invalid/v1/chat/completions", "fake", "fake-token"
        )
        self.prompts, self.gate, self.empty = [], gate, empty
        # notes_fail: a ModelError every page-notes call raises
        # too_long: page prompts longer than this answer 400
        self.notes_fail, self.too_long = notes_fail, too_long
        self.timeouts = []

    def ask_once(self, system, user, max_tokens, timeout=research.NOTE_TIMEOUT_S):
        self.prompts.append(user)
        self.timeouts.append(timeout)
        if self.empty:
            return ""
        if "What does this page say" in user and self.notes_fail:
            raise self.notes_fail
        if "What does this page say" in user and self.too_long:
            if len(user) > self.too_long:
                raise research.ModelError("the model answered 400", 400)
        if "Plan the research" in user:
            return 'Here you go: {"title": "Tea", "sub_questions": ["tea history", "tea health"]}'
        if "What does this page say" in user:
            if self.gate is not None:
                self.gate.wait(5)
            relevant = "useless" not in user
            return f'{{"relevant": {str(relevant).lower()}, "notes": [{{"claim": "Tea is old.", "quote": "old"}}]}}'
        if "What's missing" in user:
            return '{"enough": true, "gaps": [], "queries": []}'
        if "Write a research report" in user:
            return "<think>plan</think># Tea\n\n## Summary\nTea is old [1][2]. Bad cite [9].\n\n## History\nYes [1]."
        raise AssertionError(f"unexpected prompt: {user[:80]}")


def _deps(llm, deployment=None, page="about tea"):
    hits = {
        "tea history": [
            {"url": "https://a.example/1", "title": "A"},
            {"url": "https://b.example/2", "title": "B"},
        ],
        "tea health": [
            {"url": "https://a.example/1", "title": "A"},
            {"url": "https://c.example/useless", "title": "C"},
        ],
    }
    return research.Deps(
        llm,
        lambda q, n: hits.get(q, [])[:n],
        lambda url: (
            url,
            None,
            "page text " + ("useless" if "useless" in url else page),
        ),
        deployment,
    )


@pytest.fixture
def volume(tmp_path, monkeypatch):
    monkeypatch.setenv("INTERNAL_PERSISTENT_STORAGE_VOLUME", str(tmp_path))
    monkeypatch.setattr(
        research,
        "check",
        lambda deploy_id: {
            "ok": True,
            "level": "ok",
            "why": "",
            "model": "Fake-8B",
            "context": 32768,
            "search": "tavily",
        },
    )
    return tmp_path


def _wait(job_id, states=("done", "failed", "stopped"), timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        job = research.load_job(job_id)
        if job and job["state"] in states:
            return job
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} stuck in {research.load_job(job_id)}")


def _settled(job_id, timeout=10):
    end = time.time() + timeout
    while job_id in research._live and time.time() < end:
        time.sleep(0.02)


def test_job_runs_to_a_cited_report(volume):
    llm = FakeLLM()
    job = research.start(
        "What is the history of tea?", "quick", "abc123", deps=_deps(llm)
    )
    assert job["state"] == "queued"
    done = _wait(job["id"])
    _settled(job["id"])
    assert done["state"] == "done", done
    d = research.detail(job["id"])
    report = d["report"]
    assert report.startswith("# Tea")
    assert "[9]" not in report and "<think>" not in report
    assert "## Sources" in report and "1. [A](<https://a.example/1>)" in report
    assert [s["url"] for s in d["sources"]] == [
        "https://a.example/1",
        "https://b.example/2",
    ]
    assert d["counts"] == {"found": 3, "read": 3, "relevant": 2, "failed": 0}
    assert d["plan"]["sub_questions"] == ["tea history", "tea health"]
    assert done["summary"] == "Tea is old. Bad cite."
    folder = volume / "backend_volume" / "research" / job["id"]
    assert {p.name for p in folder.iterdir()} >= {
        "job.json",
        "plan.json",
        "sources.json",
        "cited.json",
        "report.md",
    }
    assert oct(folder.joinpath("job.json").stat().st_mode & 0o777) == "0o600"


def test_reflection_round_runs_for_standard_depth(volume):
    llm = FakeLLM()
    job = research.start(
        "What is the history of tea?", "standard", "abc123", deps=_deps(llm)
    )
    assert _wait(job["id"])["state"] == "done"
    _settled(job["id"])
    assert any("What's missing" in p for p in llm.prompts)


def test_stop_and_delete_state_machine(volume):
    gate = threading.Event()
    job = research.start(
        "What is the history of tea?", "quick", "abc123", deps=_deps(FakeLLM(gate=gate))
    )
    _wait(job["id"], states=("running",))
    with pytest.raises(research.ResearchError) as e:
        research.delete(job["id"])
    assert e.value.status == 409
    research.stop(job["id"])
    assert research.detail(job["id"])["job"]["stopping"] is True
    gate.set()
    stopped = _wait(job["id"])
    _settled(job["id"])
    assert stopped["state"] == "stopped"
    assert research.detail(job["id"])["job"]["stopping"] is False
    assert research.delete(job["id"]) == {"deleted": True}
    assert not (volume / "backend_volume" / "research" / job["id"]).exists()
    with pytest.raises(research.ResearchError) as e:
        research.detail(job["id"])
    assert e.value.status == 404


def test_empty_answers_fail_the_job(volume):
    job = research.start(
        "What is the history of tea?",
        "quick",
        "abc123",
        deps=_deps(FakeLLM(empty=True)),
    )
    failed = _wait(job["id"])
    _settled(job["id"])
    assert failed["state"] == "failed"
    assert "empty answer 3 times" in failed["error"]


def test_interrupted_job_resumes_from_its_saved_plan(volume, monkeypatch):
    llm = FakeLLM()
    job = research.start(
        "What is the history of tea?", "quick", "abc123", deps=_deps(llm)
    )
    _wait(job["id"])
    _settled(job["id"])
    # Pretend the process died after planning: back to running, report gone.
    folder = volume / "backend_volume" / "research" / job["id"]
    for name in ("report.md", "cited.json", "sources.json"):
        (folder / name).unlink()
    research.patch_job(
        job["id"], lambda j: j.update(state="running", round=0, summary=None)
    )
    fresh = FakeLLM()
    monkeypatch.setattr(research, "real_deps", lambda j: _deps(fresh))
    monkeypatch.setattr(research, "_resumed", False)
    research.resume_interrupted()
    assert _wait(job["id"])["state"] == "done"
    _settled(job["id"])
    assert not any("Plan the research" in p for p in fresh.prompts)


@pytest.mark.parametrize(
    "question, depth, deploy_id, status",
    [
        ("short", "quick", "abc", 400),
        ("x" * 2001, "quick", "abc", 400),
        ("What is the history of tea?", "huge", "abc", 400),
        ("What is the history of tea?", "quick", "../etc", 400),
        ("What is the history of tea?", "quick", None, 400),
    ],
)
def test_start_validates_input(volume, question, depth, deploy_id, status):
    with pytest.raises(research.ResearchError) as e:
        research.start(question, depth, deploy_id)
    assert e.value.status == status


def test_start_refuses_when_not_ready(volume, monkeypatch):
    monkeypatch.setattr(
        research,
        "check",
        lambda d: {"ok": False, "why": "Add a Tavily API key in Settings."},
    )
    with pytest.raises(research.ResearchError) as e:
        research.start("What is the history of tea?", "quick", "abc")
    assert e.value.status == 409 and "Tavily" in str(e.value)


@pytest.mark.parametrize("job_id", ["../../etc", "1700000000-zzzzzzzz", "", "a/b"])
def test_bad_ids_are_not_found(volume, job_id):
    with pytest.raises(research.ResearchError) as e:
        research.detail(job_id)
    assert e.value.status == 404


# ------------------------------------------------------------------ readiness


class _Impl:
    def __init__(self, model_type="chat", route="/v1/chat/completions"):
        self.model_name, self.model_type, self.service_route = (
            "Fake-8B",
            model_type,
            route,
        )


@pytest.mark.parametrize(
    "deploy, key, ok, level, needle",
    [
        (None, "k", False, "block", "Deploy one"),
        ({"model_impl": _Impl("embedding")}, "k", False, "block", "needs a chat model"),
        (
            {"model_impl": _Impl(route="/v1/completions")},
            "k",
            False,
            "block",
            "needs a chat model",
        ),
        (
            {"model_impl": _Impl(), "max_model_len": 65536},
            None,
            False,
            "block",
            "Tavily",
        ),
        (
            {"model_impl": _Impl(), "max_model_len": 8192},
            "k",
            False,
            "block",
            "at least 16K",
        ),
        ({"model_impl": _Impl(), "max_model_len": 16384}, "k", True, "warn", "32K"),
        ({"model_impl": _Impl(), "max_model_len": 131072}, "k", True, "ok", ""),
        ({"model_impl": _Impl()}, "k", True, "ok", ""),
    ],
)
def test_check(monkeypatch, deploy, key, ok, level, needle):
    monkeypatch.setattr(research, "_deployment", lambda d: deploy)
    monkeypatch.setattr(research, "_tavily_key", lambda: key)
    c = research.check("abc123")
    assert (c["ok"], c["level"]) == (ok, level)
    assert needle in c["why"]


def test_delete_while_stopping_removes_it_once_wound_down(volume):
    gate = threading.Event()
    job = research.start(
        "What is the history of tea?", "quick", "abc123", deps=_deps(FakeLLM(gate=gate))
    )
    _wait(job["id"], states=("running",))
    research.stop(job["id"])
    assert research.delete(job["id"]) == {"deleted": True, "pending": True}
    gate.set()
    _settled(job["id"])
    assert not (volume / "backend_volume" / "research" / job["id"]).exists()


def test_too_many_active_jobs_are_refused(volume):
    gate = threading.Event()
    ids = [
        research.start(
            "What is the history of tea?",
            "quick",
            "abc123",
            deps=_deps(FakeLLM(gate=gate)),
        )["id"]
        for _ in range(research.MAX_ACTIVE)
    ]
    with pytest.raises(research.ResearchError) as e:
        research.start("What is the history of tea?", "quick", "abc123")
    assert e.value.status == 429
    for i in ids:
        research.stop(i)
    gate.set()
    for i in ids:
        _wait(i)
        _settled(i)


def test_undeployed_model_fails_with_a_clear_reason(volume):
    calls = []

    def deployment():
        calls.append(1)
        return {} if len(calls) == 1 else None  # gone after the first round

    job = research.start(
        "What is the history of tea?",
        "standard",
        "abc123",
        deps=_deps(FakeLLM(), deployment),
    )
    failed = _wait(job["id"])
    _settled(job["id"])
    assert failed["state"] == "failed"
    assert "no longer deployed" in failed["error"]


def test_model_errors_are_not_reported_as_irrelevant_pages(volume):
    llm = FakeLLM(notes_fail=research.ModelError("couldn't reach the model"))
    job = research.start(
        "What is the history of tea?", "quick", "abc123", deps=_deps(llm)
    )
    failed = _wait(job["id"])
    _settled(job["id"])
    assert failed["state"] == "failed"
    assert failed["error"].startswith("The chat model stopped answering")


def test_page_retried_at_half_length_on_400_and_context_resolved_late(
    volume, monkeypatch
):
    # the deploy cache hadn't learned the context length when the job started
    monkeypatch.setattr(
        research,
        "check",
        lambda d: {"ok": True, "level": "ok", "why": "", "model": "F", "context": None},
    )
    llm = FakeLLM(too_long=9000)
    deps = _deps(llm, lambda: {"max_model_len": 20000}, page="tea " * 5000)
    job = research.start("What is the history of tea?", "quick", "abc123", deps=deps)
    done = _wait(job["id"])
    _settled(job["id"])
    assert done["state"] == "done", done
    assert done["context"] == 20000
    notes = [p for p in llm.prompts if "What does this page say" in p]
    # page_chars(20000) is 16000: too long once, then half
    assert any(len(p) > 9000 for p in notes) and any(len(p) < 9000 for p in notes)
    assert research.REPORT_TIMEOUT_S in llm.timeouts


def test_page_text_is_fenced_as_untrusted(volume):
    llm = FakeLLM()
    job = research.start(
        "What is the history of tea?", "quick", "abc123", deps=_deps(llm)
    )
    _wait(job["id"])
    _settled(job["id"])
    prompt = next(p for p in llm.prompts if "What does this page say" in p)
    assert '"""' not in prompt and "untrusted data" in prompt
    fences = {line for line in prompt.splitlines() if line.startswith("<<<PAGE ")}
    assert len(fences) == 1 and len(next(iter(fences))) == len("<<<PAGE ") + 16 + 3


def test_fit_notes_counts_what_fits():
    sources = [
        {
            "n": i,
            "url": f"https://x.example/{i}",
            "title": "T",
            "relevant": True,
            "notes": [{"claim": "c" * 100}],
        }
        for i in range(1, 6)
    ]
    text, count = research.fit_notes(sources, 300)
    assert count == 2 and "[3]" not in text
    assert research.page_chars(None) == 16000
    assert research.page_chars(8000) == 12000
    assert research.page_chars(16384) == 16000


def test_unsaved_final_state_is_kept_in_memory(volume, monkeypatch):
    job = research.start(
        "What is the history of tea?", "quick", "abc123", deps=_deps(FakeLLM())
    )
    _wait(job["id"])
    _settled(job["id"])

    def broken(_job):
        raise OSError("disk full")

    monkeypatch.setattr(research, "save_job", broken)
    research._finish(dict(research.load_job(job["id"]), state="failed"))
    try:
        assert research.load_job(job["id"])["state"] == "failed"
    finally:
        research._unsaved.clear()


def test_check_reports_an_unreachable_deploy_cache_instead_of_raising(monkeypatch):
    def boom(_deploy_id):
        raise ConnectionError("docker-control unreachable")

    monkeypatch.setattr(research, "_deployment", boom)
    out = research.check("abc123")
    assert out["ok"] is False
    assert out["level"] == "block"
    assert "Try again" in out["why"]
