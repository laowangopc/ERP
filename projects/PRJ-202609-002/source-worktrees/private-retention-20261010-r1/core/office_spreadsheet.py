"""Bounded, local, read-only XLSX suggestions. No formulas are calculated.

Reuse the pinned openpyxl/defusedxml reader already used by the local DSH
document worker. Original bytes stay in native application evidence.
"""
from datetime import date,datetime
from decimal import Decimal,InvalidOperation
from hashlib import sha256
from importlib.metadata import version,PackageNotFoundError
from io import BytesIO
from pathlib import PurePosixPath
import math
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile,BadZipFile

from core.workflow_files import validate_file

XLSX_MIME='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
MAX_BYTES=4_000_000
MAX_ROWS=200
MAX_COLUMNS=30
MAX_SHEETS=10
FIELDS={
    'reimbursement':{'category':'费用项目','expense_on':'发生日期','merchant':'商家','description':'费用说明',
        'amount':'申请金额','exception_reason':'其他依据说明','source_reference':'交易编号','source_amount':'整笔金额'},
    'purchase':{'description':'采购项目','specification':'规格','category':'类别','quantity':'数量','unit':'单位','estimated_unit_price':'预计单价'},
}
ALIASES={'expense_on':['日期','费用日期'],'amount':['金额','金额（元）','申请金额（元）'],
    'source_reference':['交易或行程编号','订单号'],'estimated_unit_price':['单价','单价（元）'],
    'merchant':['商户','供应商'],'description':['说明','摘要','项目名称']}


def preflight(raw):
    if not 0<len(raw)<=MAX_BYTES:raise ValueError('请选择不超过 4 MB 的普通 Excel 文件。')
    if not raw.startswith(b'PK\x03\x04'):raise ValueError('文件不是普通 .xlsx，请用 Excel 另存后上传。')
    try:
        with ZipFile(BytesIO(raw)) as archive:
            items=archive.infolist();seen=set();cells=0
            if len(items)>1024 or sum(item.file_size for item in items)>16_000_000:raise ValueError()
            for item in items:
                name=item.filename;lower=name.casefold();path=PurePosixPath(name)
                if (lower in seen or path.is_absolute() or '..' in path.parts or '\\' in name or ':' in name or
                    item.flag_bits&1 or item.file_size>4_000_000 or item.file_size>max(item.compress_size,1)*200 or
                    (item.external_attr>>16)&0o170000==0o120000):raise ValueError()
                seen.add(lower)
                if any(token in lower for token in ('vbaproject','macro','/embeddings/','/activex/','externallinks/','connections.xml','querytables/')):
                    raise ValueError()
                if lower.endswith(('.xml','.rels')):
                    content=archive.read(item).decode('utf-8-sig')
                    if '<!DOCTYPE' in content.upper() or '<!ENTITY' in content.upper():raise ValueError()
                    root=ET.fromstring(content)
                    count=0;stack=[(root,0)]
                    while stack:
                        node,depth=stack.pop();count+=1
                        if depth>64 or count>100_000:raise ValueError()
                        if node.attrib.get('TargetMode','').casefold()=='external':raise ValueError()
                        if lower.startswith('xl/worksheets/'):
                            if node.tag.endswith(('}row','}col')) and node.attrib.get('hidden','').lower() in {'1','true'}:raise ValueError()
                            if node.tag.endswith('}row') and not 1<=int(node.attrib.get('r','0'))<=MAX_ROWS:raise ValueError()
                            if node.tag.endswith('}c'):
                                match=re.fullmatch(r'([A-Z]{1,3})([1-9][0-9]{0,6})',node.attrib.get('r',''))
                                if not match:raise ValueError()
                                col=0
                                for letter in match[1]:col=col*26+ord(letter)-64
                                if col>MAX_COLUMNS or int(match[2])>MAX_ROWS:raise ValueError()
                        if node.tag.endswith('}c'):cells+=1
                        if cells>60_000:raise ValueError()
                        stack.extend((child,depth+1) for child in node)
                    if any(any(token in (node.attrib.get('ContentType','')+' '+node.attrib.get('Type','')).casefold()
                               for token in ('macroenabled','vbaproject','oleobject','activex','/control')) for node in root.iter()):raise ValueError()
            if not {'[content_types].xml','xl/workbook.xml'}<=seen:raise ValueError()
    except (ValueError,BadZipFile,UnicodeError,ET.ParseError,RuntimeError,OSError,NotImplementedError):
        raise ValueError('表格无法安全读取，请显示隐藏行列、移除宏和外部链接，保留 200 行、30 列内的明细后另存为普通 .xlsx。') from None


