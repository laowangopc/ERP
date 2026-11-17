"""Read-only complete native physical-count result and every directly referenced original."""
from io import BytesIO
from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from core.archive_bundle import ArchiveBundle, without_bytes, safe_id
from core.asset_inventory_verify import FORMAT, RECORD_FORMAT, SCOPE, original_path, sources, source, verify
from core.store import Conflict, Missing

README = '''# 盘点记录与原件

保存所选已结束批次的开始时台账、每次实物盘点、各次差异处理决定、结束时结果及直接引用原件。后续领还、转移或处置不会替换本包的历史事实。
本包不证明资产现在的位置或状况，不包含未引用的采购、付款、维修或完整员工档案；完整性核验也不证明原件真实、批准权限或财务核销。未结束或已取消的盘点不能当成完成结果。
未保留的旧差异处理历史不能用今天的台账补造。资料以后变化，旧下载不能撤回；请仅交给有权接收的人。
使用可信来源的校验器运行 python -I -S Verify-Archive.py 包路径；只读、不解压、不联网。不要执行来源不明ZIP中的脚本。PASS只核对包内完整性及所保留的关系，不是可信签名或专业结论。
'''


def inventory_packet(assets, inventory_id, mode):
    with assets.service.lock, assets.store.connect() as db:
        row=assets.inventory(inventory_id,db)
        if row['data']['status']!='closed':
            raise Conflict('本批盘点尚未结束或已经取消，请先逐件核对并完成盘点。')
        try:
            references=set()
            for owner,item in row['data']['items'].items():
                for count in item['counts']:
                    references.update((owner,ref) for ref in count['evidence_ids'])
                    if count.get('resolution'):
                        references.update((owner,ref) for ref in count['resolution']['evidence_ids'])
                if item.get('resolution'):
                    references.update((owner,ref) for ref in item['resolution']['evidence_ids'])
            bundle=ArchiveBundle();originals=[]
            for owner,ref in sorted(references):
                metadata,raw=assets.files.read(owner,ref,db)
                path=original_path(owner,ref)
                originals.append({**metadata,'path':path})
                bundle.add(path,raw,'asset-inventory-original',owner_id=owner,id=ref)
                bundle.guard(lambda owner=owner,ref=ref:assets.files.read(owner,ref,db)[0],metadata)
            bundle.json('inventory/record.json',{'format':RECORD_FORMAT,'inventory':without_bytes(row),'originals':originals},'asset-inventory-record')
            bundle.add('README.md',README.encode('utf-8'),'instructions')
            bundle.add('Verify-Archive.py',source(),'verification-tool')
            bundle.sources=sources(row,originals)
            bundle.guard(lambda:assets.inventory(inventory_id,db),row)
            raw=bundle.finish(format=FORMAT,domain='admin',mode=mode,scope=SCOPE,
                inventory={'id':row['id'],'version':row['version'],'status':'closed'},asset_count=len(row['data']['items']),
                checked_on=assets.today().isoformat(),historical_only=True,current_asset_validated=False,
                professional_approval_verified=False,source_authenticity_verified=False)
            verify(BytesIO(raw))
            return raw
        except (Missing,KeyError,TypeError,ValueError,UnicodeError):
            raise Conflict('盘点资料未能完整归档，请核对各次差异处理记录与原件后重试。') from None


class AssetInventoryArchive:
    def __init__(self, service, auth, *, mode):
        self.assets,self.auth,self.mode=service.assets,auth,mode
        router=self.router=APIRouter(prefix='/api/admin/assets/inventories',dependencies=[Depends(auth.read)])

        def authorized(inventory_id,request):
            while True:
                auth.read(request)
                with service.lock:
                    if auth.lock.acquire(blocking=False):
                        try:
                            auth.read(request)
                            raw=inventory_packet(self.assets,inventory_id,self.mode)
                            auth.read(request)
                            return Response(raw,media_type='application/zip',headers={
                                'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
                                'Content-Disposition':'attachment; filename="asset-inventory-'+safe_id(inventory_id)+'.zip"'})
                        finally:
                            auth.lock.release()
                # Never hold the domain lock while waiting for upload/logout's authority lock.
                with auth.lock:
                    auth.read(request)

        @router.get('/{inventory_id}/archive')
        async def download(inventory_id:str,request:Request):
            return await run_in_threadpool(authorized,inventory_id,request)
