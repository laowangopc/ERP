"""HC-005/006: all policy sources are fixed, bounded, versioned and fail closed."""
from dataclasses import replace
from pathlib import Path

import pytest

from finance_receipts.policies import service


def test_hc005_registered_source_fragments_have_real_provenance():
    result=service.search_policies(query="人工确认",domain="technical_guidance")
    assert result["status"]=="ok" and result["candidates"]
    assert len(result["candidates"])<=10
    for item in result["candidates"]:
        source=next(s for s in service.SOURCES if s.source_id==item["source_id"])
        assert item["summary"] in service._read_source(source)
        assert item["source_digest"]==source.digest


@pytest.mark.parametrize("case",["missing","changed","oversize","outside","symlink"])
def test_hc006_bad_registered_source_returns_unavailable_not_empty_success(tmp_path,monkeypatch,case):
    source=service.SOURCES[0]
    target=tmp_path/"source.md"
    if case=="changed":target.write_text("forged sensitive source",encoding="utf-8")
    if case=="oversize":target.write_bytes(b"x"*(service.MAX_SOURCE_BYTES+1))
    if case=="symlink":
        original=tmp_path/"original.md";original.write_text("private",encoding="utf-8")
        try:target.symlink_to(original)
        except OSError:pytest.skip("Windows symlink privilege unavailable")
    relative="../outside.md" if case=="outside" else "source.md"
    monkeypatch.setattr(service,"PROJECT_ROOT",tmp_path)
    monkeypatch.setattr(service,"SOURCES",(replace(source,relative_path=relative),))
    with pytest.raises(service.PolicySourcesUnavailable):
        service.search_policies(query="发票",domain="technical_guidance")


def test_hc006_approved_domain_does_not_read_technical_sources(monkeypatch):
    monkeypatch.setattr(service,"_read_source",lambda *_:pytest.fail("wrong domain read"))
    assert service.search_policies(query="发票",domain="approved_policy")["status"]=="no_registered_sources"


@pytest.mark.parametrize("query",["", " ", "x"*121,"a\nb","a\x7fb","a\u202eb"])
def test_hc006_invalid_queries_rejected(query):
    with pytest.raises(ValueError):service.search_policies(query=query,domain="technical_guidance")