def validate_business_original(filename,raw):
    if not filename.lower().endswith('.xlsx'):return validate_file(filename,raw)
    if len(filename)>160:raise ValueError('文件名过长，请缩短后上传。')
    # Reuse the existing filename policy without changing other domain types.
    validate_file(filename[:-5]+'.txt',b'xlsx filename check')
    read_workbook(raw)
    return {'filename':filename,'mime':XLSX_MIME,'size':len(raw),'sha256':sha256(raw).hexdigest()}


def read_workbook(raw,sheet=None):
    preflight(raw)
    try:
        if version('openpyxl')!='3.1.5' or version('defusedxml')!='0.7.1':raise ValueError('表格读取组件版本不匹配，请联系维护人员。')
    except PackageNotFoundError:raise ValueError('缺少表格读取组件，请联系维护人员完成本机依赖部署。') from None
    import defusedxml  # Import before openpyxl chooses its XML implementation.
    from openpyxl import load_workbook
    book=None
    try:
        book=load_workbook(BytesIO(raw),read_only=True,data_only=False,keep_links=False)
        if not 1<=len(book.worksheets)<=MAX_SHEETS:raise ValueError('工作表超过 10 个，请保留需要的工作表后上传。')
        summaries=[]
        for ws in book.worksheets:
            if (ws.max_row or 0)>MAX_ROWS or (ws.max_column or 0)>MAX_COLUMNS:
                raise ValueError('每张工作表最多 200 行、30 列，请保留需要的明细后上传。')
            summaries.append({'name':ws.title,'state':ws.sheet_state,'rows':ws.max_row or 0,'columns':ws.max_column or 0})
        target=sheet or next((ws.title for ws in book.worksheets if ws.sheet_state=='visible'),book.worksheets[0].title)
        if target not in book.sheetnames:raise ValueError('未找到所选工作表，请重新选择。')
        ws=book[target];rows=[];content_chars=0
        # Ignore neither hidden content nor formulas: expose their locations;
        # human selection is explicit. Declared dimensions are not trusted to
        # truncate parsing: inspect the actual cells inside the bounded grid.
        for number,row in enumerate(ws.iter_rows(min_row=1,max_row=MAX_ROWS+1,max_col=MAX_COLUMNS+1),1):
            cells=[];present=False
            for column,cell in enumerate(row):
                value=cell.value;kind='empty'
                if value is not None:
                    if number>MAX_ROWS or column>=MAX_COLUMNS:raise ValueError('表格实际内容超出读取范围，请拆分后上传。')
                    present=True
                    if cell.data_type=='f':
                        kind='formula';value=value if isinstance(value,str) else getattr(value,'text',None) or '复杂公式，原文见原表'
                    elif cell.data_type=='e':kind='error';value=str(value)
                    elif isinstance(value,datetime):kind='date';value=value.isoformat()
                    elif isinstance(value,date):kind='date';value=value.isoformat()
                    elif type(value) is bool:kind='boolean'
                    elif isinstance(value,(float,int)):
                        if isinstance(value,float) and not math.isfinite(value):raise ValueError('表格含无法读取的数字，请核对后上传。')
                        kind='number';value=str(value)
                    elif isinstance(value,str):kind='text'
                    else:kind='unsupported';value='暂不支持的单元格类型：'+type(value).__name__
                    if isinstance(value,str) and (len(value)>2000 or any(ord(c)<32 and c not in '\n\t' for c in value)):
                        raise ValueError('表格单元格内容过长或含不可读字符，请整理后上传。')
                cell_format=getattr(cell,'number_format','General') or 'General'
                if len(cell_format)>500:raise ValueError('表格数字格式过长，请另存为普通格式后上传。')
                content_chars+=len(value) if isinstance(value,str) else 0
                content_chars+=len(cell_format)
                if content_chars>1_000_000:raise ValueError('表格展开内容过多，请保留需要的明细并分批上传。')
                if column<MAX_COLUMNS:cells.append({'column':column,'kind':kind,'value':value,'format':cell_format})
            if present:rows.append({'row':number,'cells':cells})
        return {'sha256':sha256(raw).hexdigest(),'sheets':summaries,'sheet':target,'rows':rows,
            'columns':max((max((c['column']+1 for c in row['cells'] if c['value'] is not None),default=0) for row in rows),default=0),
            'formulas_calculated':False,'requires_human_confirmation':True}
    except ValueError:raise
    except Exception:raise ValueError('表格无法读取，请另存为普通 .xlsx 后重新上传。') from None
    finally:
        if book is not None:book.close()


