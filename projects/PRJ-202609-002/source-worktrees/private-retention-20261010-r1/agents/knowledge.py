"""Read-only bridge to the separately governed company knowledge retriever.

The workbench neither builds an index nor stores source text. A result is shown
only while its original, currently effective company knowledge file still has
the hash recorded by the retriever.
"""

from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
import stat
from time import monotonic
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from core.strict_json import loads as strict_json_loads


SOURCE_PREFIX = "98-公司共享信息/知识库/"
SOURCE_INDEX = "98-公司共享信息/INDEX.md"
CORPUS_REGISTRY = "00-CEO决策/项目/PRJ-202608-004/rag/config/corpus.json"
HASH = re.compile(r"[0-9a-f]{64}\Z")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate registry key")
        result[key] = value
    return result


def _source_path(name):
    return isinstance(name, str) and (name == SOURCE_INDEX or (
        name.startswith(SOURCE_PREFIX) and name.endswith(".md")
        and "/" not in name[len(SOURCE_PREFIX):]))


def _loopback_origin(value):
    parsed = urlsplit(value or "")
    try:
        port = parsed.port
    except ValueError:
        port = None
    if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1"
            or value != f"http://127.0.0.1:{port}" or not port
            or not 1024 <= port <= 65535 or parsed.path or parsed.query or parsed.fragment):
        raise ValueError("knowledge service must be an exact loopback HTTP origin")
    return value


def _plain_directory(path):
    path = Path(path).absolute()
    if not path.is_dir():
        raise ValueError("knowledge source root is unavailable")
    for part in (path, *path.parents):
        if part.is_symlink() or (hasattr(part, "is_junction") and part.is_junction()):
            raise ValueError("linked knowledge source root is not supported")
    return path


def _metadata(raw):
    text = raw.decode("utf-8-sig", errors="strict")[:4096].replace("\r\n", "\n")
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---", 4)
    if end < 0:
        return None
    fields = {}
    for line in text[4:end].splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            key = key.strip()
            if key in fields:
                return None
            fields[key] = value.strip()
    if fields.get("状态") not in {"生效", "当前有效"} or not fields.get("版本"):
        return None
    return {"version": fields["版本"], "as_of": fields.get("事实截至") or fields.get("最后更新") or "未注明"}


def _one_line(value):
    return re.sub(r"\s+", " ", value).strip()


