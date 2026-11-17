"""Observe native procurement, intake and finance; never repeat a business write."""
from copy import deepcopy
from datetime import date
from decimal import Decimal
from hashlib import sha256

from core.archive_bundle import without_bytes
from core.store import Conflict, Missing, encoded
from core.purchase_order_terms import applied_changes, recorded_change_context, OrderTermsError
from core.workflow_models import Definition
from core.workflows import timestamp
from people_domain.purchases import money

CODE = 'B-10-LINKED'
ACTIONS = {key: 'admin.purchase_' + key for key in
           ('record', 'selection', 'approval', 'order', 'delivery', 'posting', 'financial', 'archive')}


def digest(value):
    return sha256(encoded(value).encode('utf-8')).hexdigest()


def linked_definition():
    titles = ['核对采购需求与预算依据', '核对选用报价及理由', '核对本人采购批准',
              '核对实际订单', '核对验收、退货及取消余量', '核对资产或耗材实际入库',
              '核对付款、退款与票据合同', '核对采购实际归档']
    instructions = [
        '选择已登记明细的采购，核对数量、规格、用途、预算和原件，不以手写清单代替实际采购记录。',
        '在采购台账登记供应商报价并由本人选用，核对适用需求、有效期、金额和选用理由。',
        '先在采购台账登记本人批准及依据，超预算须留存追加依据；本流程不代为批准。',
        '人工实际下单后，在原台账登记订单编号、日期和交期；本流程不会再次下单。',
        '逐项登记分批到货、退货、更正或已核准的取消余量，再在原台账明确结束验收。',
        '资产核对逐件入库来源，耗材核对实际入库批次；服务核对验收记录，不虚构库存。',
        '在财务台账核对付款、退款及其分配，票据合同关联须仍有效；缺件须先处理或留存本人例外依据。',
        '先在原采购台账完成财务核对及实际归档，再核对本步；采购、退款或来源变化后须重新核对。',
    ]
    keys = list(ACTIONS)
    return Definition(code=CODE, name='采购全过程台账核对',
        purpose='对照采购、入库与财务台账核对全过程。只记录本人核对，不代为批准、下单、付款或通知供应商，不作税务和会计结论。',
        materials=[], steps=[{'key': key, 'title': titles[index], 'instructions': instructions[index],
            'depends_on': [keys[index - 1]] if index else [], 'action': ACTIONS[key],
            'due_days': [1, 3, 4, 6, 12, 14, 18, 20][index]} for index, key in enumerate(keys)])


def linked_templates():
    return [{'domain': 'admin', 'definition': linked_definition().model_dump(mode='json'),
             'status': 'suggested', 'subject_kind': 'purchase'}]


