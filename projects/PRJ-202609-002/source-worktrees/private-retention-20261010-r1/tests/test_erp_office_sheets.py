"""Synthetic source-import cases queued until the overall development freeze."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile,ZIP_DEFLATED
import socket

import pytest
from core.erp_attribution_documents import workbook
from core.erp_office_reports import spreadsheet_sheets
from core.office_spreadsheet import read_workbook,suggest_row,suggested_mapping,preflight,validate_business_original
from core.office_sheet_source import SheetImport,validate_source_import
from core.workflow_files import validate_file
from core.store import Conflict

ORIGINAL='00000000-0000-4000-8000-000000000001'


def example():
    return workbook([('报销明细',[
        ['费用项目','发生日期','商家','费用说明','申请金额','交易编号','整笔金额'],
        ['办公费用','2026-10-01','测试文具商店','测试文具','100.00','00001234','100.00'],
        ['合计','','','','100.00','',''],
    ]),('另批资料',[['项目','金额'],['测试差旅','50.00']])])


def rewritten(raw,part,change):
    out=BytesIO()
    with ZipFile(BytesIO(raw)) as archive,ZipFile(out,'w',ZIP_DEFLATED) as writer:
        for item in archive.infolist():
            value=archive.read(item)
            writer.writestr(item.filename,change(value) if item.filename==part else value)
    return out.getvalue()


def test_xlsx_reader_keeps_original_row_sheet_and_text_identifier_without_network(monkeypatch):
    def forbidden(*args,**kwargs):raise AssertionError('No document network allowed')
    monkeypatch.setattr(socket.socket,'connect',forbidden)
    raw=example();table=read_workbook(raw,'报销明细')
    assert table['sha256']==sha256(raw).hexdigest() and table['rows'][1]['row']==2
    assert table['rows'][1]['cells'][5]['value']=='00001234'
    assert len(table['sheets'])==2 and table['formulas_calculated'] is False
    assert suggested_mapping(table,'reimbursement')['amount']==4


def test_formula_and_error_cells_are_retained_as_evidence_and_never_suggest_amounts():
    # Inject a formula at a known source cell, without asking a workbook engine
    # to calculate anything or supplying a trusted cached monetary value.
    import re
    raw=rewritten(example(),'xl/worksheets/sheet1.xml',lambda data:re.sub(br'<c r="E2"[^>]*>.*?</c>',b'<c r="E2"><f>SUM(E1:E9)</f><v>999999</v></c>',data,count=1))
    row=read_workbook(raw)['rows'][1]
    assert row['cells'][4]['kind']=='formula'
    suggestion=suggest_row(row,{'amount':4},'reimbursement')
    assert suggestion['fields']['amount'] is None and suggestion['issues']


def test_numeric_identifiers_percentages_and_ambiguous_money_require_manual_entry():
    row={'row':2,'cells':[{'column':0,'kind':'number','value':'1234','format':'General'},
        {'column':1,'kind':'number','value':'0.1','format':'0%'},
        {'column':2,'kind':'text','value':'1,2,3.00','format':'General'}]}
    suggestion=suggest_row(row,{'source_reference':0,'amount':1,'source_amount':2},'reimbursement')
    assert all(value is None for value in suggestion['fields'].values())


def test_actual_row_bounds_are_checked_even_when_dimension_lies():
    raw=rewritten(example(),'xl/worksheets/sheet1.xml',lambda data:data.replace(b'r="3"',b'r="201"').replace(b'A3',b'A201'))
    with pytest.raises(ValueError):preflight(raw)


def test_hidden_rows_are_rejected_instead_of_silently_omitted():
    raw=rewritten(example(),'xl/worksheets/sheet1.xml',lambda data:data.replace(b'<row r="2">',b'<row r="2" hidden="1">'))
    with pytest.raises(ValueError):preflight(raw)


def test_external_relationships_macros_and_unsafe_zip_paths_are_rejected():
    raw=rewritten(example(),'xl/_rels/workbook.xml.rels',lambda data:data.replace(b'<Relationship ',b'<Relationship TargetMode="External" ',1))
    with pytest.raises(ValueError):preflight(raw)
    raw=rewritten(example(),'[Content_Types].xml',lambda data:data.replace(b'spreadsheetml.sheet.main+xml',b'ms-excel.sheet.macroEnabled.main+xml'))
    with pytest.raises(ValueError):preflight(raw)
    out=BytesIO()
    with ZipFile(out,'w') as writer:writer.writestr('../xl/workbook.xml','<invalid/>')
    with pytest.raises(ValueError):preflight(out.getvalue())


def test_only_business_evidence_explicitly_enables_xlsx_other_domains_keep_existing_types():
    raw=example()
    with pytest.raises(ValueError):validate_file('TEST-expenses.xlsx',raw)
    assert validate_business_original('TEST-expenses.xlsx',raw)['sha256']==sha256(raw).hexdigest()


def source_context():
    raw=example();metadata={'filename':'TEST-expenses.xlsx','sha256':sha256(raw).hexdigest()}
    files=SimpleNamespace(read=lambda record,original,db:(metadata,raw))
    source={'original_id':ORIGINAL,'sha256':metadata['sha256'],'sheet':'报销明细','mode':'replace',
        'mapping':{'category':0,'expense_on':1,'merchant':2,'description':3,'amount':4,'source_reference':5,'source_amount':6},
        'rows':[{'row':2,'line_key':'xl_source_2','reviewed':True}]}
    line={'key':'xl_source_2','category':'办公费用','expense_on':'2026-10-01','merchant':'测试文具商店',
        'description':'测试文具','amount':'100.00','receipt_id':None,'exception_reason':'见随单原表与原始交易凭据',
        'merchant_exception':'','source_reference':'00001234','source_amount':'100.00'}
    row={'id':'claim','data':{'facts':{'lines':[]}}}
    return files,row,source,line


def test_verified_provenance_keeps_unselected_scope_and_does_not_confirm_an_invoice():
    files,row,source,line=source_context()
    result=validate_source_import(files,row,None,source,[line],'reimbursement',[ORIGINAL])
    assert result['rows'][0]['row']==2 and result['rows'][0]['accepted']==line
    assert result['other_sheets']==['另批资料'] and result['unselected_rows']==[1,3]
    assert result['invoice_confirmation_created'] is False and result['formulas_calculated'] is False
    assert result['rows'][0]['changed_fields']==[]


def test_manual_corrections_are_kept_alongside_original_suggested_values():
    files,row,source,line=source_context();line['description']='人工核对后补充文具用途'
    result=validate_source_import(files,row,None,source,[line],'reimbursement',[ORIGINAL])
    assert result['rows'][0]['suggested']['description']=='测试文具'
    assert result['rows'][0]['accepted']['description']==line['description']
    assert result['rows'][0]['changed_fields']==['description']


def test_import_rejects_stale_original_missing_evidence_and_unknown_fields():
    files,row,source,line=source_context()
    with pytest.raises(Conflict):validate_source_import(files,row,None,{**source,'sha256':'0'*64},[line],'reimbursement',[ORIGINAL])
    with pytest.raises(Conflict):validate_source_import(files,row,None,source,[line],'reimbursement',[])
    with pytest.raises(ValueError):validate_source_import(files,row,None,{**source,'mapping':{'not_a_business_field':0}},[line],'reimbursement',[ORIGINAL])


def test_append_cannot_replace_original_lines_or_duplicate_a_source_row():
    files,row,source,line=source_context();old={**deepcopy(line),'key':'old_line'};row['data']['facts']['lines']=[old]
    source['mode']='append'
    result=validate_source_import(files,row,None,source,[old,line],'reimbursement',[ORIGINAL])
    assert result['mode']=='append'
    with pytest.raises(Conflict):validate_source_import(files,row,None,source,[{**old,'amount':'99.00'},line],'reimbursement',[ORIGINAL])
    with pytest.raises(Conflict):validate_source_import(files,row,None,source,[line],'reimbursement',[ORIGINAL])
    with pytest.raises(ValueError):SheetImport.model_validate({**source,'rows':source['rows']*2})


def test_report_contains_original_row_changes_and_exclusion_reasons_without_new_amount_total():
    files,row,source,line=source_context()
    record=validate_source_import(files,row,None,source,[line],'reimbursement',[ORIGINAL])
    event={'sheet_import':record,'actor_identity':{'display_name':'测试经办人'},'occurred_on':'2026-10-01','note':'核对原表'}
    detail={'summary':{'kind':'reimbursement'},'reimbursement':{'data':{'history':[event]}}}
    sheets=spreadsheet_sheets(detail)
    assert sheets[0][1][1][2:4]==['报销明细','2']
    assert '不因导入另加计金额' in sheets[0][1][1][-1]
    assert any('整张工作表' in row for row in sheets[1][1])


def test_invalid_dates_or_excess_precision_are_not_rounded_into_business_facts():
    row={'row':2,'cells':[{'column':0,'kind':'text','value':'2026-02-30'},
        {'column':1,'kind':'number','value':'123.456'}]}
    result=suggest_row(row,{'expense_on':0,'amount':1},'reimbursement')
    assert result['fields']=={'expense_on':None,'amount':None}


def test_incomplete_dates_are_unresolved_and_sheet_identifiers_keep_spaces():
    row={'row':2,'cells':[{'column':0,'kind':'text','value':'2026-10'}]}
    assert suggest_row(row,{'expense_on':0},'reimbursement')['fields']['expense_on'] is None
    _,_,source,_=source_context()
    assert SheetImport.model_validate({**source,'sheet':' 费用明细 '}).sheet==' 费用明细 '
