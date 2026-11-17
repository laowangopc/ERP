"""Native evidence preview and human-confirmed expense/procurement XLSX import."""
from uuid import UUID
from fastapi import APIRouter,Depends,HTTPException,Query,Request
from pydantic import ConfigDict,Field
from core.contracts import Input
from core.erp_office import Kind
from core.office_spreadsheet import read_workbook,suggested_mapping,suggest_row,FIELDS
from core.office_sheet_source import SheetImport
from core.write_authority import protected_write


class SheetColumns(Input):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=False)
    sheet:str=Field(min_length=1,max_length=31)
    mapping:dict[str,int]=Field(min_length=1,max_length=8)
    after_row:int=Field(ge=0,le=200,strict=True)


class OfficeSheets:
    def __init__(self,office):
        self.office,self.auth,self.lock=office,office.auth,office.lock
        self.router=APIRouter(prefix='/api/erp/office',dependencies=[Depends(self.auth.read)])

        @self.router.get('/{kind}/{record_id}/spreadsheets/{original_id}')
        def preview(kind:Kind,record_id:UUID,original_id:UUID,request:Request,
                    sheet:str|None=Query(default=None,max_length=31),identity=Depends(self.auth.read)):
            office.require();native=office.native[kind];action='edit' if kind=='reimbursement' else 'plan'
            with self.lock,native.store.connect() as db:
                row=native.files.owner(str(record_id),db)
                office.policy.authority(kind,row,action,identity)
                metadata,raw=native.files.read(str(record_id),str(original_id),db)
                if not metadata['filename'].lower().endswith('.xlsx'):raise HTTPException(422,'请选择本申请已上传的 Excel 原件。')
            table=read_workbook(raw,sheet)
            self.auth.read(request);office.policy.authority(kind,row,action,identity)
            return {'original':metadata,'table':table,'mapping':suggested_mapping(table,kind),'fields':FIELDS[kind]}

        @self.router.post('/{kind}/{record_id}/spreadsheets/{original_id}/suggest')
        def suggest(kind:Kind,record_id:UUID,original_id:UUID,body:SheetColumns,request:Request,identity=Depends(self.auth.write)):
            office.require();native=office.native[kind];action='edit' if kind=='reimbursement' else 'plan'
            if not set(body.mapping)<=set(FIELDS[kind]) or any(type(v) is not int or not 0<=v<30 for v in body.mapping.values()):
                raise ValueError('请重新选择本业务的对应列。')
            with self.lock,native.store.connect() as db:
                row=native.files.owner(str(record_id),db);office.policy.authority(kind,row,action,identity)
                metadata,raw=native.files.read(str(record_id),str(original_id),db)
                if not metadata['filename'].lower().endswith('.xlsx'):raise ValueError('请选择本申请已上传的 Excel 原件。')
            table=read_workbook(raw,body.sheet)
            suggestions=[suggest_row(row,body.mapping,kind) for row in table['rows'] if row['row']>body.after_row]
            self.auth.write(request);office.policy.authority(kind,row,action,identity)
            return {'rows':suggestions,'sha256':table['sha256'],'sheet':body.sheet,'requires_human_confirmation':True}

        from finance_operations.reimbursements import Edit
        from people_domain.purchases import Plan
        class ExpenseImport(Input):
            command:Edit
            source:SheetImport
        class PurchaseImport(Input):
            command:Plan
            source:SheetImport

        def register(kind,model,action):
            @self.router.post('/'+kind+'/{record_id}/spreadsheets/apply')
            def apply(record_id:UUID,body:model,request:Request,identity=Depends(self.auth.write)):
                office.require()
                saved=protected_write(self.auth,self.lock,request,identity,
                    lambda guard:office.native[kind].change(str(record_id),action,body.command,identity['username'],
                        guard=guard,office_identity=identity,office_import=body.source.model_dump(mode='json')))
                return office.safe_result(saved,identity)
        register('reimbursement',ExpenseImport,'edit');register('purchase',PurchaseImport,'plan')