def suggested_mapping(table,kind):
    if not table['rows']:return {}
    cells=table['rows'][0]['cells'];result={}
    for field,label in FIELDS[kind].items():
        names={label,*ALIASES.get(field,[])}
        candidates=[cell['column'] for cell in cells if cell['kind']=='text' and cell['value'].strip() in names]
        if len(candidates)==1:result[field]=candidates[0]
    return result


def suggest_row(row,mapping,kind):
    cells={cell['column']:cell for cell in row['cells']};fields={};issues=[]
    for field,column in mapping.items():
        cell=cells.get(column,{'kind':'empty','value':None});value=cell['value']
        try:
            if cell['kind'] in {'formula','error','unsupported','boolean','empty'}:raise ValueError()
            if field in {'amount','source_amount','estimated_unit_price','quantity'}:
                if '%' in cell.get('format','') or cell.get('format','').replace(' ','')==';;;':raise ValueError()
                text=str(value).strip().removeprefix('￥').removeprefix('¥').strip()
                if not re.fullmatch(r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?',text):raise ValueError()
                number=Decimal(text.replace(',',''))
                places=3 if field=='quantity' else 2
                if not number.is_finite() or number<0 or number>Decimal('999999999999.99') or number!=number.quantize(Decimal(1).scaleb(-places)):
                    raise ValueError()
                value=format(number,'f')
            elif field=='expense_on':
                if cell['kind'] not in {'date','text'}:raise ValueError()
                value=str(value).strip().split('T')[0]
                parts=[p for p in re.split(r'[-/年月日]',value) if p]
                value=date(*map(int,parts)).isoformat()
            elif field=='source_reference' and cell['kind']!='text':raise ValueError()
            else:
                if cell['kind']!='text':raise ValueError()
                value=str(value).strip()
            if kind=='purchase' and field=='category':value={'资产':'asset','耗材':'consumable','服务':'service'}.get(value,value)
            limits={'reimbursement':{'category':80,'merchant':160,'description':500,'exception_reason':1000,'source_reference':160},
                    'purchase':{'description':120,'specification':300,'unit':20}}
            if field in limits[kind] and len(str(value))>limits[kind][field]:raise ValueError()
            if kind=='purchase' and field=='category' and value not in {'asset','consumable','service'}:raise ValueError()
            fields[field]=value
        except (ValueError,TypeError,InvalidOperation):
            fields[field]=None;issues.append(FIELDS[kind][field]+'需对照原表手动填写')
    return {'row':row['row'],'fields':fields,'issues':issues,'possible_total':any(cell['kind']=='text' and str(cell['value']).strip() in {'合计','总计','小计'} for cell in row['cells'])}
