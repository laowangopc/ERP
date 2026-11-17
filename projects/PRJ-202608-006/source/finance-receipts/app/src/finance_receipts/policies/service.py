"""Search a finite reviewed source registry, never arbitrary files or invoice data.

All current entries are technical references. Adding an approved policy requires
an explicit reviewed registry change with source ownership/version/date/hash.
"""
from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import unicodedata

from finance_receipts.backup.sqlite_snapshot import lock_path, read_bounded_stable_file
from finance_receipts.persistence.models import validate_controlled_relative_path


MAX_SOURCE_BYTES = 64 * 1024
MAX_RESULTS = 10
MAX_EXCERPT = 480
PROJECT_ROOT = Path(__file__).absolute().parents[4]


@dataclass(frozen=True)
class Source:
    source_id: str
    relative_path: str
    digest: str
    title: str
    version: str
    source_date: str | None
    source_status: str
    domain: str = "technical_guidance"


# These are immutable trust anchors in reviewed code, not a user-editable index.
# No company-approved financial/tax policy has been registered.
SOURCES = (
    Source("FIN-DESIGN", "docs/superpowers/specs/2026-08-21-finance-receipt-archive-design.md",
           "d1d2c1684197a57828f8ab3bf08e02a3cef7c2690ae24e582436b61e248d9372",
           "公司财务票据归档闭环设计规格", "v1.1", "2026-08-21", "design_specification"),
    Source("FIN-HARNESS-GUIDE", "harness-profile/README.md",
           "6301e679fc598ba7a83794b41a18b7bc75d7bd5c4c2598a8c87f5b7ec6fac636",
           "Finance Harness profile 操作说明", "sha256:6301e679fc59", None, "technical_reference"),
)
TOPIC_QUERIES = {
    "classification_boundary": "分类候选",
    "review_boundary": "人工确认",
    "archive_boundary": "归档",
    "budget_boundary": "预算",
}


class PolicySourcesUnavailable(RuntimeError):
    pass


def _read_source(source: Source) -> str:
    validate_controlled_relative_path(source.relative_path)
    path = PROJECT_ROOT / source.relative_path
    with ExitStack() as guards:
        ancestors = [guards.enter_context(lock_path(parent, label="policy source directory",
            directory=True, allow_write_share=True)) for parent in reversed(path.parents)]
        held = guards.enter_context(lock_path(path, label="policy source", directory=False,
                                             allow_write_share=False, read_content=True))
        body = read_bounded_stable_file(PROJECT_ROOT, path, label="policy source", max_bytes=MAX_SOURCE_BYTES)
        held.recheck()
        for guard in ancestors:
            guard.recheck()
        if sha256(body).hexdigest() != source.digest:
            raise PolicySourcesUnavailable("registered policy source is unavailable")
        return body.decode("utf-8").replace("\r\n", "\n")


def search_policies(*, query: str, domain: str, topic: str | None = None) -> dict:
    if (type(query) is not str or not 1 <= len(query) <= 120 or not query.strip()
            or any(unicodedata.category(c).startswith("C") for c in query)
            or domain not in {"technical_guidance", "approved_policy"}):
        raise ValueError("invalid policy search")
    query = query.strip()
    tokens = query.casefold().split()
    sources = tuple(source for source in SOURCES if source.domain == domain)
    results = []
    # Read/verify every source in this domain before returning even an empty match.
    # A changed/missing source is unavailable, never a successful empty answer.
    try:
        documents = [(source, _read_source(source)) for source in sources]
    except (OSError, RuntimeError, ValueError) as exc:
        raise PolicySourcesUnavailable("registered policy sources are unavailable") from exc
    for source, text in documents:
        section = source.title
        for index, block in enumerate(text.split("\n\n")):
            block = block.strip()
            if block.startswith("#"):
                section = block.splitlines()[0][:160]
            lowered = block.casefold()
            if not block or not all(token in lowered for token in tokens):
                continue
            first = lowered.find(tokens[0])
            start = max(0, first - 80) if len(block) > MAX_EXCERPT else 0
            excerpt = block[start:start + MAX_EXCERPT]
            results.append({
                "policy_id": f"{source.source_id}-{index}", "title": source.title,
                "status": "candidate", "effective_date": None, "summary": excerpt,
                "source_id": source.source_id, "source_title": source.title,
                "source_status": source.source_status, "source_date": source.source_date,
                "version": source.version, "source_digest": source.digest, "section": section,
            })
            if len(results) == MAX_RESULTS:
                break
        if len(results) == MAX_RESULTS:
            break
    return {"topic": topic, "query": query, "domain": domain, "candidates": results,
            "status": "ok" if sources else "no_registered_sources"}
