"""Retained salary scheme/calculation reports; current payroll/personal scopes."""
import base64
from hashlib import sha256
from typing import Literal
from urllib.parse import quote
from uuid import UUID
from fastapi import Depends,Request
from fastapi.responses import Response
from core.compensation_models import Kind,STATES
from core.compensation_sources import PREFIX,digest
from core.erp_business.api import BusinessCommand
from core.erp_business.repository import fields,timestamp
from core.erp_business.reporting import Reporting
from core.erp_attribution_documents import workbook
from core.store import Conflict,Missing
from core.write_authority import protected_write

REPORT='report'
ACTION_LABELS={'edit':'修改方案','submit':'提交核准','approve':'核准方案','return':'退回核对','withdraw':'撤回','cancel':'取消草稿',
    'request_deactivate':'申请停用','approve_deactivate':'核准停用','reject_deactivate':'保留启用','calculate':'保存测算','original.uploaded':'补充依据'}


class CompensationReports:
    def __init__(self,compensation):
        self.c,self.store=compensation,compensation.store
        router,auth=compensation.router,compensation.auth

        @router.post('/{kind}/{object_id}/reports')
        def create(kind:Kind,object_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.create(kind,str(object_id),body,request,identity)

        @router.get('/{kind}/{object_id}/reports')
        def reports(kind:Kind,object_id:UUID,request:Request,before:UUID|None=None,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                row=compensation.get(str(object_id),kind,identity,db);mode=compensation.authority(row,identity,db,'read')
                where="kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.owner_id')=?";args=[PREFIX+REPORT,identity['tenant_id'],row['id']]
                if mode=='self':where+=" AND json_extract(data,'$.audience')='self'"
                if before:
                    prior=db.execute('SELECT rowid FROM records WHERE '+where+' AND id=?',[*args,str(before)]).fetchone()
                    if not prior:raise Missing('报告查询位置已变化，请从最新报告重新查询。')
                    where+=' AND rowid<?';args.append(prior['rowid'])
                rows=[dict(x) for x in db.execute("SELECT id,json_extract(data,'$.at') AS at,json_extract(data,'$.source_version') AS source_version,json_extract(data,'$.audience') AS audience FROM records WHERE "+where+' ORDER BY rowid DESC LIMIT 101',args)]
            compensation.read_guard(request,identity,kind,{row['id']:mode});return {'items':rows[:100],'next':rows[99]['id'] if len(rows)>100 else None}

        @router.get('/{kind}/{object_id}/reports/{report_id}/{format}')
        def download(kind:Kind,object_id:UUID,report_id:UUID,format:Literal['xlsx','html'],request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                report,mode=self.authority(kind,str(object_id),str(report_id),identity,db);file=report['data']['files'][format]
                try:raw=base64.b64decode(file['content_base64'],validate=True)
                except (KeyError,ValueError,TypeError):raise Conflict('旧薪资报告无法核对，请保留原报告并重新生成。') from None
                if len(raw)!=file['size'] or sha256(raw).hexdigest()!=file['sha256']:raise Conflict('旧薪资报告完整性待核对，请保留原报告并重新生成。')
            compensation.read_guard(request,identity,kind,{str(object_id):mode})
            with self.store.readonly() as db:self.authority(kind,str(object_id),str(report_id),identity,db)
            return Response(raw,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' if format=='xlsx' else 'text/html; charset=utf-8',
                headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Content-SHA256':file['sha256'],
                    'Content-Disposition':"attachment; filename*=UTF-8''"+quote('薪资方案与测算报告-'+str(report_id)+'.'+format,safe='')})

    def authority(self,kind,object_id,report_id,identity,db):
        owner=self.c.get(object_id,kind,identity,db);mode=self.c.authority(owner,identity,db,'read')
        meta=db.execute("SELECT kind,json_extract(data,'$.tenant_id') AS tenant,json_extract(data,'$.owner_id') AS owner,json_extract(data,'$.audience') AS audience FROM records WHERE id=?",(report_id,)).fetchone()
        if not meta or meta['kind']!=PREFIX+REPORT or meta['tenant']!=identity['tenant_id'] or meta['owner']!=object_id or mode=='self' and meta['audience']!='self':raise Missing('未找到当前账号可查看的本薪资报告。')
        return self.store.get(report_id,db),mode

    def create(self,kind,object_id,body,request,identity):
        fields(body.fields,());key='compensation-report:'+digest([identity['tenant_id'],identity['username'],body.key])
        with self.store.readonly() as db:mode=self.c.authority(self.c.get(object_id,kind,identity,db),identity,db,'read')
        def operation(db):
            owner=self.c.get(object_id,kind,identity,db)
            if owner['version']!=body.version:raise Conflict('原薪资资料已有变化，请刷新后保存新报告。')
            view=self.c.present(owner,identity,db)
            if view['mode']!=mode:raise Conflict('可见范围已有变化，请重新保存本次报告。')
            sheets=self.sheets(view);raw={'xlsx':workbook(sheets),'html':Reporting.report_html(sheets).replace('采购与财务中文报告','薪资方案与测算中文报告').replace('采购、库存、应付、付款与总账报告','薪资方案与测算中文报告').encode('utf-8')}
            if any(len(x)>8*1024*1024 for x in raw.values()):raise Conflict('本次报告较大，请先核对完整归档安排。')
            row=self.c.insert(REPORT,{'tenant_id':identity['tenant_id'],'owner_id':object_id,'owner_kind':kind,'source_version':owner['version'],'audience':mode,
                'at':timestamp(),'actor':self.c.actor(identity),'reason':body.reason,'snapshot':view,'files':{k:{'size':len(v),'sha256':sha256(v).hexdigest(),'content_base64':base64.b64encode(v).decode('ascii')} for k,v in raw.items()}},db)
            return {'id':row['id'],'at':row['data']['at'],'source_version':owner['version']}
        def perform(guard):
            def checked():
                current=guard()
                with self.store.readonly() as db:
                    if self.c.authority(self.c.get(object_id,kind,identity,db),identity,db,'read')!=mode:raise Conflict('薪资岗位或员工关联已有变化，请重新打开当前可见资料。')
                    old=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(key,)).fetchone()
                    if old:self.authority(kind,object_id,old['id'],identity,db)
                return current
            return self.store.command(key,['compensation.report',identity['tenant_id'],identity['username'],kind,object_id,body.model_dump(mode='json')],operation,guard=checked)
        return protected_write(self.c.auth,self.c.lock,request,identity,perform,extra_guard=lambda:self.c.p.basic(identity))

    def sheets(self,view):
        row=view['record'];d=row['data'];f=d['fields'];check=view['check'];kind=row['kind'].removeprefix(PREFIX)
        facts=[['项目','内容'],['名称',f['name']],['编号',f['code']],['类别',{'structure':'工资结构','tax_rule':'税规则版本','assignment':'员工薪资方案','calculation':'工资测算'}[kind]],
            ['状态',STATES[d['status']]],['原记录ID',row['id']],['原记录版本',row['version']],['原核准版本',(d.get('approved') or {}).get('version','尚未核准')],
            ['原更正记录',d.get('replaces_id') or '首次登记'],['查看范围','薪资办理' if view['mode']=='payroll' else '本人方案'],['依据情况','本人原核准方案投影，未重新测算' if check.get('personal_projection_only') else check.get('error') or ('当前依据需重核' if check['needs_recheck'] else '按原核准方案核对')],
            ['用途','工资方案和测算核对；不是已发布工资单、税务申报或付款回执。']]
        if f.get('employee_id'):facts.append(['员工ID',f['employee_id']])
        if f.get('period'):facts.append(['工资月份',f['period']])
        for key,label in [('starts_on','生效日期'),('ends_on','结束日期'),('method','税务口径'),('legal_reference','规则依据'),('applicability','适用情形')]:
            if key in f:facts.append([label,{'resident_wage_cumulative':'居民工资薪金累计预扣核对','manual_verified':'凭原依据人工核对税额'}.get(f[key],f[key])])
        components=f.get('components') or d.get('structure',{}).get('components') or (d.get('basis',{}).get('structure',{}).get('approved',{}).get('fields',{}).get('components',[]))
        items=[['项目代码','名称','类别','计量方式','税务用途','单位','绩效等级系数']]+[[x['code'],x['name'],{'earning':'收入','deduction':'员工扣款','employer':'单位承担'}[x['category']],
            {'fixed':'固定金额','quantity_rate':'数量乘单价','performance_grade':'核准绩效等级系数'}[x['basis']],{'taxable_earning':'应税收入','exempt_earning':'核对免税收入','eligible_deduction':'核对专项扣除','post_tax_deduction':'税后扣款','employer_cost':'单位成本'}[x['tax_treatment']],x['unit'],'；'.join(a['grade']+'='+a['factor'] for a in x['grade_factors'])] for x in components]
        values=[['工资项目','核准单价或金额']]+[[x['component_code'],x['unit_amount']] for x in f.get('values',[])]
        calculated=d.get('calculated') or {};lines=[['分段','项目','类别','单价','数量或折算系数','绩效系数','金额','员工方案ID','采用版本','开始日期','结束日期','计入依据']]
        calculation_basis=calculated.get('basis') or {};event=calculation_basis.get('income_event');prior=(calculation_basis.get('prior_receipts') or {}).get('snapshot')
        prior_sources=[['来源类型','原记录ID','原编号','核准版本','实际日期或开始日期','同日顺序或结束日期','采用摘要']]
        prior_totals=[['累计项目','期初','接续实际发生','本单位前期合计']]
        if kind=='calculation':
            facts.extend([['预计实际收入日期',event['on'] if event else '旧核准版本未登记，保留原测算口径'],['本员工同日收入顺序',event['sequence'] if event else '旧版本未登记'],
                ['税务核对月份',calculation_basis.get('tax_period','旧版本保留工资月份口径')],['前期累计来源',{'confirmed_receipts':'本单位核准实际收入台账','manual_certificate':'凭完整累计依据人工核对','manual_tax':'凭原依据人工核对本期税额'}.get(calculation_basis.get('prior_income_mode'),'旧版本保留原人工核对依据')],
                ['日期用途','预计实际日期用于测算与来源选择，不构成已到账、已申报或付款证明。']])
            current=check.get('prior_receipts_current')
            if current:facts.append(['保存报告时的来源检查',current['message']])
        if prior:
            facts.extend([['前期累计范围','只含本单位已核准期初及接续实际发生，不含本次或后续发生；其他扣除仍凭依据人工核对。'],['前期累计采用摘要',prior['sha256']]])
            prior_sources.append(['本单位期初',prior['opening_id'],'',prior['opening_approved_version'],'','',prior['opening_sha256']])
            for calculation_id in prior.get('source_calculation_ids',[]):
                prior_sources.append(['采用的前期工资测算',calculation_id,'','','','',
                    '由累计来源快照保留；原测算版本和历史报告继续在对应薪资记录中核对'])
            for x in prior['coverage']:prior_sources.append(['连续核对区间',x['id'],x['code'],x['approved_version'],x['starts_on'],x['ends_on'],x['sha256']])
            for x in prior['included']:prior_sources.append(['前期零净额核对' if x.get('settlement_mode','bank')=='zero_net' else '前期银行到账',x['id'],x['code'],x['approved_version'],x['paid_on'],x['sequence'],x['sha256']])
            for k,label in [('income','收入'),('exempt','免税收入'),('withheld','已预扣税额')]:prior_totals.append([label,prior['totals']['opening'][k],prior['totals']['managed'][k],prior['totals']['this_employer'][k]])
        tax_pin=calculated.get('basis',{}).get('tax_rule',{});tf=f if kind=='tax_rule' else tax_pin.get('approved',{}).get('fields',{})
        bands=[['顺序','本档上限','税率%']]+[[i+1,x['up_to'] if x['up_to'] is not None else '无上限',x['rate_percent']] for i,x in enumerate(tf.get('bands',[]))]
        tax_details=[['项目','核对值']]
        if tax_pin:
            tax_details.extend([['采用税规则ID',tax_pin['id']],['采用核准版本',tax_pin['approved']['version']],['规则依据',tf['legal_reference']],['适用情形',tf['applicability']],
                ['核对原件ID',calculated['basis']['certificate_original']['id']],['本次核对说明',calculated['basis']['inputs']['verification_reference']]])
            names={'prior_income':'前期累计收入','prior_exempt':'前期累计免税收入','basic_deduction_total':'累计减除费用','special_deduction_total':'累计专项扣除','additional_deduction_total':'累计专项附加扣除','other_deduction_total':'累计其他扣除','relief_total':'累计减免税额','prior_withheld':'前期已预扣预缴税额'}
            tax_details.extend([[names[k],v] for k,v in (calculated['basis']['inputs']['certificate'] or {}).items()])
            result_names={'cumulative_income':'累计收入','cumulative_exempt':'累计免税收入','taxable':'累计应税所得额','cumulative_tax':'累计税额','current_withholding':'本期预扣核对金额','negative_balance_carried':'负余额记录，未发起退税'}
            tax_details.extend([[result_names[k],v] for k,v in calculated['withholding'].items() if k in result_names])
        for x in calculated.get('lines',[]):lines.append([x['segment'],x['name'],{'earning':'收入','deduction':'员工扣款','employer':'单位承担'}[x['category']],x.get('unit_amount',''),x.get('quantity',''),x.get('multiplier',''),x['amount'],x.get('assignment_id',''),x.get('assignment_approved_version',''),x.get('starts_on',''),x.get('ends_on',''),x['basis']])
        totals=[['项目','金额']]+[[{'gross':'收入合计','deductions':'员工扣款合计','net':'应付净额','employer':'单位承担合计'}[k],v] for k,v in calculated.get('totals',{}).items()]
        sources=[['员工方案ID','核准版本','工资结构ID','绩效结果ID','采用等级','绩效核准版本','依据摘要']]
        for x in calculated.get('basis',{}).get('segments',[]):
            p=x['performance'] or {};sources.append([x['assignment_id'],x['approved_version'],x['structure_id'],p.get('performance_id',''),p.get('grade',''),p.get('approved_version',''),x['approved_sha256']])
        history=[['日期','办理','原版本','说明']]+[[x['at'],ACTION_LABELS.get(x['action'],'薪资办理'),x['previous_version'],x.get('reason','')] for x in d['history']]
        originals=[['原件ID','名称','内容摘要']]+[[x['id'],x.get('filename',x.get('error','原件待核对')),x.get('sha256','')] for x in view['originals']]
        return [('方案及计入依据',facts),('工资结构项目',items),('员工方案金额',values),('采用税率档',bands),('累计依据与税额核对',tax_details),('前期核准来源关联',prior_sources),('本单位前期累计',prior_totals),('本次工资测算',lines),('测算汇总',totals),('原单与绩效关联',sources),('修改和停用轨迹',history),('可见依据原件',originals)]
