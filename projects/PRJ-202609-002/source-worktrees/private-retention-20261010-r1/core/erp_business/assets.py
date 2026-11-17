"""Inventory capitalization, monthly depreciation and disposition accounting.

Local financial bridge to the existing asset business module. Straight-line
policy parameters require human confirmation; no tax filing or bank instruction.
"""
from calendar import monthrange
from copy import deepcopy
from datetime import date
from uuid import uuid4

from core.store import Conflict,Missing
from .repository import fields, text, day, unique_lines, PREFIX, identifier
from .upstream_rules import ZERO, UNIT, decimal, money, quantity
from .asset_bridge import AssetBridge


def month(value):
    if not isinstance(value,str) or len(value)!=7:
        raise Conflict('月份不正确，请重新选择。')
    day(value+'-01')
    return value


def month_add(value, count):
    year, number=map(int,month(value).split('-'))
    index=year*12+number-1+count
    if not 2000<=index//12<=2100:
        raise Conflict('折旧月份超出可办理范围，请重新核对使用年限。')
    return f'{index//12:04}-{index%12+1:02}'


def month_end(value):
    year,number=map(int,month(value).split('-'))
    return value+'-'+str(monthrange(year,number)[1]).zfill(2)


class FixedAssets(AssetBridge):
    def _require_asset_acquisition_journal_shape(self,row,data=None):
        """Require a posted capitalization voucher to match inventory transfer."""
        data=data or (row.get('data') if isinstance(row,dict) else None)
        if not isinstance(data,dict) or data.get('status')!='posted':return data
        try:
            journal=self.get(data.get('journal_id'),'journal');jd=journal.get('data') or {}
        except (Conflict,Missing,TypeError,KeyError,ValueError):
            raise Conflict('已记账资产资本化引用的总账凭证不存在或不可读，请保留原记录并核对。') from None
        if (jd.get('status')!='posted' or jd.get('source_id')!=row.get('id') or jd.get('source_kind')!=row.get('kind')
                or jd.get('source_code')!=data.get('code') or jd.get('posting_date')!=data.get('posting_date')):
            raise Conflict('已记账资产资本化的总账凭证来源或日期与原单不一致，请保留原记录并核对。')
        source_version=jd.get('source_version')
        if (type(source_version) is not int or source_version<1
                or type(row.get('version')) is int and source_version>row['version']):
            raise Conflict('已记账资产资本化的总账凭证来源版本无效，请保留原记录并核对。')
        entries=jd.get('entries')
        if not isinstance(entries,list):raise Conflict('已记账资产资本化的总账凭证明细不可读，请保留原记录并核对。')
        accounts={x['data'].get('code'):x['data'].get('purpose') for x in self.rows('account')}
        try:
            amount=decimal(data.get('cost','0'),positive=True)
            debit=sum((decimal(x.get('debit','0')) for x in entries),ZERO);credit=sum((decimal(x.get('credit','0')) for x in entries),ZERO)
        except (Conflict,TypeError,KeyError,ValueError):raise Conflict('已记账资产资本化的总账金额不可读，请保留原记录并核对。') from None
        if debit!=credit:raise Conflict('已记账资产资本化的总账凭证借贷不平，请保留原记录并核对。')
        expected={'fixed_asset':(amount,ZERO),'inventory':(ZERO,amount)}
        codes={purpose:self.settings()['data']['accounts'].get(purpose) for purpose in expected};actual={p:[ZERO,ZERO] for p in expected}
        try:
            for x in entries:
                dr=decimal(x.get('debit','0'));cr=decimal(x.get('credit','0'))
                if not dr and not cr:continue
                purpose=accounts.get(x.get('account'))
                if purpose not in expected or x.get('account')!=codes.get(purpose):raise Conflict('已记账资产资本化的总账科目结构与业务登记不一致，请保留原记录并核对。')
                actual[purpose][0]+=dr;actual[purpose][1]+=cr
        except (Conflict,TypeError,KeyError,ValueError) as exc:
            if isinstance(exc,Conflict):raise
            raise Conflict('已记账资产资本化的总账科目结构不可读，请保留原记录并核对。') from None
        if any(tuple(actual[p])!=v for p,v in expected.items()):raise Conflict('已记账资产资本化的固定资产或存货科目方向、金额与原单不一致，请保留原记录并核对。')
        return data

    def _require_asset_depreciation_journal_shape(self,row,data=None):
        """Require a posted depreciation voucher to match every depreciation line."""
        data=data or (row.get('data') if isinstance(row,dict) else None)
        if not isinstance(data,dict) or data.get('status')!='posted':return data
        try:journal=self.get(data.get('journal_id'),'journal');jd=journal.get('data') or {}
        except (Conflict,Missing,TypeError,KeyError,ValueError):raise Conflict('已记账资产折旧引用的总账凭证不存在或不可读，请保留原记录并核对。') from None
        if (jd.get('status')!='posted' or jd.get('source_id')!=row.get('id') or jd.get('source_kind')!=row.get('kind')
                or jd.get('source_code')!=data.get('code') or jd.get('posting_date')!=data.get('posting_date')):raise Conflict('已记账资产折旧的总账凭证来源或日期与原单不一致，请保留原记录并核对。')
        source_version=jd.get('source_version')
        if type(source_version) is not int or source_version<1 or type(row.get('version')) is int and source_version>row['version']:raise Conflict('已记账资产折旧的总账凭证来源版本无效，请保留原记录并核对。')
        entries=jd.get('entries')
        if not isinstance(entries,list):raise Conflict('已记账资产折旧的总账凭证明细不可读，请保留原记录并核对。')
        accounts={x['data'].get('code'):x['data'].get('purpose') for x in self.rows('account')}
        try:amount=sum((decimal(x.get('amount','0'),positive=True) for x in data.get('lines',[])),ZERO);debit=sum((decimal(x.get('debit','0')) for x in entries),ZERO);credit=sum((decimal(x.get('credit','0')) for x in entries),ZERO)
        except (Conflict,TypeError,KeyError,ValueError):raise Conflict('已记账资产折旧的总账金额不可读，请保留原记录并核对。') from None
        if debit!=credit:raise Conflict('已记账资产折旧的总账凭证借贷不平，请保留原记录并核对。')
        expected={'expense':(amount,ZERO),'depreciation':(ZERO,amount)};codes={p:self.settings()['data']['accounts'].get(p) for p in expected};actual={p:[ZERO,ZERO] for p in expected}
        try:
            for x in entries:
                dr=decimal(x.get('debit','0'));cr=decimal(x.get('credit','0'))
                if not dr and not cr:continue
                p=accounts.get(x.get('account'))
                if p not in expected or x.get('account')!=codes.get(p):raise Conflict('已记账资产折旧的总账科目结构与业务登记不一致，请保留原记录并核对。')
                actual[p][0]+=dr;actual[p][1]+=cr
        except (Conflict,TypeError,KeyError,ValueError) as exc:
            if isinstance(exc,Conflict):raise
            raise Conflict('已记账资产折旧的总账科目结构不可读，请保留原记录并核对。') from None
        if any(tuple(actual[p])!=v for p,v in expected.items()):raise Conflict('已记账资产折旧的费用或累计折旧科目方向、金额与原单不一致，请保留原记录并核对。')
        return data

    def _require_asset_disposal_journal_shape(self,row,data=None):
        """Require a posted disposal voucher to match carrying value and proceeds."""
        data=data or (row.get('data') if isinstance(row,dict) else None)
        if not isinstance(data,dict) or data.get('status')!='posted':return data
        try:journal=self.get(data.get('journal_id'),'journal');jd=journal.get('data') or {}
        except (Conflict,Missing,TypeError,KeyError,ValueError):raise Conflict('已记账资产处置引用的总账凭证不存在或不可读，请保留原记录并核对。') from None
        if (jd.get('status')!='posted' or jd.get('source_id')!=row.get('id') or jd.get('source_kind')!=row.get('kind')
                or jd.get('source_code')!=data.get('code') or jd.get('posting_date')!=data.get('posting_date')):raise Conflict('已记账资产处置的总账凭证来源或日期与原单不一致，请保留原记录并核对。')
        source_version=jd.get('source_version')
        if type(source_version) is not int or source_version<1 or type(row.get('version')) is int and source_version>row['version']:raise Conflict('已记账资产处置的总账凭证来源版本无效，请保留原记录并核对。')
        entries=jd.get('entries')
        if not isinstance(entries,list):raise Conflict('已记账资产处置的总账凭证明细不可读，请保留原记录并核对。')
        accounts={x['data'].get('code'):x['data'].get('purpose') for x in self.rows('account')}
        try:
            cost=decimal(data.get('cost','0'),positive=True);depreciation=decimal(data.get('depreciation','0'),positive=False);proceeds=decimal(data.get('proceeds','0'),positive=False);carrying=decimal(data.get('carrying_value','0'),positive=False)
            debit=sum((decimal(x.get('debit','0')) for x in entries),ZERO);credit=sum((decimal(x.get('credit','0')) for x in entries),ZERO)
        except (Conflict,TypeError,KeyError,ValueError):raise Conflict('已记账资产处置的总账金额不可读，请保留原记录并核对。') from None
        if (debit!=credit or depreciation<ZERO or proceeds<ZERO or carrying<ZERO
                or depreciation>cost or carrying!=cost-depreciation):
            raise Conflict('已记账资产处置的总账金额或借贷平衡不可确认，请保留原记录并核对。')
        loss=carrying-proceeds;expected={'depreciation':(depreciation,ZERO),'fixed_asset':(ZERO,cost),'asset_disposal':(abs(loss),ZERO) if loss>=ZERO else (ZERO,abs(loss))}
        if proceeds:expected['bank']=(proceeds,ZERO)
        codes={p:self.settings()['data']['accounts'].get(p) for p in expected if p!='bank'};bank=data.get('bank_account');
        if proceeds and accounts.get(bank)!='bank':raise Conflict('已记账资产处置指定的银行科目用途不一致，请保留原记录并核对。')
        actual={p:[ZERO,ZERO] for p in expected};bank_accounts=set()
        try:
            for x in entries:
                dr=decimal(x.get('debit','0'));cr=decimal(x.get('credit','0'))
                if not dr and not cr:continue
                p=accounts.get(x.get('account'))
                if p not in expected or p!='bank' and x.get('account')!=codes.get(p):raise Conflict('已记账资产处置的总账科目结构与业务登记不一致，请保留原记录并核对。')
                actual[p][0]+=dr;actual[p][1]+=cr
                if p=='bank':bank_accounts.add(x.get('account'))
        except (Conflict,TypeError,KeyError,ValueError) as exc:
            if isinstance(exc,Conflict):raise
            raise Conflict('已记账资产处置的总账科目结构不可读，请保留原记录并核对。') from None
        if proceeds and bank_accounts!={bank}:raise Conflict('已记账资产处置的实际银行科目与原单指定科目不一致，请保留原记录并核对。')
        if not proceeds and bank_accounts:raise Conflict('无处置收入的资产处置凭证不应包含银行科目，请保留原记录并核对。')
        if any(tuple(actual[p])!=v for p,v in expected.items()):raise Conflict('已记账资产处置的累计折旧、固定资产、银行或处置损益方向金额与原单不一致，请保留原记录并核对。')
        return data

    def _require_asset_source_shape(self,row,kind=None):
        data=row.get('data') if isinstance(row,dict) else None
        actual=kind or (row.get('kind','').removeprefix(PREFIX) if isinstance(row,dict) else '')
        common=('tenant_id','status','code','created_by')
        specific={
            'asset_acquisition':('posting_date','asset_code','item_id','warehouse_id','lot_id','cost','life_months','depreciation_start','references'),
            'asset_depreciation':('month','posting_date','lines'),
            'asset_operation':('asset_id','native_version','native_fields'),
            'asset_disposal':('asset_id','asset_version','native_version','posting_date','cost','depreciation','carrying_value','proceeds','references'),
            'fixed_asset':('asset_code','title','acquisition_id','cost','residual_value','life_months','depreciation_start','references'),
        }
        required=common+specific.get(actual,())
        if not isinstance(data,dict) or any(key not in data or data.get(key) is None for key in required):
            raise Conflict('历史资产来源缺少状态、原单、金额、版本或归属快照，请保留原记录并核对。')
        if actual in {'asset_acquisition','asset_depreciation','asset_operation','asset_disposal'} and data.get('status') not in {'draft','pending','posted','cancelled'}:
            raise Conflict('历史资产办理状态无法确认，请保留原记录并核对。')
        if actual in {'asset_acquisition','asset_depreciation','asset_operation','asset_disposal'} and not isinstance(data.get('references'),dict) and actual!='asset_depreciation':
            raise Conflict('历史资产办理归属快照无法确认，请保留原记录并核对。')
        return data

    def acquisition_values(self,body,*,exclude=None):
        v=fields(body,('posting_date','asset_code','title','location','serial','item_id','warehouse_id',
            'lot_id','life_months','residual_value','depreciation_start','references'),
            ('posting_date','asset_code','title','location','item_id','warehouse_id','lot_id',
             'life_months','residual_value','depreciation_start'))
        when=day(v['posting_date']);self.period(when)
        if when>self.asset_service.today().isoformat():
            raise Conflict('资产入账日期不能晚于今天，请核对实际验收日期。')
        item=self.active_catalog(v['item_id'],'item');warehouse=self.active_catalog(v['warehouse_id'],'warehouse')
        lot=text(v['lot_id'],'库存批次',maximum=160)
        cost=self.allocate_stock_value(item['id'],warehouse['id'],lot,'1',when,{},exclude=exclude)
        life=v['life_months']
        if type(life) is not int or not 1<=life<=600:
            raise Conflict('预计使用月数须为 1 至 600 的整数。')
        start=month(v['depreciation_start'])
        if start<=when[:7]:
            raise Conflict('请从资产入账后的月份开始计提折旧。')
        month_add(start,life-1)
        residual=decimal(v['residual_value'])
        if residual>cost:
            raise Conflict('预计残值不能超过资产成本，请重新核对。')
        refs=self.references(v.get('references',{}))
        code=text(v['asset_code'],'资产编号',maximum=40)
        if any(r['id']!=exclude and r['data']['asset_code']==code and r['data']['status'] in {'pending','posted'} for r in self.rows('asset_acquisition')):
            raise Conflict('该资产编号已有入账申请，请核对原记录或改用其他编号。')
        return {'posting_date':when,'asset_code':code,
            'title':text(v['title'],'资产名称',maximum=120),'location':text(v['location'],'保管位置',maximum=160),
            'serial':text(v.get('serial',''),'序列号',maximum=160,required=False),
            'item_id':item['id'],'item_name':item['data']['name'],'warehouse_id':warehouse['id'],
            'warehouse_name':warehouse['data']['name'],'lot_id':lot,'quantity':'1.000000',
            'inventory_net':money(cost),'cost':money(cost),'life_months':life,'residual_value':money(residual),
            'depreciation_start':start,'references':refs}

    def create_acquisition(self,body,reason):
        self.require('ADMIN','OPERATOR')
        return self.new('asset_acquisition',{**self.acquisition_values(body),'status':'draft','reason':reason})

    def validate_acquisition(self,row):
        d=self._require_asset_source_shape(row,'asset_acquisition');keys=('posting_date','asset_code','title','location','serial','item_id','warehouse_id',
            'lot_id','life_months','residual_value','depreciation_start')
        self._require_asset_acquisition_journal_shape(row)
        raw={k:d[k] for k in keys};raw['references']={k:v['id'] if v else None for k,v in d['references'].items()}
        actual=self.acquisition_values(raw,exclude=row['id'])
        if any(actual[k]!=d[k] for k in actual):
            raise Conflict('资产来源或成本已改变，请重新保存草稿后提交审批。')
        return actual

    def approve_acquisition(self,row,reason):
        self._require_asset_source_shape(row,'asset_acquisition')
        self.approve_actor(row)
        if row['data']['status']!='pending':
            raise Conflict('请先提交资产入账审批。')
        self.validate_acquisition(row);d=row['data']
        card=self.new('fixed_asset',{'status':'active','title':d['title'],'asset_code':d['asset_code'],
            'acquisition_id':row['id'],'acquisition_code':d['code'],'posting_date':d['posting_date'],
            'cost':d['cost'],'residual_value':d['residual_value'],'life_months':d['life_months'],
            'depreciation_start':d['depreciation_start'],'references':deepcopy(d['references']),
            'business_owner':d['business_owner']},code=d['asset_code'])
        native=self.create_native_asset(card,row,reason)
        card=self.save(card,{**card['data'],'native_asset_id':native['id'],'native_asset_code':native['data']['code']},'capitalize',reason)
        source={**row,'data':{**d,'approval':self.identity(),'approval_reason':reason}}
        self.stock_move(source,d['item_id'],d['warehouse_id'],d['lot_id'],'-1',money(-decimal(d['cost'])),
            d['posting_date'],'asset_capitalization',reason)
        journal=self.post_business_journal(source,d['posting_date'],[
            self.entry('fixed_asset',d['cost'],summary='验收资产转入固定资产',dimensions=d['references']),
            self.entry('inventory',d['cost'],debit=False,summary='资产资本化转出库存',dimensions=d['references'])],reason)
        return self.save(row,{**source['data'],'status':'posted','asset_id':card['id'],
            'native_asset_id':native['id'],**self.journal_fields(journal)},'post',reason)

    def depreciation_history(self,asset_id,*,as_of=None,exclude=None):
        result=[]
        for row in self.rows('asset_depreciation'):
            if row['id']==exclude or not self.active_at(row,as_of or '2100-12-31'):
                continue
            for line in row['data']['lines']:
                if line['asset_id']==asset_id:
                    result.append((row,line))
        return sorted(result,key=lambda x:(x[0]['data']['month'],x[0]['id']))

    def depreciation_line(self,card,period,*,exclude=None):
        d=card['data'];start=d['depreciation_start'];end=month_add(start,d['life_months']-1)
        if decimal(d['cost'])==decimal(d['residual_value']):
            raise Conflict('该资产没有可折旧金额，无需计提；保管和处置仍可在原卡片办理。')
        history=self.depreciation_history(card['id'],exclude=exclude)
        expected=month_add(start,len(history))
        if card['data']['status']!='active' or period!=expected or period>end:
            raise Conflict('请按资产折旧开始月份依次计提，已计提或已处置的资产不能重复办理。')
        for r in self.rows('asset_depreciation',status='pending'):
            if r['id']!=exclude and any(x['asset_id']==card['id'] for x in r['data']['lines']):
                raise Conflict('该资产已有待审批折旧，请先处理原申请。')
        for r in self.rows('asset_disposal',status='pending'):
            if r['id']!=exclude and r['data']['asset_id']==card['id']:
                raise Conflict('该资产有待审批处置，请先处理原申请。')
        depreciable=decimal(d['cost'])-decimal(d['residual_value'])
        previous=sum((decimal(x['amount']) for _,x in history),ZERO)
        cumulative=depreciable if period==end else decimal(money(depreciable*(len(history)+1)/d['life_months']))
        amount=cumulative-previous
        return {'id':card['id'],'asset_id':card['id'],'asset_version':card['version'],
            'asset_code':d['code'],'title':d['title'],'cost':d['cost'],'prior_depreciation':money(previous),
            'amount':money(amount),'references':deepcopy(d['references'])}

    def depreciation_values(self,body,*,exclude=None):
        v=fields(body,('month','posting_date','asset_ids'),('month','asset_ids'));period=month(v['month'])
        when=day(v.get('posting_date',month_end(period)));self.period(when)
        self.chronology(when,month_end(period))
        if when>self.asset_service.today().isoformat():
            raise Conflict('请在该月结束后登记折旧。')
        refs=v['asset_ids']
        if not isinstance(refs,list) or not 1<=len(refs)<=200 or len(set(map(str,refs)))!=len(refs):
            raise Conflict('请选择 1 至 200 件资产，同一资产无需重复选择。')
        lines=[self.depreciation_line(self.get(ref,'fixed_asset'),period,exclude=exclude) for ref in refs]
        for line in lines:
            for prior in self.rows('asset_depreciation'):
                if prior['id']==exclude or not any(x['asset_id']==line['asset_id'] for x in prior['data']['lines']):continue
                if prior['data']['status']=='posted':
                    self.chronology(when,prior['data']['posting_date'])
                elif prior['data']['status']=='cancelled' and prior['data'].get('void_request_id'):
                    request=self.get(prior['data']['void_request_id'],'void_request')
                    self.chronology(when,request['data']['posting_date'])
        return {'month':period,'posting_date':when,'lines':lines,'total':money(sum((decimal(x['amount']) for x in lines),ZERO))}

    def create_depreciation(self,body,reason):
        self.require('ADMIN','OPERATOR')
        return self.new('asset_depreciation',{**self.depreciation_values(body),'status':'draft','reason':reason})

    def validate_depreciation(self,row):
        d=self._require_asset_source_shape(row,'asset_depreciation');self._require_asset_depreciation_journal_shape(row);actual=self.depreciation_values({'month':d['month'],'posting_date':d['posting_date'],'asset_ids':[x['asset_id'] for x in d['lines']]},exclude=row['id'])
        if any(actual[k]!=d[k] for k in actual):
            raise Conflict('资产账面金额已改变，请重新保存折旧草稿后审批。')

    def approve_depreciation(self,row,reason):
        self._require_asset_source_shape(row,'asset_depreciation')
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交折旧审批。')
        self.validate_depreciation(row);d=row['data'];source={**row,'data':{**d,'approval':self.identity(),'approval_reason':reason}}
        entries=[]
        for line in d['lines']:
            entries.extend([self.entry('expense',line['amount'],summary='资产月度折旧：'+line['asset_code'],dimensions=line['references']),
                self.entry('depreciation',line['amount'],debit=False,summary='计提累计折旧',dimensions=line['references'])])
            card=self.get(line['asset_id'],'fixed_asset')
            self.save(card,{**card['data'],'last_depreciation_month':d['month']},'depreciation',reason)
        journal=self.post_business_journal(source,d['posting_date'],entries,reason)
        return self.save(row,{**source['data'],'status':'posted',**self.journal_fields(journal)},'post',reason)

    def asset_operation_values(self,body):
        from people_domain.assets import AssetAction
        v=fields(body,('asset_id','native_version','native_fields'),('asset_id','native_version','native_fields'))
        card=self.get(v['asset_id'],'fixed_asset')
        if card['data']['status']!='active':raise Conflict('此资产已停止使用，不能登记新的保管事项。')
        _,_,native=self.native_asset(card,version=v['native_version'])
        values=fields(v['native_fields'],('action','occurred_on','location','employee_id','employee_version','approval_reference','due','vendor','amount','outcome'),('action','occurred_on'))
        employee_version=values.pop('employee_version',None)
        if values.get('employee_id'):
            if type(employee_version) is not int or employee_version<1:raise Conflict('请重新选择当前在职人员。')
            worker=self.asset_employee(identifier(values['employee_id']),version=employee_version)
            values['employee_id']=worker['id']
        if values['action'] in {'loan','return'}:
            from people_domain.transitions import admin
            allowed={'action','occurred_on','location'}|({'employee_id'} if values['action']=='loan' else set())
            fields(values,allowed,allowed)
            when=day(values['occurred_on']);self.asset_service.date_check(native['data'],date.fromisoformat(when))
            values['location']=text(values['location'],'实际保管位置',maximum=160)
            admin(native,values['action'],employee_id=values.get('employee_id'),eligible=bool(values.get('employee_id')))
            if employee_version is not None:values['employee_version']=employee_version
            return {'asset_id':card['id'],'asset_code':card['data']['code'],'title':card['data']['title'],
                'native_version':native['version'],'native_fields':values,'posting_date':when,'references':deepcopy(card['data']['references'])}
        # Full native type/field validation is reused; evidence is added after upload.
        checked=AssetAction.model_validate({**values,'key':'asset-operation-preview','version':native['version'],
            'note':'核对资产办理内容','confirmed':True,'evidence_ids':[str(uuid4())]})
        self.asset_service.date_check(native['data'],checked.occurred_on)
        native_fields=checked.model_dump(mode='json',exclude={'key','version','note','confirmed','evidence_ids'},exclude_none=True)
        if employee_version is not None:native_fields['employee_version']=employee_version
        return {'asset_id':card['id'],'asset_code':card['data']['code'],'title':card['data']['title'],
            'native_version':native['version'],'native_fields':native_fields,
            'posting_date':checked.occurred_on.isoformat(),'references':deepcopy(card['data']['references'])}

    def create_asset_operation(self,body,reason):
        self.require('ADMIN','OPERATOR')
        return self.new('asset_operation',{**self.asset_operation_values(body),'status':'draft','reason':reason})

    def validate_asset_operation(self,row):
        d=self._require_asset_source_shape(row,'asset_operation');self.asset_operation_values({k:d[k] for k in ('asset_id','native_version','native_fields')})
        from core.record_evidence import RecordEvidence
        RecordEvidence(self.store,PREFIX+'asset_operation',None).check(row['id'],d.get('originals',[]),self.db)

    def approve_asset_operation(self,row,reason):
        self._require_asset_source_shape(row,'asset_operation')
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交资产办理审批。')
        self.validate_asset_operation(row);d=row['data'];card=self.get(d['asset_id'],'fixed_asset')
        native=self.apply_native_asset_operation(card,row,reason)
        return self.save(row,{**d,'status':'posted','approval':self.identity(),'approval_reason':reason,
            'native_result_version':native['version'],'native_result':deepcopy(native['data'])},'asset_operation',reason)

    def disposal_values(self,body,*,exclude=None):
        v=fields(body,('asset_id','native_version','posting_date','bank_account','bank_reference'),('asset_id','native_version','posting_date'))
        card=self.get(v['asset_id'],'fixed_asset');d=card['data'];_,_,native=self.native_asset(card,version=v['native_version'])
        disposal=native['data'].get('disposal') or {}
        if d['status']!='active' or native['data']['status']!='disposed' or disposal.get('status')!='completed':
            raise Conflict('请先在资产台账完成处置并登记结果，再办理财务核销。')
        when=day(v['posting_date']);self.period(when)
        completed=[h['occurred_on'] for h in native['data'].get('asset_history',[]) if h['action']=='dispose_complete']
        self.chronology(when,max(completed,default=d['posting_date']))
        if when>self.asset_service.today().isoformat():
            raise Conflict('请核对实际处置结果，记账日期不能晚于今天。')
        for prior in self.rows('asset_disposal',status='cancelled'):
            if prior['data']['asset_id']==card['id'] and prior['data'].get('void_request_id'):
                request=self.get(prior['data']['void_request_id'],'void_request')
                self.chronology(when,request['data']['posting_date'])
        for kind in ('asset_depreciation','asset_disposal'):
            for pending in self.rows(kind,status='pending'):
                if pending['id']!=exclude and (pending['data'].get('asset_id')==card['id'] or
                    any(x.get('asset_id')==card['id'] for x in pending['data'].get('lines',[]))):
                    raise Conflict('该资产还有待审批折旧或处置，请先处理原申请。')
        history=self.depreciation_history(card['id'])
        through=min(when[:7],month_add(d['depreciation_start'],d['life_months']-1))
        if decimal(d['cost'])>decimal(d['residual_value']) and through>=d['depreciation_start'] and (not history or history[-1][0]['data']['month']!=through):
            raise Conflict('请先计提至处置月份的折旧，再登记资产核销。')
        if history and history[-1][0]['data']['posting_date']>when:
            raise Conflict('处置日期早于已计提折旧，请先更正后续折旧。')
        accumulated=sum((decimal(x['amount']) for _,x in history),ZERO)
        proceeds=decimal(disposal['recovery_amount']);bank=v.get('bank_account');reference=v.get('bank_reference','')
        if proceeds:
            self.account(bank,purpose='bank');reference=text(reference,'处置收款凭据编号',maximum=120)
            self.check_cash_reference(reference,bank,when,'asset_disposal',exclude=exclude)
            if any(x['id']!=exclude and x['data'].get('bank_reference')==reference and x['data']['status'] in {'pending','posted'} for x in self.rows('asset_disposal')):
                raise Conflict('该处置收款凭据已登记，请核对原记录。')
        else:bank=None;reference=''
        return {'asset_id':card['id'],'asset_version':card['version'],'asset_code':d['code'],'title':d['title'],
            'native_version':native['version'],'posting_date':when,'cost':d['cost'],'depreciation':money(accumulated),
            'carrying_value':money(decimal(d['cost'])-accumulated),'proceeds':money(proceeds),
            'bank_account':bank,'bank_reference':reference,'references':deepcopy(d['references'])}

    def create_asset_disposal(self,body,reason):
        self.require('ADMIN','OPERATOR')
        return self.new('asset_disposal',{**self.disposal_values(body),'status':'draft','reason':reason})

    def validate_asset_disposal(self,row):
        d=self._require_asset_source_shape(row,'asset_disposal');self._require_asset_disposal_journal_shape(row);actual=self.disposal_values({k:d[k] for k in ('asset_id','native_version','posting_date','bank_account','bank_reference')},exclude=row['id'])
        if any(actual[k]!=d[k] for k in actual):raise Conflict('处置来源或账面金额已改变，请重新保存草稿。')

    def approve_asset_disposal(self,row,reason):
        self._require_asset_source_shape(row,'asset_disposal')
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交处置核销审批。')
        self.validate_asset_disposal(row);d=row['data'];source={**row,'data':{**d,'approval':self.identity(),'approval_reason':reason}}
        entries=[self.entry('depreciation',d['depreciation'],summary='处置转出累计折旧',dimensions=d['references']),
            self.entry('fixed_asset',d['cost'],debit=False,summary='处置转出资产原值',dimensions=d['references'])]
        if decimal(d['proceeds']):
            entries.append({'id':str(uuid4()),'account':d['bank_account'],'summary':'资产处置收款登记',
                'debit':d['proceeds'],'credit':'0.00','dimensions':deepcopy(d['references'])})
        loss=decimal(d['carrying_value'])-decimal(d['proceeds'])
        entries.append(self.entry('asset_disposal',money(abs(loss)),debit=loss>=0,summary='资产处置损益',dimensions=d['references']))
        journal=self.post_business_journal(source,d['posting_date'],entries,reason)
        card=self.get(d['asset_id'],'fixed_asset')
        self.save(card,{**card['data'],'status':'disposed','disposal_id':row['id']},'dispose',reason)
        return self.save(row,{**source['data'],'status':'posted',**self.journal_fields(journal)},'post',reason)

    def reverse_asset_posting(self,target,source,when,reason):
        kind=target['kind'].removeprefix(PREFIX);self._require_asset_source_shape(target,kind)
        if kind=='asset_acquisition':self._require_asset_acquisition_journal_shape(target)
        elif kind=='asset_depreciation':self._require_asset_depreciation_journal_shape(target)
        elif kind=='asset_disposal':self._require_asset_disposal_journal_shape(target)
        d=target['data']
        if kind=='asset_acquisition':
            card=self.get(d['asset_id'],'fixed_asset');_,participant,native=self.native_asset(card)
            if native['version']!=1 or native['data']['status']!='available' or card['data']['status']!='active':
                raise Conflict('资产已有保管或处置办理，请先核对后续记录，不能直接冲销购入。')
            if any(x['data']['status'] in {'pending','posted'} and any(l['asset_id']==card['id'] for l in x['data']['lines']) for x in self.rows('asset_depreciation')):
                raise Conflict('资产已有折旧申请或分录，请先冲销对应折旧。')
            if any(x['data']['status']=='pending' and x['data']['asset_id']==card['id'] for x in self.rows('asset_operation')):
                raise Conflict('资产尚有待审批办理，请先撤回或处理原申请。')
            participant.change(native,{**native['data'],'status':'capitalization_reversed',
                'financial_reversal':{'source_id':source['id'],'posting_date':when,'reason':reason}},'erp.asset.reverse_acquisition')
            self.save(card,{**card['data'],'status':'cancelled'},'reverse_acquisition',reason)
            self.reverse_stock(target,source,when,reason)
        elif kind=='asset_depreciation':
            for line in d['lines']:
                card=self.get(line['asset_id'],'fixed_asset')
                if card['data']['status']!='active':raise Conflict('请先冲销资产处置核销，再更正折旧。')
                history=self.depreciation_history(card['id'])
                if not history or history[-1][0]['id']!=target['id']:
                    raise Conflict('请从最近的折旧月份依次冲销。')
                if any(r['id']!=target['id'] and r['data']['status']=='pending' and any(l['asset_id']==card['id'] for l in r['data']['lines']) for r in self.rows('asset_depreciation')):
                    raise Conflict('资产还有待审批折旧，请先撤回原申请。')
                self.save(card,{**card['data'],'last_depreciation_month':history[-2][0]['data']['month'] if len(history)>1 else None},'reverse_depreciation',reason)
        elif kind=='asset_disposal':
            card=self.get(d['asset_id'],'fixed_asset')
            if card['data'].get('disposal_id')!=target['id'] or card['data']['status']!='disposed':
                raise Conflict('资产后续核销已改变，请核对原记录。')
            self.save(card,{**card['data'],'status':'active','disposal_id':None},'reverse_disposal',reason)

    def assets_at(self,as_of,filters=None):
        result=[]
        for card in self.rows('fixed_asset'):
            d=card['data']
            try:
                source=self.get(d.get('acquisition_id'),'asset_acquisition')
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                if d.get('posting_date','')>as_of or filters and any((d.get('references',{}).get(k) or {}).get('id')!=v for k,v in filters.items() if v):continue
                result.append({'id':card['id'],'code':d.get('code',d.get('asset_code','')),'title':d.get('title','历史资产'),'acquisition_id':d.get('acquisition_id'),
                    'cost':d.get('cost','0.00'),'depreciation':'0.00','carrying_value':d.get('cost','0.00'),'in_service_cost':d.get('cost','0.00'),
                    'in_service_depreciation':'0.00','status':'needs_review','references':deepcopy(d.get('references',{})),'problems':['资产资本化来源不存在或不可读']})
                continue
            references=d.get('references') or {}
            if not self.active_at(source,as_of) or filters and any((references.get(k) or {}).get('id')!=v for k,v in filters.items() if v):continue
            history=self.depreciation_history(card['id'],as_of=as_of)
            disposed=any(r['data']['asset_id']==card['id'] and self.active_at(r,as_of) for r in self.rows('asset_disposal'))
            accumulated=sum((decimal(line['amount']) for _,line in history),ZERO)
            result.append({'id':card['id'],'code':d['code'],'title':d['title'],'acquisition_id':source['id'],
                'cost':d['cost'],'depreciation':money(accumulated),'carrying_value':money(ZERO if disposed else decimal(d['cost'])-accumulated),
                'in_service_cost':'0.00' if disposed else d['cost'],'in_service_depreciation':'0.00' if disposed else money(accumulated),
                'status':'disposed' if disposed else 'active','references':deepcopy(references)})
        return result

    def asset_repair_costs_at(self,as_of,filters=None):
        """Project closed native repairs together with existing ERP cost linkage.

        The native asset store remains the source of truth for the repair event.
        This read-only bridge never creates or rewrites a financial document; it
        only joins the repair to retained ERP accrual/payment rows so the
        workbench and reports can distinguish an unlinked repair from one that
        has already been posted or settled.
        """
        as_of=day(as_of)
        _,participant=self.native_assets()
        cards={card['data'].get('native_asset_id'):card for card in self.rows('fixed_asset')
               if card['data'].get('native_asset_id')}
        result=[]
        for raw in self.db.execute(f"SELECT * FROM {participant.alias}.records WHERE kind='asset'"):
            native=participant.store.row(raw);data=native['data'];repair=data.get('repair') or {}
            card=cards.get(native['id'])
            if (card is None or data.get('office_tenant_id')!=self.tenant or repair.get('status')!='closed'
                    or not repair.get('closed_on') or repair['closed_on']>as_of):
                continue
            refs=card['data'].get('references',{})
            if filters and any((refs.get(key) or {}).get('id')!=value for key,value in filters.items() if value):
                continue
            cost=decimal(repair.get('cost','0'))
            repair_id=repair.get('id')

            # Include pending/approved rows as visible work-in-progress, and
            # posted/cancelled rows only when they are effective at this
            # as-of date. This read is deliberately side-effect free.
            accrual_rows=[]
            for accrual in self.rows('asset_repair_accrual'):
                ad=accrual['data']
                if ad.get('repair_id')!=repair_id:
                    continue
                if ad.get('posting_date','9999-12-31')>as_of:
                    continue
                status=ad.get('status')
                if status in {'pending','approved'}:
                    accrual_rows.append((accrual,False,True))
                elif status in {'posted','cancelled'} and self.active_at(accrual,as_of):
                    accrual_rows.append((accrual,True,False))

            erp_accruals=[];erp_accrual_ids=[];erp_accrual_codes=[]
            erp_posted_amount=ZERO;erp_pending_amount=ZERO
            erp_paid=ZERO;erp_pending_payment_amount=ZERO
            erp_payment_ids=[];erp_payment_codes=[];erp_payment_rows=[]
            for accrual,posted,pending in accrual_rows:
                ad=accrual['data'];amount=decimal(ad.get('total','0'))
                erp_accrual_ids.append(accrual['id']);erp_accrual_codes.append(ad.get('code',''))
                if posted:erp_posted_amount+=amount
                if pending:erp_pending_amount+=amount
                erp_accruals.append({'id':accrual['id'],'version':accrual['version'],'code':ad.get('code',''),
                    'status':ad.get('status'),'amount':money(amount),'posting_date':ad.get('posting_date'),
                    'journal_id':ad.get('journal_id'),'repair_id':ad.get('repair_id')})
                for payment in self.rows('asset_repair_payment'):
                    pd=payment['data']
                    if pd.get('asset_repair_accrual_id')!=accrual['id']:
                        continue
                    if pd.get('posting_date','9999-12-31')>as_of:
                        continue
                    pstatus=pd.get('status');p_posted=False;p_pending=False
                    if pstatus in {'pending','approved'}:p_pending=True
                    elif pstatus in {'posted','cancelled'} and self.active_at(payment,as_of):p_posted=True
                    else:continue
                    pamount=decimal(pd.get('amount','0'));direction=pd.get('direction')
                    signed=pamount if direction=='payment' else -pamount
                    if p_posted:erp_paid+=signed
                    if p_pending:erp_pending_payment_amount+=signed
                    erp_payment_ids.append(payment['id']);erp_payment_codes.append(pd.get('code',''))
                    erp_payment_rows.append({'id':payment['id'],'version':payment['version'],'code':pd.get('code',''),
                        'status':pstatus,'direction':direction,'amount':money(pamount),'posting_date':pd.get('posting_date'),
                        'journal_id':pd.get('journal_id'),'bank_reference':pd.get('bank_reference',''),
                        'accrual_id':accrual['id']})
            erp_outstanding=max(erp_posted_amount-erp_paid,ZERO)
            unlinked_cost=max(cost-erp_posted_amount,ZERO)
            problems=[]
            if cost>ZERO and not repair_id:
                problems.append('原生维修缺少维修记录标识，无法建立 ERP 费用关联')
            if erp_posted_amount>cost:
                problems.append('ERP维修应付金额超过原生维修费用，请核对金额')
            if erp_paid>erp_posted_amount:
                problems.append('ERP维修付款净额超过维修应付，请核对付款或退款')
            if not cost:
                status='已登记维修结果，无维修费用';link_status='no_cost'
            elif not erp_accruals:
                status='已登记维修费用，待形成 ERP 费用凭证';link_status='unlinked'
            elif erp_pending_amount and not erp_posted_amount:
                status='已有待审批 ERP 维修费用凭证';link_status='pending'
            elif unlinked_cost>ZERO:
                status='已形成部分 ERP 维修费用凭证，尚有未关联费用';link_status='partial'
            elif erp_outstanding>ZERO:
                status='ERP 维修费用已入账，待付款';link_status='posted'
            elif erp_pending_payment_amount!=ZERO:
                status='ERP 维修费用已入账，存在待审批付款/退款';link_status='pending_payment'
            else:
                status='ERP 维修费用已结清';link_status='settled'
            basis=('原生资产维修结果、维修服务方、完成日期和费用为来源；只读关联现有 ERP 应付、付款/退款及其来源版本，'
                   '不会自动创建或改写财务凭证。')
            result.append({'id':repair_id,'asset_id':card['id'],'asset_code':data.get('code',card['data'].get('code','')),
                'title':data.get('title',card['data'].get('title','')),'vendor':repair.get('vendor',''),
                'repair_started':repair.get('opened_on'),'repair_closed':repair.get('closed_on'),
                'cost':money(cost),'outcome':repair.get('outcome',''),'evidence_ids':deepcopy(repair.get('evidence_ids',[])),
                'native_asset_version':native['version'],'references':deepcopy(refs),
                'status':status,'link_status':link_status,'basis':basis,'erp_basis':basis,'problems':problems,
                'erp_accruals':erp_accruals,'erp_accrual_ids':erp_accrual_ids,'erp_accrual_codes':erp_accrual_codes,
                'erp_payment_rows':erp_payment_rows,'erp_payment_ids':erp_payment_ids,'erp_payment_codes':erp_payment_codes,
                'erp_posted_accrual_amount':money(erp_posted_amount),'erp_pending_accrual_amount':money(erp_pending_amount),
                'erp_paid':money(erp_paid),'erp_pending_payment_amount':money(erp_pending_payment_amount),
                'erp_outstanding':money(erp_outstanding),'unlinked_cost':money(unlinked_cost)})
        return sorted(result,key=lambda item:(item.get('repair_closed') or '',item['asset_code'],item['id'] or ''))

    def asset_inventories_at(self,as_of,filters=None):
        """Read native physical-count batches for the current company.

        The native admin asset store remains the source of truth.  This bridge
        only projects the batch, count and discrepancy state into the ERP
        reporting snapshot so an open or unresolved count cannot be mistaken
        for a clean fixed-asset ledger.
        """
        as_of=day(as_of)
        native,participant=self.native_assets()
        cards={card['data'].get('native_asset_id'):card for card in self.rows('fixed_asset')
               if card['data'].get('native_asset_id')}
        result=[]
        raw_rows=self.db.execute(
            f"SELECT * FROM {participant.alias}.records WHERE kind='asset_inventory' ORDER BY rowid DESC"
        )
        for raw in raw_rows:
            row=participant.store.row(raw);data=row['data']
            started=str(data.get('at',''))[:10];due=data.get('due') or started
            if not started or started>as_of:
                continue
            items=[];mismatch_count=0;unresolved_count=0;counted=0
            for native_id,item in (data.get('items') or {}).items():
                card=cards.get(native_id)
                if card is None or card['data'].get('office_tenant_id')!=self.tenant:
                    continue
                refs=card['data'].get('references',{})
                if filters and any((refs.get(key) or {}).get('id')!=value for key,value in filters.items() if value):
                    continue
                counts=item.get('counts') or []
                last=counts[-1] if counts else None
                if last:
                    counted+=1
                    if last.get('mismatch'):
                        mismatch_count+=1
                        issue=(item.get('resolution') or {}) if data.get('status')=='closed' else card['data'].get('inventory_issue') or {}
                        if issue.get('status')!='resolved':
                            unresolved_count+=1
                items.append({'asset_id':card['id'],'native_asset_id':native_id,'asset_code':card['data'].get('asset_code',card['data'].get('code','')),
                    'title':card['data'].get('title',''),'count_status':'已盘点' if last else '待盘点',
                    'mismatch':bool(last and last.get('mismatch')),
                    'resolved':bool(last and last.get('mismatch') and ((item.get('resolution') or {}).get('status')=='resolved')),
                    'references':deepcopy(refs)})
            if not items:
                continue
            finished=str(data.get('finished_at',''))[:10] or None
            result.append({'id':row['id'],'version':row['version'],'title':data.get('title',''),'status':data.get('status'),
                'started_on':started,'due':due,'finished_on':finished,'asset_count':len(items),'counted_count':counted,
                'mismatch_count':mismatch_count,'unresolved_count':unresolved_count,'items':items,
                'basis':'只读原生资产盘点批次、逐件实物记录和差异处理结果；不改写原资产、财务卡片或历史报告。'})
        return result