class KnowledgeGateway:
    def __init__(self, origin, source_root, *, transport=None):
        self.origin = _loopback_origin(origin)
        self.source_root = _plain_directory(source_root)
        self.transport = transport

    def _read_file(self, name):
        if not _source_path(name) and name != CORPUS_REGISTRY:
            return None
        relative = PurePosixPath(name)
        if relative.is_absolute() or any(part in {".", ".."} for part in relative.parts) or "\\" in name or ":" in name:
            return None
        source = self.source_root.joinpath(*relative.parts)
        for part in (source, *source.parents):
            if part == self.source_root.parent:
                break
            if part.is_symlink() or (hasattr(part, "is_junction") and part.is_junction()):
                return None
        try:
            before = source.lstat()
            limit = 2 * 1024 * 1024
            if (not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= limit
                    or before.st_nlink != 1 or getattr(before, "st_file_attributes", 0) & 0x400):
                return None
            with source.open("rb") as stream:
                raw = stream.read(limit + 1)
            after = source.lstat()
            signature = lambda value: (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_nlink)
            if len(raw) != before.st_size or signature(before) != signature(after):
                return None
            return raw
        except OSError:
            return None

    def _read_source(self, item):
        if not isinstance(item, dict) or not _source_path(item.get("source_path")):
            return None
        expected = item.get("source_hash")
        if not isinstance(expected, str) or not HASH.fullmatch(expected):
            return None
        raw = self._read_file(item["source_path"])
        return raw if raw is not None and sha256(raw).hexdigest() == expected else None

    def _catalog(self):
        """Read the current governed register; never discover or repair sources."""
        try:
            index = self._read_file(SOURCE_INDEX)
            registry = self._read_file(CORPUS_REGISTRY)
            if index is None or registry is None or _metadata(index) is None:
                raise ValueError("unavailable knowledge governance")
            rows = [tuple(cell.strip() for cell in line.strip().strip("|").split("|"))
                    for line in index.decode("utf-8-sig").splitlines() if line.lstrip().startswith("|")]
            declarations = [row for row in rows if row and row[0] == "KB-001"]
            if (len(declarations) != 1 or len(declarations[0]) < 5
                    or "`知识库/README.md`" not in declarations[0][2]
                    or re.split(r"[；;]", declarations[0][4], maxsplit=1)[0].strip() != "当前有效"):
                raise ValueError("knowledge registration is not current")
            payload = strict_json_loads(registry.decode("utf-8-sig"))
            if (not isinstance(payload, dict) or not isinstance(payload.get("version"), str)
                    or not payload["version"].strip() or len(payload["version"]) > 64
                    or not isinstance(payload.get("sources"), list) or len(payload["sources"]) > 4096):
                raise ValueError("invalid knowledge registry")
            sources, identifiers = {}, set()
            for row in payload["sources"]:
                if not isinstance(row, dict):
                    raise ValueError("invalid source registration")
                path, identifier = row.get("path"), row.get("doc_id")
                if (not isinstance(path, str) or not path or len(path) > 1024
                        or PurePosixPath(path).is_absolute() or "\\" in path or ":" in path
                        or any(part in {".", ".."} for part in path.split("/"))
                        or path in sources or not isinstance(identifier, str)
                        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", identifier)
                        or identifier in identifiers or row.get("access") not in {"public", "internal", "confidential", "restricted"}
                        or not isinstance(row.get("status"), str)
                        or not re.fullmatch(r"[FDCVPTH](?:/[FDCVPTH])*", row["status"])):
                    raise ValueError("ambiguous source registration")
                sources[path] = row
                identifiers.add(identifier)
            binding = sha256((sha256(index).hexdigest() + "\n" + sha256(registry).hexdigest()).encode("ascii")).hexdigest()
            return sources, binding
        except (ValueError, UnicodeError, OSError):
            raise HTTPException(503, "知识目录暂不可核验，请联系资料维护者更新后重新检索；不要按旧结果办理。") from None

    @staticmethod
    def _registered(item, catalog):
        if not isinstance(item, dict) or not isinstance(item.get("source_path"), str):
            return False
        row = catalog.get(item["source_path"])
        return bool(row and row["access"] in {"public", "internal"}
                    and "H" not in row["status"].split("/")
                    and all(item.get(key) == row[key] for key in ("doc_id", "status", "access")))

    def _source(self, item):
        raw = self._read_source(item)
        if raw is None:
            return None
        name = item["source_path"]
        try:
            start, end, excerpt = item.get("start_line"), item.get("end_line"), item.get("content")
            if (type(start) is not int or type(end) is not int or not isinstance(excerpt, str)
                    or not 1 <= start <= end or item.get("citation") != f"{name}:{start}"):
                return None
            lines = raw.decode("utf-8-sig").splitlines()
            if end > len(lines) or not _one_line(excerpt) or _one_line(excerpt) not in _one_line("\n".join(lines[start - 1:end])):
                return None
            return _metadata(raw)
        except (OSError, UnicodeError):
            return None

    def still_current(self, results):
        """Recheck every source after model I/O, including uncited excerpts.

        The original excerpt/line checks remain bound to the same byte hash.
        Do not refresh that hash here: a changed source requires a new search.
        """
        try:
            catalog, binding = self._catalog()
        except HTTPException:
            return False
        for item in results:
            if not self._registered(item, catalog) or item.get("catalog_hash") != binding:
                return False
            raw = self._read_source(item)
            if raw is None:
                return False
            try:
                metadata = _metadata(raw)
            except UnicodeError:
                return False
            if not metadata or metadata != {"version": item["version"], "as_of": item["as_of"]}:
                return False
        return True

    def search(self, query):
        catalog, binding = self._catalog()
        try:
            deadline = monotonic() + 8
            with httpx.Client(timeout=5, trust_env=False, follow_redirects=False,
                              transport=self.transport) as client:
                with client.stream('POST', self.origin + "/search", json={
                        "query": query, "top_k": 10, "max_access": "internal", "use_dense": False}) as response:
                    response.raise_for_status()
                    if response.headers.get('content-type','').split(';',1)[0].strip().lower() != 'application/json':
                        raise ValueError('Retriever JSON media type required.')
                    raw = bytearray()
                    for chunk in response.iter_bytes():
                        if monotonic() > deadline or len(raw) + len(chunk) > 512 * 1024:
                            raise ValueError('Retriever response exceeded its time or size boundary.')
                        raw.extend(chunk)
            payload = strict_json_loads(raw)
        except (httpx.HTTPError, ValueError):
            raise HTTPException(503, "公司知识检索暂不可用，请稍后重试；不要按旧结果办理。") from None
        if (not isinstance(payload, dict) or payload.get("query") != query
                or payload.get("max_access") not in {"public", "internal"}
                or not isinstance(payload.get("results"), list)):
            raise HTTPException(503, "知识检索返回异常，请稍后重试；不要按旧结果办理。")
        results = []
        skipped = 0
        for item in payload["results"][:50]:
            if not self._registered(item, catalog):
                skipped += 1
                continue
            metadata = self._source(item)
            if not metadata:
                skipped += 1
                continue
            if not all(isinstance(item.get(key), str) for key in ("chunk_id", "title", "content", "status", "citation")):
                skipped += 1
                continue
            citation = item["citation"]
            if not re.fullmatch(re.escape(item["source_path"]) + r":[1-9][0-9]*", citation):
                skipped += 1
                continue
            results.append({
                "title": item["title"][:160], "excerpt": item["content"][:1200],
                "citation": citation, "status": item["status"][:40],
                "version": metadata["version"], "as_of": metadata["as_of"],
                "source_path": item["source_path"], "source_hash": item["source_hash"],
                "doc_id": item["doc_id"], "access": item["access"], "catalog_hash": binding,
            })
            if len(results) == 5:
                break
        return {"mode": "source-verified-local-retrieval", "results": results,
                "skipped": skipped, "answer": (
                    "找到已核对原文件的资料摘录；请结合状态和日期判断能否用于当前事项。" if results
                    else "没有找到可核对的当前资料。可缩小关键词，或请资料负责人更新知识索引。"),
                "data_boundary": "只检索公司已登记的知识页；没有读取票据、合同或员工原件，没有调用云模型。"}
