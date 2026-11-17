"""Scoped historical-report requirements; queued for concentrated tests."""
from core.erp_office_reports import OfficeReports, sheets_for
from decimal import Decimal


def test_wider_report_history_kept_but_cannot_be_downloaded_by_narrow_owner():
    row={'id':'report-1','data':{'meta':{'actor':{'roles':['REVIEWER'],'display_name':'测试审批人'}},
         'files':{'xlsx':{'name':'测试.xlsx','size':1,'sha256':'0'*64}}}}
    employee=OfficeReports.present(row,{'roles':['BUSINESS_USER']})
    reviewer=OfficeReports.present(row,{'roles':['REVIEWER']})
    assert employee['can_download'] is False
    assert reviewer['can_download'] is True
    assert employee['meta']==reviewer['meta']


def test_current_and_previous_approvals_are_explicit_and_do_not_overwrite_each_other():
    previous={'actor':'old-reviewer','actor_identity':{'display_name':'测试原审批人'},'occurred_on':'2026-09-01',
              'amounts':[{'key':'expense','amount':'90.00','reason':'核减'}],'note':'原意见'}
    current={'actor':'new-reviewer','actor_identity':{'display_name':'测试新审批人'},'occurred_on':'2026-09-02',
             'amounts':[{'key':'expense','amount':'80.00','reason':'更正后核减'}],'note':'更正后意见'}
    detail={'summary':{'kind':'reimbursement','code':'TEST-RB','title':'测试报销','status':'approved',
                       'amount':'100.00','owner':{'display_name':'测试经办人'}},
            'reimbursement':{'data':{'facts':{'lines':[]},'history':[],'approval_history':[previous],'approval':current}},
            'requested':'100.00','approved':'80.00','paid':'0.00','net':'0.00','remaining':'80.00','originals':[]}
    sheets=dict(sheets_for(detail,{'number':'TEST-REPORT','created_at':'2026-09-02','actor':{'display_name':'测试生成人'},'reason':'测试'}))
    rows=sheets['审批记录']
    assert rows[1][0]=='测试原审批人' and rows[1][-1]=='历史记录'
    assert rows[2][0]=='测试新审批人' and rows[2][-1]=='是'
    assert '原意见' in rows[1] and '更正后意见' in rows[2]
    assert detail['reimbursement']['data']['approval_history']==[previous]


def test_financial_report_retains_allocation_and_release_actors_and_reasons():
    detail={'summary':{'kind':'reimbursement','code':'TEST-RB','title':'测试报销','status':'returned',
                       'amount':'100.00','owner':{'display_name':'测试经办人'}},
        'reimbursement':{'data':{'facts':{'lines':[]},'history':[],'approval_history':[],'approval':None}},
        'settlements':[{'data':{'direction':'payment','amount':'80.00','actor':'operator-1',
            'actor_identity':{'display_name':'测试原登记人'},'occurred_on':'2026-09-01','reference':'TEST-PAY',
            'note':'原付款归属','release':{'actor':'operator-2','actor_identity':{'display_name':'测试更正人'},
            'occurred_on':'2026-09-02','note':'重新核对归属'}}}], 'originals':[]}
    rows=dict(sheets_for(detail,{'number':'TEST-REPORT','created_at':'2026-09-02',
                              'actor':{'display_name':'测试生成人'},'reason':'更正后报告'}))['财务登记与核对']
    assert rows[1][1]=='测试原登记人' and rows[1][3]==Decimal('80.00')
    assert rows[2][1]=='测试更正人' and rows[2][-1]=='重新核对归属'
