"""Immutable current-scope personal income/coverage and cumulative reports."""
import base64
from copy import deepcopy
from hashlib import sha256
from typing import Literal
from urllib.parse import quote
from uuid import UUID
from fastapi import Depends,Request
from fastapi.responses import Response
from core.erp_business.api import BusinessCommand
from core.erp_business.repository import fields,timestamp
from core.erp_business.reporting import Reporting
from core.erp_attribution_documents import workbook
from core.payroll_receipt_models import Kind
from core.payroll_receipt_sources import PREFIX,digest
from core.store import Conflict,Missing,encoded
from core.write_authority import protected_write

REPORT=PREFIX+'report'
STATES={'draft':'待核对','pending':'待核准','approved':'已核准','returned':'已退回','void_pending':'作废待核准','voided':'已作废','cancelled':'已取消'}
EVENTS={'edit':'修改','submit':'提交核准','approve':'核准','return':'退回核对','withdraw':'撤回','cancel':'取消草稿','request_void':'申请作废','approve_void':'核准作废','reject_void':'保留原记录','original.uploaded':'补充原件'}
LABELS={'opening':'本单位年度期初','income':'个人实际工资发生','coverage':'累计发生区间核对'}


class PayrollReceiptReports:
    def __init__(self,receipts):
        self.c,self.store=receipts,receipts.store;router=receipts.router;auth=receipts.auth

        @router.get('/{kind}/{object_id}/reports')
        def listing(kind:Kind,object_id:UUID,request:Request,before:UUID|None=None,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                owner=receipts.get(str(object_id),kind,identity,db);mode=receipts.authority(owner,identity,db,'read')
                where="kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.owner_id')=?";args=[REPORT,identity['tenant_id'],owner['id']]
                if mode=='self':where+=" AND json_extract(data,'$.audience')='self'"
                if before:
                    old=db.execute('SELECT rowid FROM records WHERE '+where+' AND id=?',[*args,str(before)]).fetchone()
                    if not old:raise Missing('报告查询位置已变化，请从最新报告重新查询。')
                    where+=' AND rowid<?';args.append(old['rowid'])
                rows=[dict(x) for x in db.execute("SELECT id,json_extract(data,'$.at') AS at,json_extract(data,'$.source_version') AS source_version,json_extract(data,'$.report_type') AS report_type FROM records WHERE "+where+' ORDER BY rowid DESC LIMIT 101',args)]
            receipts.read_guard(request,identity,kind,{owner['id']:mode});return {'items':rows[:100],'next':rows[99]['id'] if len(rows)>100 else None}

        @router.post('/{kind}/{object_id}/reports')
        def create(kind:Kind,object_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.create(kind,str(object_id),body,request,identity)

        @router.get('/{kind}/{object_id}/reports/{report_id}/{format}')
        def download(kind:Kind,object_id:UUID,report_id:UUID,format:Literal['xlsx','html'],request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                row,mode=self.authority(kind,str(object_id),str(report_id),identity,db);file=row['data']['files'][format]
                try:
                    if len(file['content_base64'])>4*((8*1024*1024+2)//3):raise ValueError()
                    raw=base64.b64decode(file['content_base64'],validate=True)
                except (ValueError,KeyError,TypeError):raise Conflict('旧累计报告无法核对，请保留原报告并重新生成。') from None
                if len(raw)!=file['size'] or sha256(raw).hexdigest()!=file['sha256']:raise Conflict('旧累计报告完整性待核对，请保留原报告。')
            receipts.read_guard(request,identity,kind,{str(object_id):mode})
            with self.store.readonly() as db:self.authority(kind,str(object_id),str(report_id),identity,db)
            return Response(raw,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' if format=='xlsx' else 'text/html; charset=utf-8',headers={
                'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Content-SHA256':file['sha256'],'Content-Disposition':"attachment; filename*=UTF-8''"+quote('工资累计来源报告-'+str(report_id)+'.'+format,safe='')})

    def authority(self,kind,object_id,report_id,identity,db):
        owner=self.c.get(object_id,kind,identity,db);mode=self.c.authority(owner,identity,db,'read')
        meta=db.execute("SELECT kind,json_extract(data,'$.tenant_id') AS tenant,json_extract(data,'$.owner_id') AS owner,json_extract(data,'$.audience') AS audience FROM records WHERE id=?",(report_id,)).fetchone()
        if not meta or meta['kind']!=REPORT or meta['tenant']!=identity['tenant_id'] or meta['owner']!=object_id or mode=='self' and meta['audience']!='self':raise Missing('未找到当前账号可下载的本记录累计报告。')
        return self.store.get(report_id,db),mode

    def create(self,kind,object_id,body,request,identity):
        value=fields(body.fields,('income_on','sequence','snapshot_sha256'))
        cumulative=bool(value)
        if cumulative and (kind!='opening' or set(value)!={'income_on','sequence','snapshot_sha256'}):raise Conflict('累计报告请从本年度期初的累计查询结果生成。')
        with self.store.readonly() as db:
            mode=self.c.authority(self.c.get(object_id,kind,identity,db),identity,db,'read')
            if cumulative and mode!='payroll':raise Missing('累计来源复核请由已分配薪资岗位的账号办理。')
        key='payroll-receipt-report:'+digest([identity['tenant_id'],identity['username'],kind,object_id,body.key])
        def operation(db):
            owner=self.c.get(object_id,kind,identity,db)
            if self.c.authority(owner,identity,db,'read')!=mode or owner['version']!=body.version:raise Conflict('原累计记录或可见范围已有变化，请重新打开后保存报告。')
            view=self.c.present(owner,identity,db);snapshot={'view':view,'cumulative':None}
            if cumulative:
                if type(value['sequence']) is not int or not isinstance(value['income_on'],str):raise Conflict('请核对本次实际发生日期及当日顺序。')
                try:result=self.c.snapshot(object_id,value['income_on'],value['sequence'],identity,db)
                except (ValueError,ArithmeticError):raise Conflict('请核对累计日期、顺序及金额。') from None
                if result['view_sha256']!=value['snapshot_sha256']:raise Conflict('累计来源、原版本或排除清单已有变化，请重新查询并核对后生成报告。')
                snapshot['cumulative']=result
            if db.execute("SELECT count(*) FROM records WHERE kind=? AND json_extract(data,'$.owner_id')=?",(REPORT,object_id)).fetchone()[0]>=500:raise Conflict('本记录历史报告较多，请先安排完整归档。')
            if len(encoded(snapshot).encode())>8*1024*1024:raise Conflict('累计历史较多，请先安排完整归档。')
            sheets=self.sheets(snapshot);raw={'xlsx':workbook(sheets),'html':Reporting.report_html(sheets).replace('采购与财务中文报告','工资累计来源中文报告').replace('采购、库存、应付、付款与总账报告','工资累计来源中文报告').encode('utf-8')}
            if any(len(x)>8*1024*1024 for x in raw.values()):raise Conflict('累计报告内容较多，请先安排完整归档。')
            report=self.c.o.native._insert(db,REPORT,{'tenant_id':identity['tenant_id'],'owner_id':object_id,'audience':mode,'report_type':'cumulative' if cumulative else kind,
                'source_version':owner['version'],'source_sha256':digest(snapshot),'at':timestamp(),'actor':self.c.actor(identity),'reason':body.reason,'snapshot':snapshot,
                'files':{k:{'size':len(v),'sha256':sha256(v).hexdigest(),'content_base64':base64.b64encode(v).decode('ascii')} for k,v in raw.items()}})
            return {'id':report['id'],'at':report['data']['at'],'source_version':owner['version']}
        def perform(guard):
            def checked():
                result=guard();self.c.p.basic(identity)
                with self.store.readonly() as db:
                    if self.c.authority(self.c.get(object_id,kind,identity,db),identity,db,'read')!=mode:raise Conflict('薪资岗位或员工关联已有变化，请重新保存当前可见报告。')
                    old=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(key,)).fetchone()
                    if old:self.authority(kind,object_id,old['id'],identity,db)
                return result
            return self.store.command(key,['payroll-receipt-report/1',identity['tenant_id'],identity['username'],kind,object_id,mode,body.model_dump(mode='json')],operation,guard=checked)
        return protected_write(self.c.auth,self.c.lock,request,identity,perform,extra_guard=lambda:self.c.p.basic(identity))

    def sheets(self,snapshot):
        view=snapshot['view'];d=view['data'];f=d['fields'];kind=view['kind'];basis=(d.get('source') or {}).get('basis') or {}
        facts=[['项目','内容'],['记录类型',LABELS[kind]],['原记录ID',view['id']],['原记录版本',view['version']],['编号',f['code']],['名称',f['name']],
            ['员工ID',f['employee_id']],['年度',f['tax_year']],['当前状态',STATES[d['status']]],['更正前原记录',d['replaces_id'] or '首次编制'],['范围','本单位工资收入与已预扣核对；不认定税务申报或已缴入国库']]
        facts.extend([['员工工号',view['employee']['data']['code']],['员工姓名',view['employee']['data']['name']],['版本采用情况','已被后续核准版本替代，保留原历史' if view['superseded'] else '原记录已作废，保留历史' if d['status']=='voided' else '按本记录当前状态核对']])
        facts.append(['原依据核对',view['check'].get('message') or view['check'].get('error') or ('本人原核准投影，没有重新核对后台来源' if view['mode']=='self' else '尚未核准或当前依据待重核' if view['check']['needs_recheck'] else '当前来源与核准记录可核对')])
        details=[['项目','金额或核对内容']]
        if kind=='opening':details.extend([['接续日期',f['managed_from']],*[['期初'+label,f['opening'][key]] for key,label in (('income','收入'),('exempt','免税收入'),('withheld','已预扣税额'))]])
        elif kind=='income':details.extend([['发生方式','零净额核对' if f.get('settlement_mode','bank')=='zero_net' else '银行到账'],['实际日期',f['paid_on']],['同日顺序',f['sequence']],*[['实际'+label,f['amounts'][key]] for key,label in (('income','收入'),('exempt','免税收入'),('withheld','已预扣税额'))],['员工扣款',f['deductions']],['个人到账净额',f['net_paid']]])
        else:details.extend([['核对开始日期',f['starts_on']],['核对结束日期',f['ends_on']],['无发生原因',f['zero_reason'] or '有已核准发生，按清单核对']])
        result=[('累计记录核对',facts),('金额日期与口径',details)]
        if view['mode']=='payroll':
            source_rows=[['项目','原单关联或采用依据']]
            if kind=='income':
                if f.get('settlement_mode','bank')=='zero_net':
                    original=basis.get('zero_net') or {}
                    source_rows.extend([[label,original.get(key,'待核对')] for key,label in (('accrual_id','费用原单ID'),('accrual_version','费用原单版本'),('accrual_code','费用原单编号'),('journal_id','原费用凭证ID'),('release_id','核准工资汇总ID'),('accounting_posted_on','原费用账务日期'))])
                    source_rows.extend([['零净额结算依据',f['settlement_reference']],['结算原件ID',f['settlement_original_id']],['现金口径','本次个人净额为零，未登记银行到账；收入和已预扣按本次核准事实计入累计。']])
                else:
                    payment=basis.get('payment') or {}
                    source_rows.extend([[label,payment.get(key,'待核对')] for key,label in (('payment_id','实际付款ID'),('payment_code','实际付款编号'),('accrual_id','费用原单ID'),('release_id','核准工资汇总ID'),('bank_reference','原付款银行凭据'),('journal_id','实际资金凭证ID'))])
                    source_rows.extend([['原付款账务日期',payment.get('accounting_posted_on','待核对')],['个人回单定位',f['bank_line_reference']]])
                source_rows.extend([['本次个人实际日期',f['paid_on']],['原工资批次ID',f['batch_id']],['原工资批次版本',f['batch_version']],['已预扣核对依据',f['withholding_reference']]])
            else:source_rows.append(['核对依据',f['basis_reference']])
            history=[['日期','办理','办理人','原因','原版本','原状态','原金额与日期']]
            for event in d['history']:
                previous=event['previous'];pf=previous['fields']
                summary='；'.join(label+'：'+str(pf[k]) for k,label in (('managed_from','接续日期'),('paid_on','实际日期'),('starts_on','核对开始'),('ends_on','核对结束'),('net_paid','个人到账净额')) if k in pf)
                for key,label in (('opening','期初'),('amounts','实际')):
                    if key in pf:summary+='；'+label+'：'+'，'.join(name+' '+str(pf[key][k]) for k,name in (('income','收入'),('exempt','免税收入'),('withheld','已预扣税额')))
                history.append([event['at'],EVENTS[event['action']],event['actor']['display_name'],event['reason'],event['previous_version'],STATES[previous['status']],summary])
            result.extend([('原工资付款与核对依据',source_rows),('修改核准与作废记录',history)])
            if kind=='coverage':
                pins=[['原个人发生ID','核准版本','原核准摘要']]+[[x['id'],x['approved_version'],x['sha256']] for x in f['receipts']]
                original_totals=[['原区间合计','金额（元）']]+[[label,(basis.get('period_totals') or {}).get(k,'尚未确认')] for k,label in (('income','原收入'),('exempt','原免税收入'),('withheld','原已预扣税额'))]
                result.extend([('区间原发生清单',pins),('原核准区间金额',original_totals)])
        originals=[['原件ID','名称','摘要','本人可见']]+[[x['id'],x.get('filename',x.get('error','待核对')),x.get('sha256',''),'是' if x.get('employee_visible') else '否'] for x in view['originals']]
        result.append(('本记录原始依据',originals))
        cumulative=snapshot['cumulative']
        if cumulative:
            figures=[['来源','累计收入','累计免税收入','累计已预扣税额']]+[[label,*[cumulative['totals'][key][k] for k in ('income','exempt','withheld')]] for key,label in (('opening','本单位期初'),('managed','接续后已核准发生'),('this_employer','本单位前期合计'))]
            used=[['个人发生ID','编号','发生方式','实际日期','同日顺序','核准版本','收入','免税收入','已预扣税额','计入依据']]+[[x['id'],x['code'],'零净额核对' if x.get('settlement_mode','bank')=='zero_net' else '银行到账',x['paid_on'],x['sequence'],x['approved_version'],*[x['amounts'][k] for k in ('income','exempt','withheld')],'本次实际日期及顺序之前的已核准个人发生，不把累计收入等同现金到账'] for x in cumulative['included']]
            excluded=[['个人发生ID','编号','排除原因']]+[[x['id'],x['code'],x['reason']] for x in cumulative['excluded']]
            coverage=[['原核对区间ID','区间编号','开始日期','结束日期','核准版本','采用摘要']]+[[x['id'],x['code'],x['starts_on'],x['ends_on'],x['approved_version'],x['sha256']] for x in cumulative['coverage']]
            result.extend([('本次前期累计汇总',figures),('计入的个人发生',used),('排除原因',excluded),('完整区间核对依据',coverage)])
        return result
