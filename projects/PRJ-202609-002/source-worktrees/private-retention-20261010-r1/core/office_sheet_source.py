"""Human-selected XLSX row provenance, verified inside native mutations."""
from copy import deepcopy
from decimal import Decimal
from typing import Literal
from uuid import UUID
from pydantic import ConfigDict,Field,model_validator
from core.contracts import Input
from core.office_spreadsheet import FIELDS,read_workbook,suggest_row
from core.store import Conflict,encoded


class SheetRow(Input):
    row:int=Field(ge=1,le=200,strict=True)
    line_key:str=Field(pattern=r'^[A-Za-z0-9_][A-Za-z0-9_-]{0,39}$')
    reviewed:Literal[True]


class SheetImport(Input):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=False)
    original_id:UUID
    sha256:str=Field(pattern=r'^[a-f0-9]{64}$')
    sheet:str=Field(min_length=1,max_length=31)
    mode:Literal['append','replace']
    mapping:dict[str,int]=Field(min_length=1,max_length=8)
    rows:list[SheetRow]=Field(min_length=1,max_length=60)

    @model_validator(mode='after')
    def unique(self):
        if len({r.row for r in self.rows})!=len(self.rows) or len({r.line_key for r in self.rows})!=len(self.rows):
            raise ValueError('同一原表行或业务明细不能重复选择。')
        if any(type(v) is not int or not 0<=v<30 for v in self.mapping.values()):raise ValueError('请重新选择对应列。')
        return self


def comparable(line):
    value=deepcopy(line)
    for field in ('amount','source_amount','quantity','estimated_unit_price'):
        if value.get(field) is not None:value[field]=format(Decimal(str(value[field])).normalize(),'f')
    return value


def validate_source_import(files,row,db,value,new_lines,kind,evidence):
    source=SheetImport.model_validate(value)
    if not set(source.mapping)<=set(FIELDS[kind]):raise ValueError('所选列与本次业务不一致，请重新选择。')
    if str(source.original_id) not in {str(ref) for ref in evidence}:
        raise Conflict('本次办理依据须包含所导入的 Excel 原件。')
    metadata,raw=files.read(row['id'],str(source.original_id),db)
    if not metadata['filename'].lower().endswith('.xlsx') or metadata['sha256']!=source.sha256:
        raise Conflict('原表已有变化，请重新读取并核对。')
    table=read_workbook(raw,source.sheet)
    rows={item['row']:item for item in table['rows']}
    key='key' if kind=='reimbursement' else 'line_id'
    accepted={line[key]:line for line in new_lines}
    old=row['data']['facts']['lines'] if kind=='reimbursement' else (row['data'].get('procurement') or {}).get('lines',[])
    old_keys={line[key] for line in old};selected_keys={item.line_key for item in source.rows}
    if len(accepted)!=len(new_lines) or not selected_keys<=set(accepted):raise Conflict('原表行与业务明细对应关系有误，请重新核对。')
    if source.mode=='append':
        if selected_keys&old_keys or set(accepted)!=old_keys|selected_keys:
            raise Conflict('追加导入不能重复已有明细或遗漏原行，请重新核对。')
        if any(comparable(accepted[line[key]])!=comparable(line) for line in old):
            raise Conflict('追加导入不能同时改写原明细，请单独修改或选择替换明细。')
    elif set(accepted)!=selected_keys:raise Conflict('替换导入须逐项对应所选原表行，请重新核对。')
    provenance=[]
    for selected in source.rows:
        if selected.row not in rows:raise Conflict('所选原表行为空或已超出范围，请重新核对。')
        original=rows[selected.row];suggestion=suggest_row(original,source.mapping,kind)
        line=accepted[selected.line_key]
        def same(field,hint):
            value=line.get(field)
            if value is None or hint is None:return (value is None or value=='') and (hint is None or hint=='')
            if field in {'amount','source_amount','estimated_unit_price','quantity'}:return Decimal(str(value))==Decimal(str(hint))
            return str(value)==str(hint)
        changes=[field for field,hint in suggestion['fields'].items() if not same(field,hint)]
        provenance.append({'row':selected.row,'line_key':selected.line_key,'source_cells':[
            {'field':field,**original['cells'][column]} for field,column in source.mapping.items()],
            'suggested':suggestion['fields'],'issues':suggestion['issues'],'accepted':deepcopy(line),
            'changed_fields':changes,'reviewed':True,'possible_total':suggestion['possible_total']})
    result={'format':'office-sheet-source/1','original_id':str(source.original_id),'filename':metadata['filename'],
        'sha256':source.sha256,'sheet':source.sheet,'mode':source.mode,'mapping':dict(source.mapping),'rows':provenance,
        'other_sheets':[s['name'] for s in table['sheets'] if s['name']!=source.sheet],
        'unselected_rows':[number for number in rows if number not in {item.row for item in source.rows}],
        'formulas_calculated':False,'invoice_confirmation_created':False}
    if len(encoded(result).encode('utf-8'))>1024*1024:raise Conflict('所选原表行内容过多，请减少本次选择并分批核对。')
    return result
