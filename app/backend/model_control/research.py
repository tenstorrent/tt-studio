# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Deep research: a question in, a cited report out, on the deployed chat model.

A job plans sub-questions, searches the web (Tavily) for each, reads the pages
it finds (public pages only, see ``research_web``), has the model note what
each page says about the question, looks for gaps and searches again, then
writes a Markdown report whose every claim cites a numbered source.

Each step is saved under the persistent volume (``backend_volume/research/<id>/``:
job.json, plan.json, sources.json, report.md), so a job interrupted by a
restart carries on from its last finished step. One job uses the model at a
time; the rest wait their turn.
"""

import json
import os
import re
import secrets
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable, List, Optional

import requests

from shared_config.logger_config import get_logger

from . import research_web

logger = get_logger(__name__)

# depth: (sub-questions, results per search, rounds of searching, pages at most)
DEPTHS = {
    "quick": (4, 4, 1, 12),
    "standard": (6, 5, 2, 30),
    "deep": (8, 6, 3, 60),
}
ACTIVE = ("queued", "running")
MAX_JOBS = 100
READERS = 8
PAGE_CHARS = 16_000
NOTES_BUDGET = 40_000
QUESTION_MIN, QUESTION_MAX = 8, 2000
MIN_CONTEXT, GOOD_CONTEXT = 16_384, 32_768

SYSTEM = (
    "You are a careful, factual research assistant. You only use what the sources say, "
    "and you say when sources disagree or are missing."
)

_ID_RE = re.compile(r"^[0-9]{10,12}-[0-9a-f]{8}$")
_DEPLOY_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_CITE_RE = re.compile(r"\s*\[(\d{1,3})\](?!\()")


class ResearchError(Exception):
    """A request the API refuses, with the HTTP status to answer."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class _Stopped(Exception):
    pass


# ------------------------------------------------------------------ text helpers


def strip_think(text: str) -> str:
    """Drop <think>…</think> blocks (and a dangling close tag whose opener was in the prompt)."""
    text = text or ""
    close = text.find("</think>")
    if close != -1 and (text.find("<think>") == -1 or text.find("<think>") > close):
        text = text[close + len("</think>") :]
    text = re.sub(r"<think>.*?(</think>|$)", "", text, flags=re.S)
    return text.strip()


def first_json(text: str) -> Optional[dict]:
    """The JSON object in ``text``, from its first ``{`` to its last ``}``
    (models wrap it in prose or code fences)."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        value = json.loads(text[start : end + 1])
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def clean_citations(text: str, count: int) -> str:
    """Drop citations to source numbers that don't exist (``[0]``, ``[99]``)."""
    return _CITE_RE.sub(
        lambda m: m.group(0) if 1 <= int(m.group(1)) <= count else "", text
    )


def summary_section(report: str, limit: int = 2000) -> Optional[str]:
    """The report's ``## Summary`` section, without citations."""
    m = re.search(r"^##\s*Summary\s*$(.*?)(?=^#|\Z)", report, flags=re.M | re.S)
    if not m:
        return None
    text = re.sub(r"\s*\[\d{1,3}\]", "", m.group(1)).strip()
    return clip(text, limit) or None


def clip(text: str, n: int) -> str:
    text = text or ""
    return text if len(text) <= n else text[:n].rstrip() + "…"


def strings(value: dict, key: str, limit: int) -> List[str]:
    items = value.get(key) if isinstance(value, dict) else None
    if not isinstance(items, list):
        return []
    out = [clip(str(x).strip(), 300) for x in items if isinstance(x, (str, int, float))]
    return [x for x in out if x][:limit]


def notes_text(sources: List[dict], max_chars: int) -> str:
    """The relevant sources' notes as numbered blocks, within about ``max_chars``."""
    out = ""
    for s in sources:
        if not s.get("relevant"):
            continue
        block = f"[{s['n']}] {s.get('title') or ''} ({s['url']})\n"
        for note in s.get("notes", []):
            block += f"  - {note.get('claim', '')}\n"
        if len(out) + len(block) > max_chars:
            break
        out += block
    return out


def _clean_notes(raw) -> List[dict]:
    notes = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict) and str(item.get("claim") or "").strip():
            notes.append(
                {
                    "claim": clip(str(item["claim"]).strip(), 500),
                    "quote": clip(str(item.get("quote") or "").strip(), 500),
                }
            )
    return notes[:6]