class PurchaseWorkflowActions:
    def __init__(self, service):
        self.service, self.lock, self.purchases = service, service.lock, service.purchases

    @staticmethod
    def linked(definition):
        return definition['code'] == CODE or any(step.get('action') in ACTIONS.values()
                                                 for step in definition['steps'])

    def validate_definition(self, definition):
        expected = linked_definition().model_dump(mode='json')
        steps = {step['key']: step for step in definition['steps']}
        if definition['code'] != CODE or definition['materials'] or set(steps) != set(ACTIONS):
            raise ValueError('采购核对须保留台账八个阶段，不以手写材料代替实际业务记录。')
        for standard in expected['steps']:
            if any(steps[standard['key']].get(part) != standard.get(part) for part in
                   ('action', 'when', 'depends_on', 'materials', 'optional', 'action_input')):
                raise ValueError('采购核对的阶段与顺序不能更改；可以调整说明和期限。')

    @staticmethod
    def binding(row):
        if row['kind'] != 'purchase' or not row['data'].get('procurement'):
            raise Conflict('请选择已登记需求明细的采购，普通行政事项不能替代采购台账。')
        return {'domain': 'admin', 'kind': 'purchase', 'id': row['id'], 'version': row['version'],
                'label': row['data']['title'], 'code': row['data']['code']}

    @staticmethod
    def validate_binding(binding):
        if binding.get('domain') != 'admin' or binding.get('kind') != 'purchase':
            raise Conflict('请选择采购台账，本流程不能关联资产或普通行政事项。')

    def source(self, binding, db):
        self.validate_binding(binding)
        row = self.purchases.files.owner(binding['id'], db)
        self.binding(row)
        if row['data']['status'] in {'cancelled', 'rejected'}:
            raise Conflict('该采购已取消或退回，请保留流程历史并核对原台账。')
        return row

    def originals(self, row, refs, db):
        self.purchases.files.check(row['id'], refs, db)
        return [self.purchases.files.read(row['id'], ref, db)[0] for ref in refs]

    def fact(self, row, value, db):
        if not value or not value.get('actor'):
            raise Conflict('本阶段缺少实际办理人或结果，请先在采购台账办理。')
        return {'fact': deepcopy(value), 'originals': self.originals(row, value['evidence_ids'], db)}

    @staticmethod
    def number(value, *, positive=False):
        result = Decimal(value)
        if not result.is_finite() or result < 0 or (positive and result == 0):
            raise Conflict('数量或金额不符合采购记录，请核对原台账。')
        return result

    def plan(self, row, db):
        p = row['data']['procurement']
        plan = p['plans'][-1]
        if (plan['revision'] != p['revision'] or plan['lines'] != p['lines']
                or plan['purpose'] != p['purpose'] or plan['budget'] != p['budget']
                or p['currency'] != 'CNY' or not p['lines']):
            raise Conflict('当前需求与台账保存的需求版本不一致，请核对原台账。')
        line_ids = [line['line_id'] for line in p['lines']]
        if len(set(line_ids)) != len(line_ids):
            raise Conflict('采购需求明细重复，请核对原台账。')
        estimate = money(sum(Decimal(money(self.number(line['quantity'], positive=True) *
            self.number(line['estimated_unit_price']))) for line in p['lines']))
        if estimate != plan['estimated_total']:
            raise Conflict('需求金额与数量、单价不一致，请核对原台账。')
        self.number(p['budget'])
        return {'purchase_id': row['id'], 'record': {key: row['data'][key] for key in ('code', 'title')},
                'currency': p['currency'], 'plan': self.fact(row, plan, db)}

    def selection(self, row, db):
        p = row['data']['procurement']
        selected = p.get('selection')
        quote = next((q for q in p['quotes'] if selected and q['id'] == selected['quote_id']), None)
        if not quote or quote['revision'] != p['revision'] or not selected.get('reason'):
            raise Conflict('请先在原台账由本人选用当前需求的报价并说明理由。')
        if set(quote['prices']) != {line['line_id'] for line in p['lines']}:
            raise Conflict('选用报价未逐项覆盖当前需求，请核对原台账。')
        total = money(sum(Decimal(money(self.number(line['quantity'], positive=True) *
            self.number(quote['prices'][line['line_id']]))) for line in p['lines']))
        if total != quote['total']:
            raise Conflict('选用报价总额与逐项金额不一致，请核对原台账。')
        day = date.fromisoformat(p['order']['occurred_on']) if p.get('order') else self.service.today()
        if date.fromisoformat(quote['valid_until']) < day:
            raise Conflict('选用报价在实际下单时或当前待办理时已过期，请核对原台账。')
        return {'quote': self.fact(row, quote, db), 'selection': self.fact(row, selected, db)}

    def approval(self, row, db):
        p = row['data']['procurement']
        selected = self.selection(row, db)
        approval, quote = p.get('approval'), selected['quote']['fact']
        if (not approval or not approval.get('reference') or approval['revision'] != p['revision']
                or approval['quote_id'] != quote['id'] or approval['amount'] != quote['total']
                or (self.number(quote['total']) > self.number(p['budget']) and
                    len(approval.get('budget_exception', '').strip()) < 2)):
            raise Conflict('本人批准缺失、已撤回或与当前需求报价不一致，请先在原台账核对。')
        return {'approval': self.fact(row, approval, db)}

    def order(self, row, db):
        p = row['data']['procurement']
        order = p.get('order')
        quote = self.selection(row, db)['quote']['fact']
        self.approval(row, db)
        if (not order or not order.get('reference') or order['quote_id'] != quote['id']
                or order['supplier'] != quote['supplier'] or order['prices'] != quote['prices']
                or order['total'] != quote['total'] or order['due'] < order['occurred_on']):
            raise Conflict('实际订单尚未登记或与本人批准不一致，请先在原台账办理。')
        if any(change['status'] in {'proposed','approved'} for change in p.get('order_changes', [])):
            raise Conflict('尚有待办理的订单变更，请登记供应商实际结果或明确撤回后核对。')
        value = {'order': self.fact(row, order, db)}
        try:
            changes = applied_changes(p)
            originals = {proof['id']: proof for change in changes
                for name in ('proposal','approval','result')
                for proof in self.originals(row, change[name]['evidence_ids'], db)}
            context = recorded_change_context(p, originals)
        except OrderTermsError as exc:
            raise Conflict(str(exc)) from None
        if context:value.update(context)
        return value

    def delivery(self, row, db):
        p = row['data']['procurement']
        result = p.get('delivery_result')
        totals = self.purchases.totals(p)
        if (row['data']['status'] not in {'received', 'archived'} or not result
                or result['totals'] != totals or any(self.number(v['remaining']) for v in totals['lines'].values())):
            raise Conflict('验收尚未结束或收退货、取消余量已变化，请先在原台账完成实际验收。')
        return {'result': self.fact(row, result, db), 'totals': totals,
            'receipts': [self.fact(row, value, db) for value in p['receipts']],
            'returns': [self.fact(row, value, db) for value in p['returns']],
            'corrections': [self.fact(row, value, db) for value in p.get('receipt_corrections', [])],
            'waivers': [self.fact(row, value, db) for value in p['waivers']]}

    def posting(self, row, db):
        p, entries = row['data']['procurement'], []
        for receipt in p['receipts']:
            for line in receipt['lines']:
                source = next(v for v in p['lines'] if v['line_id'] == line['line_id'])
                accepted = self.number(line['accepted'])
                entry = {'receipt_id': receipt['id'], 'line_id': line['line_id'],
                         'category': source['category'], 'accepted': line['accepted']}
                if source['category'] == 'asset':
                    if accepted != int(accepted) or len(set(line['asset_ids'])) != accepted:
                        raise Conflict('资产实收数量与逐件入库记录不一致，请核对。')
                    assets = []
                    for identifier in line['asset_ids']:
                        asset = self.service.assets.asset(identifier, db)
                        expected = {'purchase_id': row['id'], 'line_id': line['line_id'], 'receipt_id': receipt['id']}
                        sources = [asset['data'].get('purchase_source', {})] + asset['data'].get('source_history', [])
                        if not any(all(value.get(key) == ref for key, ref in expected.items()) for value in sources):
                            raise Conflict('资产来源与本次采购验收不一致，请核对原台账。')
                        history = [value for value in asset['data'].get('asset_history', [])
                            if value['action'] in {'fulfill', 'receipt_reentered'}
                            and value.get('purchase_id') == row['id'] and value.get('receipt_id') == receipt['id']]
                        if len(history) != 1 or history[0]['after']['status'] != 'available':
                            raise Conflict('逐件资产缺少本次采购实际入库记录，请核对原台账。')
                        if line.get('order_change_id') and (history[0].get('intake_amount') != line['unit_price']
                                or history[0].get('order_change_id') != line['order_change_id']
                                or not any(all(value.get(key) == ref for key, ref in expected.items())
                                    and value.get('unit_price') == line['unit_price']
                                    and value.get('order_change_id') == line['order_change_id'] for value in sources)):
                            raise Conflict('资产入库金额与当批订单约定不一致，请核对原验收。')
                        assets.append({'id': identifier, 'intake': deepcopy(history[0])})
                    entry['assets'] = assets
                elif source['category'] == 'consumable' and accepted:
                    matches = [v for v in p.get('stock_postings', [])
                        if v['receipt_id'] == receipt['id'] and v['line_id'] == line['line_id']]
                    if len(matches) != 1:
                        raise Conflict('耗材验收未对应唯一实际入库批次，请核对或补登记。')
                    posting = matches[0]
                    stock = self.service.stock.files.owner(posting['stock_id'], db)
                    lot = next((v for v in stock['data']['lots'] if v['id'] == posting['lot_id']), None)
                    owner = {'type': 'purchase', 'id': row['id']}
                    if (not lot or lot['source'] != owner or lot['receipt_id'] != receipt['id']
                            or lot['line_id'] != line['line_id'] or lot['initial'] != posting['quantity']
                            or self.number(posting['quantity'], positive=True) > accepted):
                        raise Conflict('耗材入库批次与采购来源或数量不一致，请核对。')
                    movements = [v for v in stock['data']['history'] if v['action'] == 'purchase_receive'
                        and v.get('lot_id') == posting['lot_id'] and v.get('receipt_id') == receipt['id']
                        and v.get('line_id') == line['line_id'] and v.get('evidence_owner') == owner]
                    if len(movements) != 1 or movements[0]['quantity'] != posting['quantity']:
                        raise Conflict('耗材缺少实际入库流水，请核对原台账。')
                    self.originals(row, posting['evidence_ids'], db)
                    entry.update(posting=deepcopy(posting), lot={key: lot[key] for key in
                        ('id', 'initial', 'source', 'receipt_id', 'line_id', 'reference', 'evidence_ids')},
                        intake=deepcopy(movements[0]))
                elif source['category'] not in {'consumable', 'service'}:
                    raise Conflict('采购明细类型不受支持，请核对原台账。')
                entries.append(entry)
        return {'entries': entries, 'reversals': self.reversals(row, db)}

    def reversals(self, row, db):
        p, result, seen_assets = row['data']['procurement'], [], set()
        for records, action, target in [(p['returns'], 'supplier_return', 'returned_to_supplier'),
            (p.get('receipt_corrections', []), 'receipt_corrected', 'receipt_corrected')]:
            for value in records:
                receipt = next((v for v in p['receipts'] if v['id'] == value['receipt_id']), None)
                if not receipt:
                    raise Conflict('退货或验收更正未关联本采购的真实批次，请核对。')
                for line in value['lines']:
                    original = next((v for v in receipt['lines'] if v['line_id'] == line['line_id']), None)
                    source = next((v for v in p['lines'] if v['line_id'] == line['line_id']), None)
                    amount = self.number(line['quantity'], positive=True)
                    if not original or not source or amount > self.number(original['accepted']):
                        raise Conflict('退货或验收更正明细与原实收数量不一致，请核对。')
                    entry = {'id': value['id'], 'receipt_id': receipt['id'], 'line_id': line['line_id'],
                             'action': action, 'quantity': line['quantity'], 'category': source['category']}
                    if source['category'] == 'asset':
                        identifiers = line['asset_ids']
                        if (amount != int(amount) or len(set(identifiers)) != amount
                                or not set(identifiers) <= set(original['asset_ids'])):
                            raise Conflict('退货或更正资产与逐件实收不一致，请核对。')
                        entries = []
                        for identifier in identifiers:
                            identity = (receipt['id'], identifier)
                            if identity in seen_assets:
                                raise Conflict('同一验收资产的退货或更正记录重复，请核对。')
                            seen_assets.add(identity)
                            asset = self.service.assets.asset(identifier, db)
                            history = [v for v in asset['data'].get('asset_history', [])
                                if v['action'] == action and v.get('purchase_id') == row['id']
                                and v.get('return_id') == value['id']]
                            if (len(history) != 1 or history[0]['before']['status'] != 'available'
                                    or history[0]['after']['status'] != target
                                    or history[0]['occurred_on'] != value['occurred_on']
                                    or history[0]['actor'] != value['actor']):
                                raise Conflict('资产缺少本次退货或验收更正的实际记录，请核对原台账。')
                            entries.append({'id': identifier, 'event': deepcopy(history[0])})
                        entry['assets'] = entries
                    elif source['category'] == 'consumable':
                        postings = [v for v in p.get('stock_postings', [])
                            if v['receipt_id'] == receipt['id'] and v['line_id'] == line['line_id']]
                        if len(postings) != 1:
                            raise Conflict('耗材退货或验收更正缺少对应入库批次，请核对。')
                        posting = postings[0]
                        stock = self.service.stock.files.owner(posting['stock_id'], db)
                        native_action = 'receipt_correction' if action == 'receipt_corrected' else 'supplier_return'
                        history = [v for v in stock['data']['history'] if v['action'] == native_action
                            and v.get('lot_id') == posting['lot_id'] and v.get('receipt_id') == receipt['id']
                            and v.get('reference') == value['reference']
                            and v.get('evidence_owner') == {'type': 'purchase', 'id': row['id']}]
                        if (len(history) != 1 or self.number(history[0]['quantity'], positive=True) != amount
                                or history[0]['occurred_on'] != value['occurred_on']
                                or history[0]['actor'] != value['actor']):
                            raise Conflict('耗材缺少本次退货或验收更正的实际流水，请核对。')
                        self.originals(row, history[0]['evidence_ids'], db)
                        entry.update(stock_id=stock['id'], lot_id=posting['lot_id'], event=deepcopy(history[0]))
                    elif source['category'] != 'service':
                        raise Conflict('退货或验收更正明细类型不受支持，请核对。')
                    result.append(entry)
        return result

    def financial(self, row, db):
        if self.purchases.finance is None:
            raise Conflict('财务台账暂不可核对，请先检查本地工作台配置。')
        summary = self.purchases.finance.summary(row, db)
        if not summary['settled_current'] or summary['problems']:
            raise Conflict(summary['problems'][0] if summary['problems'] else '采购财务核对尚未完成或依据已变化，请返回财务台账。')
        value = row['data']['procurement']['reconciliation']
        self.originals(row, value['evidence_ids'], db)
        return {'reconciliation': deepcopy(value), 'summary': {key: deepcopy(summary[key]) for key in
            ('expected', 'paid', 'refunded', 'net_paid', 'difference', 'invoice_amount', 'contract_amount',
             'needs_invoice_exception', 'needs_contract_exception', 'allocations', 'reference_checks', 'fingerprint')}}

    def stage(self, action, row, db):
        if action not in ACTIONS.values():
            raise Conflict('本项采购核对动作不受支持，请核对流程模板。')
        key = next(key for key, value in ACTIONS.items() if value == action)
        basis = self.plan(row, db)
        for name, resolver in [('selection', self.selection), ('approval', self.approval),
                               ('order', self.order), ('delivery', self.delivery),
                               ('posting', self.posting), ('financial', self.financial)]:
            if key == 'record':
                return basis
            basis[name] = resolver(row, db)
            if key == name:
                return basis
        archive = row['data']['procurement'].get('archive')
        if (row['data']['status'] != 'archived' or not archive
                or archive['occurred_on'] < basis['financial']['reconciliation']['occurred_on']):
            raise Conflict('采购尚未实际归档，请先在原台账完成归档。')
        basis['archive'] = self.fact(row, archive, db)
        return basis

    @staticmethod
    def problem(exc):
        return str(exc) if isinstance(exc, Conflict) else '采购阶段资料暂不能核对，请保留历史并检查原台账和原件。'

    def inspect_case(self, data):
        if not self.linked(data['definition']):
            return None
        binding = data.get('binding')
        with self.lock, self.service.admin.connect() as db:
            try:
                if not binding:
                    raise Conflict('请先选择已登记需求明细的采购。')
                row = self.source(binding, db)
            except (Conflict, Missing, ValueError, KeyError, TypeError) as exc:
                problem = self.problem(exc)
                return {'subject': None, 'fingerprint': digest([binding, problem]),
                    'stages': {step['key']: {'fingerprint': None, 'snapshot': None, 'problems': [problem]}
                               for step in data['definition']['steps']},
                    'stale_steps': [key for key, item in data['steps'].items() if item['status'] != 'pending'],
                    'closed_current': False, 'problems': [problem]}
            stages, stale = {}, set()
            for step in data['definition']['steps']:
                try:
                    snapshot = self.stage(step['action'], row, db)
                    state = {'fingerprint': digest(snapshot), 'snapshot': snapshot, 'problems': []}
                except (Conflict, Missing, ValueError, KeyError, TypeError, ArithmeticError) as exc:
                    state = {'fingerprint': None, 'snapshot': None, 'problems': [self.problem(exc)]}
                stages[step['key']] = state
                old = data['steps'][step['key']]
                if old['status'] != 'pending':
                    receipt = (old.get('result') or {}).get('business', {})
                    if (receipt.get('id') != row['id'] or receipt.get('action') != step['action']
                            or receipt.get('observational') is not True or state['problems']
                            or receipt.get('fingerprint') != state['fingerprint']
                            or receipt.get('snapshot') != state['snapshot']):
                        stale.add(step['key'])
        while True:
            children = {step['key'] for step in data['definition']['steps'] if stale.intersection(step['depends_on'])}
            if children <= stale:
                break
            stale.update(children)
        return {'subject': {'id': row['id'], 'kind': 'purchase', 'label': row['data']['title'],
            'code': row['data']['code'], 'status': row['data']['status']},
            'fingerprint': digest([row['id'], row['version'], stages]), 'stages': stages,
            'stale_steps': sorted(stale), 'problems': [],
            'closed_current': data['status'] == 'completed' and not stale
                and all(data['steps'][key]['status'] == 'done' and not stages[key]['problems'] for key in ACTIONS)}

    def execute(self, binding, step, actor):
        with self.lock, self.service.admin.connect() as db:
            row = self.source(binding, db)
            snapshot = self.stage(step['action'], row, db)
        return {'domain': 'admin', 'id': row['id'], 'version': row['version'], 'action': step['action'],
            'status': row['data']['status'], 'actor': actor, 'at': timestamp(), 'observational': True,
            'fingerprint': digest(snapshot), 'snapshot': deepcopy(snapshot)}

    def verify(self, binding):
        with self.lock, self.service.admin.connect() as db:
            row = self.source(binding, db)
            self.stage(ACTIONS['archive'], row, db)
            return row

    def export_snapshot(self, binding):
        self.validate_binding(binding)
        with self.lock, self.service.admin.connect() as db:
            row = self.purchases.files.owner(binding['id'], db)
            self.binding(row)
            return {'kind': 'purchase', 'snapshot': {'purchase': without_bytes(row)},
                    'exported_at': timestamp()}
