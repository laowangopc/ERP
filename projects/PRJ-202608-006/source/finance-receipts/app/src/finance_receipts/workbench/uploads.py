"""Authenticated bounded upload transport and fixed-inbox provenance."""
import os
from pathlib import Path
import uuid
from fastapi import HTTPException
from starlette.datastructures import UploadFile
from starlette.concurrency import run_in_threadpool
from finance_receipts.ingest.evidence_store import EvidenceStore
from finance_receipts.ingest.file_validation import MAX_FILE_BYTES, validate_source_name
from finance_receipts.ingest.service import IngestService

MIMES={".pdf":"application/pdf",".png":"image/png",".jpg":"image/jpeg",".jpeg":"image/jpeg"}
MAX_BODY=MAX_FILE_BYTES+65536

async def bounded_form(request):
    try:
        length=request.headers.get("content-length")
        if length is not None and (int(length)<0 or int(length)>MAX_BODY):
            raise HTTPException(413,"文件过大，请选择不超过25MB的票据。")
    except ValueError as exc:
        raise HTTPException(400,"上传内容无效，请重新选择文件。") from exc
    body=bytearray()
    count=0
    async for chunk in request.stream():
        count+=1
        if count>4096 or len(chunk)>MAX_BODY-len(body):
            raise HTTPException(413,"文件过大，请选择不超过25MB的票据。")
        body.extend(chunk)
    request._body=bytes(body)
    try:
        return await request.form(max_files=1,max_fields=4,max_part_size=MAX_BODY)
    except (ValueError, HTTPException) as exc:
        raise HTTPException(422,"上传内容无效，请重新选择文件。") from exc

async def persist_upload(request, form):
    entries=list(form.multi_items())
    uploads=[v for k,v in entries if isinstance(v,UploadFile)]
    if len(uploads)!=1 or form.get("file") is not uploads[0]:
        raise HTTPException(422,"请选择一张PDF、PNG或JPEG票据。")
    uploaded=uploads[0]
    try:
        name=validate_source_name(uploaded.filename)
        # Windows alternate streams, device basenames and trailing-dot aliases.
        if any(c in name for c in ':<>"|?*') or name.endswith((".", " ")) or name.split(".")[0].upper() in {"CON","PRN","AUX","NUL",*[f"COM{i}" for i in range(1,10)],*[f"LPT{i}" for i in range(1,10)]}:
            raise ValueError("unsafe basename")
        if MIMES.get(Path(name).suffix.lower())!=uploaded.content_type:
            raise ValueError("mime mismatch")
        body=await uploaded.read(MAX_FILE_BYTES+1)
        if len(body)>MAX_FILE_BYTES:
            raise HTTPException(413,"文件过大，请选择不超过25MB的票据。")
        if not body:
            raise ValueError("empty")
    except ValueError as exc:
        raise HTTPException(422,"文件格式或名称不支持，请选择PDF、PNG或JPEG票据。") from exc
    finally:
        await uploaded.close()
    root=request.app.state.data_root
    def store():
        guard=EvidenceStore(root)
        parent=root/"inbox"/str(uuid.uuid4())
        guard._ensure_directories(parent)
        identity=guard._directory_identity(parent)
        path=parent/name
        with path.open("xb") as target:
            target.write(body)
            target.flush()
            os.fsync(target.fileno())
        if guard._directory_identity(parent)!=identity:
            raise ValueError("upload directory changed")
        guard._validate_chain(path)
        return IngestService(inbox=root/"inbox",data_root=root,engine=request.app.state.engine).accept(path,source_name=name)
    return await run_in_threadpool(store)