def budgets(context: Optional[int]):
    """(notes budget in chars, report max_tokens) for a model's context window."""
    if not context:
        return NOTES_BUDGET, 4000
    return max(6000, min(NOTES_BUDGET, (context - 6000) * 3)), min(
        4000, max(1000, context // 4)
    )


# ------------------------------------------------------------------ jobs on disk

_files = threading.RLock()


def research_root() -> Path:
    base = os.getenv(
        "INTERNAL_PERSISTENT_STORAGE_VOLUME", "/tt_studio_persistent_volume"
    )
    return Path(base) / "backend_volume" / "research"


def valid_id(job_id) -> bool:
    return isinstance(job_id, str) and bool(_ID_RE.match(job_id))


def job_dir(job_id: str) -> Path:
    if not valid_id(job_id):
        raise ResearchError(404, "No such research job.")
    return research_root() / job_id


def _read_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _write(path: Path, data: str) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(data)
    os.replace(tmp, path)


def _write_json(path: Path, value) -> None:
    _write(path, json.dumps(value, indent=1))


def load_job(job_id: str) -> Optional[dict]:
    return _read_json(job_dir(job_id) / "job.json")


def save_job(job: dict) -> None:
    with _files:
        _write_json(job_dir(job["id"]) / "job.json", job)


def patch_job(job_id: str, change: Callable[[dict], None]) -> Optional[dict]:
    with _files:
        job = load_job(job_id)
        if job is None:
            return None
        change(job)
        save_job(job)
        return job


def all_jobs() -> List[dict]:
    root = research_root()
    if not root.is_dir():
        return []
    jobs = [_read_json(p / "job.json") for p in root.iterdir() if valid_id(p.name)]
    return sorted(
        (j for j in jobs if j), key=lambda j: j.get("created", 0), reverse=True
    )


def _prune() -> None:
    """Keep the newest MAX_JOBS jobs; older finished ones are removed."""
    for job in all_jobs()[MAX_JOBS - 1 :]:
        if job.get("state") not in ACTIVE:
            shutil.rmtree(job_dir(job["id"]), ignore_errors=True)


def detail(job_id: str) -> dict:
    """The job, its plan, sources, counts and report, as the client reads it."""
    job = load_job(job_id)
    if job is None:
        raise ResearchError(404, "No such research job.")
    folder = job_dir(job_id)
    found = _read_json(folder / "sources.json") or []
    cited = _read_json(folder / "cited.json") or []
    report = None
    if (folder / "report.md").is_file():
        report = (folder / "report.md").read_text()
    keys = ("n", "url", "title", "status", "relevant")
    return {
        "job": job,
        "plan": _read_json(folder / "plan.json"),
        "report": report,
        "sources": [{k: s.get(k) for k in keys} for s in (cited or found)],
        "counts": {
            "found": len(found),
            "read": sum(1 for s in found if s.get("status") == "read"),
            "relevant": sum(1 for s in found if s.get("relevant")),
            "failed": sum(1 for s in found if s.get("status") == "failed"),
        },
    }


# ------------------------------------------------------------------ the model and search


class ModelClient:
    """Non-streaming chat completions against one deployed model."""

    def __init__(self, url: str, model: str, token: str, timeout=(5, 600)):
        self.url, self.model, self.token, self.timeout = url, model, token, timeout

    def ask_once(self, system: str, user: str, max_tokens: int) -> str:
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,
            "max_tokens": max_tokens,
            "stream": False,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        try:
            r = requests.post(
                self.url,
                json=body,
                headers={"Authorization": f"Bearer {self.token}"},
                timeout=self.timeout,
            )
        except requests.RequestException as e:
            raise RuntimeError("couldn't reach the model") from e
        if r.status_code != 200:
            raise RuntimeError(f"the model answered {r.status_code}")
        try:
            content = r.json()["choices"][0]["message"].get("content") or ""
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise RuntimeError("the model's answer wasn't readable") from e
        return content

    def ask(self, system: str, user: str, max_tokens: int) -> str:
        """Ask, sampling again when the answer comes back empty (some models now
        and then open with a stray tool call the server swallows)."""
        for _ in range(3):
            text = strip_think(self.ask_once(system, user, max_tokens))
            if text:
                return text
        raise RuntimeError("the model gave an empty answer 3 times in a row")

    def ask_json(self, system: str, user: str, max_tokens: int) -> dict:
        text = self.ask(system, user, max_tokens)
        value = first_json(text)
        if value is None:
            raise RuntimeError(
                f"the model didn't answer in the expected form: {clip(text, 120)}"
            )
        return value


class Deps:
    """What a run talks to; tests swap in fakes."""

    def __init__(
        self,
        llm,
        search: Callable[[str, int], List[dict]],
        read: Callable[[str], tuple],
    ):
        self.llm, self.search, self.read = llm, search, read


def _tavily_key() -> Optional[str]:
    from shared_config.user_config import get_tavily_api_key

    key = get_tavily_api_key() or ""
    return key if key and key != "tavily-api-key-not-configured" else None


def _deployment(deploy_id: str) -> Optional[dict]:
    from model_control.model_utils import get_deploy_cache

    return get_deploy_cache().get(deploy_id)


def _model_type(deploy: dict) -> str:
    kind = getattr(deploy.get("model_impl"), "model_type", None)
    return str(getattr(kind, "value", kind) or "")


def real_deps(job: dict) -> Deps:
    from model_control.model_utils import token_for

    deploy = _deployment(job["deploy_id"])
    if not deploy:
        raise RuntimeError("the chat model this research used is no longer deployed")
    impl = deploy.get("model_impl")
    model = (
        deploy.get("cached_model_name")
        or getattr(impl, "hf_model_id", None)
        or getattr(impl, "model_name", "")
    )
    llm = ModelClient(
        "http://" + deploy["internal_url"], model, token_for(deploy.get("jwt_secret"))
    )
    key = _tavily_key()
    if not key:
        raise RuntimeError("no Tavily API key is configured")
    return Deps(
        llm,
        lambda q, n: research_web.tavily_search(q, n, key),
        lambda url: research_web.read_page(url, PAGE_CHARS),
    )


# ------------------------------------------------------------------ readiness


def check(deploy_id: Optional[str]) -> dict:
    """Whether research can run on ``deploy_id`` now, and why not."""
    out = {
        "ok": False,
        "level": "block",
        "why": "",
        "model": None,
        "context": None,
        "search": None,
    }
    deploy = (
        _deployment(deploy_id) if deploy_id and _DEPLOY_ID_RE.match(deploy_id) else None
    )
    if not deploy:
        out["why"] = (
            "Deep research runs on a deployed chat model. Deploy one, then try again."
        )
        return out
    impl = deploy.get("model_impl")
    out["model"] = getattr(impl, "model_name", None)
    route = getattr(impl, "service_route", "/v1/chat/completions")
    if _model_type(deploy) not in ("chat", "vlm") or route != "/v1/chat/completions":
        out["why"] = (
            f"Deep research needs a chat model; {out['model'] or 'this model'} isn't one."
        )
        return out
    if not _tavily_key():
        out["why"] = (
            "Deep research searches the web with Tavily. Add a Tavily API key in Settings."
        )
        return out
    out["search"] = "tavily"
    context = deploy.get("max_model_len")
    out["context"] = context if isinstance(context, int) else None
    ctx = out["context"]
    if ctx and ctx < MIN_CONTEXT:
        out["why"] = (
            f"{out['model']} remembers only {ctx // 1024}K tokens; deep research needs at least 16K (32K or more is better)."
        )
        return out
    if ctx and ctx < GOOD_CONTEXT:
        out.update(ok=True, level="warn")
        out["why"] = (
            f"{out['model']} remembers {ctx // 1024}K tokens, so reports draw on fewer sources. "
            "A model with 32K or more does better."
        )
        return out
    out.update(ok=True, level="ok")
    return out


# ------------------------------------------------------------------ running jobs

_turn = threading.Lock()  # one job on the model at a time
_state = threading.Lock()
_stops: set = set()
_live: set = set()
_resumed = False


def _stopped(job_id: str) -> bool:
    with _state:
        return job_id in _stops


def start(question, depth, deploy_id, deps: Optional[Deps] = None) -> dict:
    question = (question or "").strip() if isinstance(question, str) else ""
    if len(question) < QUESTION_MIN:
        raise ResearchError(400, "Ask a full question.")
    if len(question) > QUESTION_MAX:
        raise ResearchError(400, "Keep the question under 2,000 characters.")
    if depth not in DEPTHS:
        raise ResearchError(400, "depth must be quick, standard or deep.")
    if not isinstance(deploy_id, str) or not _DEPLOY_ID_RE.match(deploy_id):
        raise ResearchError(400, "deploy_id is required.")
    ready = check(deploy_id)
    if not ready["ok"]:
        raise ResearchError(409, ready["why"])
    now = int(time.time())
    job = {
        "id": f"{now}-{secrets.token_hex(4)}",
        "question": question,
        "depth": depth,
        "deploy_id": deploy_id,
        "model": ready["model"],
        "context": ready["context"],
        "created": now,
        "finished": None,
        "state": "queued",
        "step": "Waiting its turn",
        "error": None,
        "round": 0,
        "summary": None,
    }
    with _files:
        _prune()
        job_dir(job["id"]).mkdir(parents=True, mode=0o700)
        save_job(job)
    _spawn(job["id"], deps)
    return job


def _spawn(job_id: str, deps: Optional[Deps] = None) -> threading.Thread:
    with _state:
        _live.add(job_id)
    t = threading.Thread(
        target=_worker, args=(job_id, deps), name=f"research-{job_id}", daemon=True
    )
    t.start()
    return t


def _worker(job_id: str, deps: Optional[Deps]) -> None:
    try:
        with _turn:
            job = load_job(job_id)
            if not job or job.get("state") not in ACTIVE:
                return
            try:
                if _stopped(job_id):
                    raise _Stopped()
                job["state"] = "running"
                save_job(job)
                _run(job, deps or real_deps(job))
                job.update(state="done", step="Done")
            except _Stopped:
                job.update(state="stopped", step="Stopped")
            except Exception as e:
                if _stopped(job_id):
                    job.update(state="stopped", step="Stopped")
                else:
                    logger.warning(f"research job {job_id} failed: {e}")
                    job.update(
                        state="failed", step="Didn't finish", error=clip(str(e), 300)
                    )
            job["finished"] = int(time.time())
            save_job(job)
    finally:
        with _state:
            _live.discard(job_id)
            _stops.discard(job_id)


def resume_interrupted() -> None:
    """Carry on with the jobs a restart interrupted (once per process)."""
    global _resumed
    with _state:
        if _resumed:
            return
        _resumed = True
    for job in reversed(all_jobs()):
        if job.get("state") in ACTIVE:
            _spawn(job["id"])


def stop(job_id: str) -> dict:
    job = load_job(job_id)
    if job is None:
        raise ResearchError(404, "No such research job.")
    if job.get("state") in ACTIVE:
        with _state:
            live = job_id in _live
            if live:
                _stops.add(job_id)
        if not live or job.get("state") == "queued":
            job = (
                patch_job(job_id, lambda j: j.update(state="stopped", step="Stopped"))
                or job
            )
    return job


def delete(job_id: str) -> None:
    job = load_job(job_id)
    if job is None:
        raise ResearchError(404, "No such research job.")
    with _state:
        live = job_id in _live
    if job.get("state") in ACTIVE and live:
        raise ResearchError(409, "Stop the research before deleting it.")
    shutil.rmtree(job_dir(job_id), ignore_errors=True)


def _run(job: dict, deps: Deps) -> None:
    job_id = job["id"]
    folder = job_dir(job_id)
    n_sub, per_search, rounds, max_pages = DEPTHS[job["depth"]]
    question = job["question"]
    llm = deps.llm

    def check_stop():
        if _stopped(job_id):
            raise _Stopped()

    def step(text: str):
        job["step"] = text
        save_job(job)

    # 1. Plan.
    plan = _read_json(folder / "plan.json")
    if not plan:
        step("Planning")
        v = llm.ask_json(
            SYSTEM,
            f"Question: {question}\n\nPlan the research. Return JSON only: "
            f'{{"title": "a short title for the report", "sub_questions": '
            f"[up to {n_sub} specific web search queries that together answer the question]}}",
            700,
        )
        queries = strings(v, "sub_questions", n_sub)
        if not queries:
            raise RuntimeError("the model didn't plan any searches")
        title = clip(str(v.get("title") or "").strip(), 160) or clip(question, 120)
        plan = {"title": title, "sub_questions": queries}
        _write_json(folder / "plan.json", plan)
    queries = plan["sub_questions"]
    check_stop()

    # 2-4. Search, read, reflect; rounds already finished are skipped.
    sources: List[dict] = _read_json(folder / "sources.json") or []
    for rnd in range(job.get("round", 0), rounds):
        if rnd > 0:
            step("Looking for gaps")
            v = llm.ask_json(
                SYSTEM,
                f"Question: {question}\nWhat the research found so far:\n{notes_text(sources, 9000)}\n\n"
                "What's missing, unclear or contradictory? Return JSON only: "
                '{"enough": true or false, "gaps": [short descriptions], '
                '"queries": [up to 4 new web search queries to fill them]}',
                600,
            )
            queries = strings(v, "queries", 4)
            if v.get("enough") is True or not queries:
                job["round"] = rounds
                save_job(job)
                break
        check_stop()
        step("Searching" if rnd == 0 else "Searching again")
        seen = {s["url"] for s in sources}
        failures = []
        for q in queries:
            check_stop()
            try:
                hits = deps.search(q, per_search)
            except Exception as e:
                failures.append(str(e))
                continue
            for h in hits:
                if len(sources) >= max_pages or h["url"] in seen:
                    continue
                seen.add(h["url"])
                sources.append(
                    {
                        "n": len(sources) + 1,
                        "url": h["url"],
                        "title": clip(h.get("title") or "", 300) or None,
                        "query": q,
                        "status": "pending",
                        "relevant": False,
                        "notes": [],
                        "error": None,
                    }
                )
        if queries and len(failures) == len(queries) and not sources:
            raise RuntimeError(f"web search failed: {clip(failures[0], 200)}")
        _write_json(folder / "sources.json", sources)
        check_stop()

        # Read and note every pending page, several at once.
        pending = [i for i, s in enumerate(sources) if s["status"] == "pending"]
        step(f"Reading {len(pending)} pages")
        with ThreadPoolExecutor(max_workers=READERS) as pool:
            futures = {
                pool.submit(_read_one, dict(sources[i]), question, deps, job_id): i
                for i in pending
            }
            for fut in as_completed(futures):
                with _files:
                    sources[futures[fut]] = fut.result()
                    _write_json(folder / "sources.json", sources)
        check_stop()
        job["round"] = rnd + 1
        save_job(job)

    # 5. Write the report from the notes, citing sources by number.
    cited = [dict(s) for s in sources if s.get("relevant")]
    for i, s in enumerate(cited):
        s["n"] = i + 1
    if not cited:
        raise RuntimeError(
            "none of the pages it read had anything on the question. Try asking it differently."
        )
    step("Writing the report")
    budget, max_tokens = budgets(job.get("context"))
    title = plan.get("title") or clip(question, 120)
    report = llm.ask(
        SYSTEM,
        f"Question: {question}\n\nNumbered sources and what each says:\n{notes_text(cited, budget)}\n\n"
        "Write a research report in Markdown:\n"
        f'- Start with "# {title}".\n'
        '- Then "## Summary": 3-5 sentences that answer the question directly.\n'
        '- Then sections with "##" headings covering the findings. Use a table when comparing several things.\n'
        '- Then "## Where sources disagree or are missing".\n'
        "- Cite every claim with its source number in brackets, like [3] or [2][5]. "
        "Only cite the numbers above. Don't invent facts or sources.\n"
        "- Don't add a sources list; it is added after.",
        max_tokens,
    )
    report = clean_citations(report, len(cited)).strip()
    if not report.startswith("# "):
        report = f"# {title}\n\n{report}"
    lines = ["", "", "## Sources", ""]
    for s in cited:
        name = (s.get("title") or s["url"]).replace("[", "").replace("]", "")
        url = s["url"].replace(" ", "%20").replace("<", "%3C").replace(">", "%3E")
        lines.append(f"{s['n']}. [{name}](<{url}>)")
    report += "\n".join(lines) + "\n"
    _write(folder / "report.md", report)
    _write_json(folder / "cited.json", cited)
    job["summary"] = summary_section(report)


def _read_one(src: dict, question: str, deps: Deps, job_id: str) -> dict:
    if _stopped(job_id):
        return src
    try:
        _url, title, text = deps.read(src["url"])
    except Exception as e:
        src.update(status="failed", error=clip(str(e), 200))
        return src
    src["title"] = clip(title, 300) if title else src.get("title")
    try:
        v = deps.llm.ask_json(
            SYSTEM,
            f"Question: {question}\nThis page was found searching for: {src['query']}\n"
            f'Page ({src["url"]}):\n"""\n{text[:PAGE_CHARS]}\n"""\n\n'
            "What does this page say that helps answer the question? Return JSON only: "
            '{"relevant": true or false, "notes": [up to 6 items of {"claim": "one factual sentence", '
            '"quote": "the exact words from the page that support it"}]}. Use only this page.',
            900,
        )
    except Exception as e:
        src.update(status="failed", error=clip(str(e), 200))
        return src
    src["notes"] = _clean_notes(v.get("notes"))
    src["relevant"] = v.get("relevant") is True and bool(src["notes"])
    src["status"] = "read"
    return src
