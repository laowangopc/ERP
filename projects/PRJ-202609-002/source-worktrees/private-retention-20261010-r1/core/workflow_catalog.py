"""Editable starting points, not effective policy or automated business tools.

Catalogue reads never create or enable stored templates. Only the owner can
create a draft, adapt its rules, and explicitly publish a version.
"""
from core.workflow_models import Definition


def _entry(domain, code, name, purpose, fields, steps):
    materials = [{'key': key, 'label': label, 'kind': kind} for key, label, kind in fields]
    definitions = []
    for index, (key, title, instructions, required) in enumerate(steps):
        definitions.append({'key': key, 'title': title, 'instructions': instructions,
                            'materials': required, 'depends_on': [steps[index - 1][0]] if index else [],
                            'due_days': (index + 1) * 3})
    spec = Definition(code=code, name=name, purpose=purpose, materials=materials, steps=definitions)
    return {'domain': domain, 'definition': spec.model_dump(mode='json'), 'status': 'suggested'}


def _b14():
    """The reference procedure distinguishes seal use from ordinary filing."""
    spec = Definition(code='B-14', name='用印与文件归档',
        purpose='先选择是否需要用印，再核对适用步骤；此参考流程不代替用印或文件台账的实际办理。',
        materials=[
            {'key': 'document', 'label': '文件名称及版本', 'kind': 'text'},
            {'key': 'handling', 'label': '文件办理情况', 'kind': 'choice',
             'choices': ['需要用印', '无需用印']},
            {'key': 'seal', 'label': '印章及授权依据', 'kind': 'text', 'required': False},
            {'key': 'copies', 'label': '用印份数及接收对象', 'kind': 'text', 'required': False},
            {'key': 'archive_no', 'label': '实际归档编号', 'kind': 'text'},
        ], steps=[
            {'key': 'review', 'title': '核对文件与用印授权',
             'instructions': '核对文件版本、印章、份数和授权；异常先请示，不自动批准。',
             'materials': ['document', 'seal', 'copies'], 'when': {'material': 'handling', 'equals': '需要用印'}, 'due_days': 3},
            {'key': 'approve', 'title': '本人确认用印',
             'instructions': '确认同意的文件版本和份数，内容变更后须重新核对。',
             'materials': ['document', 'copies'], 'depends_on': ['review'],
             'when': {'material': 'handling', 'equals': '需要用印'}, 'due_days': 6},
            {'key': 'perform', 'title': '记录线下用印结果',
             'instructions': '实际用印后记录经办、日期和凭据；本步骤不会自动盖章。',
             'materials': ['seal'], 'depends_on': ['approve'],
             'when': {'material': 'handling', 'equals': '需要用印'}, 'due_days': 9},
            {'key': 'plain_review', 'title': '核对普通文件归档条件',
             'instructions': '对照行政文件档案核对原件、版本、分类和保留期限。',
             'materials': ['document'], 'when': {'material': 'handling', 'equals': '无需用印'}, 'due_days': 9},
            {'key': 'archive', 'title': '核对文件归档及去向',
             'instructions': '在实际台账核对归档编号、保管位置和借还安排；不能仅凭本流程认定已归档。',
             'materials': ['document', 'archive_no'], 'depends_on': ['perform', 'plain_review'], 'due_days': 12},
        ])
    return {'domain': 'admin', 'definition': spec.model_dump(mode='json'), 'status': 'suggested'}


def catalog():
    return [
        _entry('finance', 'B-01', '票据归档', '对照原件核对票据，并保留确认与归档依据。',
            [('receipt', '票据记录编号', 'text'), ('purpose', '业务用途', 'text'), ('amount', '确认总金额', 'money')], [
                ('intake', '核对原件与重复票据', '在票据工作台检查原件、页数和重复提示，记录核对结果。', ['receipt', 'purpose']),
                ('review', '核对金额和票据事实', '对照原件与识别结果逐项核对。金额不一致时先修正并复核。', ['amount']),
                ('archive', '确认票据已归档', '在票据工作台完成确认归档，再记录归档编号及结果；此步骤不会代为操作票据。', ['receipt'])]),
        _entry('finance', 'B-02', '月度财务交接', '记录月包交付、退回补件与最终接收结果。',
            [('period', '交付月份', 'text'), ('package', '交付包名称及版本', 'text'), ('recipient', '接收方', 'text')], [
                ('collect', '检查月度材料', '核对已确认票据和缺件项，缺件未解决不得确认本步完成。', ['period']),
                ('prepare', '确认交付版本', '在票据工作台生成月包，记录名称、版本及核对依据。', ['package']),
                ('deliver', '记录交付结果', '人工发送材料后记录时间、对象和回执，不在此自动外发。', ['recipient']),
                ('accept', '处理退回并确认接收', '有退回先重新办理交付步骤，补件后记录最终接收依据。', ['package'])]),
        _entry('finance', 'B-03', '费用报销', '核对费用、批准依据、实际付款及对账结果，不自动转账。',
            [('applicant', '报销人', 'text'), ('purpose', '费用用途及明细', 'text'), ('receipts', '关联票据编号', 'text'), ('amount', '报销金额', 'money')], [
                ('review', '核对明细和票据', '检查费用用途、重复报销及票据金额；缺票需先记录并解决例外。', ['applicant', 'purpose', 'receipts', 'amount']),
                ('approve', '本人确认报销', '核实可报销范围和金额，记录决定依据。金额变更须重新确认。', ['amount']),
                ('payment', '登记实际付款', '线下实际付款后登记凭据和日期，未付款不得填写已完成。', ['amount']),
                ('reconcile', '核对付款与报销', '核对实际付款、报销明细和票据对应关系，处理差额后记录结果。', ['receipts'])]),
        _entry('finance', 'B-04', '收付款与往来核对', '跟进到期往来，保留部分结算和差异处理依据。',
            [('party', '往来对象', 'text'), ('basis', '合同或订单编号', 'text'), ('amount', '应收或应付金额', 'money'), ('due', '到期日', 'date')], [
                ('register', '核对往来事项', '明确应收或应付方向、金额和合同依据，记录确认结果。', ['party', 'basis', 'amount', 'due']),
                ('follow', '跟进到期结算', '人工联系后记录回应及安排，不自动发送承诺或发起付款。', ['due']),
                ('match', '核对实际流水', '以实际银行或支付凭据核对；部分结算需保留未结余额。', ['amount']),
                ('resolve', '处理差异并确认余额', '逐项处理退款、手续费或金额不符，记录最终余额及后续安排。', ['basis'])]),
        _entry('legal', 'B-05', '合同审查与定稿', '保留原件、审阅意见和确认版本；重要问题交专业复核。',
            [('contract', '合同记录编号', 'text'), ('context', '交易背景与目标', 'text'), ('version', '拟定稿版本', 'text')], [
                ('intake', '检查合同原件完整性', '核对页数、附件、主体和交易背景，扫描或缺页先补齐。', ['contract', 'context']),
                ('review', '记录条款审阅意见', '核对价款、履约、违约、终止等适用事项，记录原文位置和处理意见。', ['contract']),
                ('revise', '核对修改及未决问题', '逐条记录意见采纳或不采纳原因；需要专业判断的事项先完成复核。', ['version']),
                ('final', '本人确认定稿', '确认最终版本及未决风险处理结果，此记录不等于签约或法律结论。', ['version'])]),
        _entry('legal', 'B-06', '签署、履约与续约', '分别记录签署结果、履约证据和续约或终止决定。',
            [('contract', '已签合同编号及版本', 'text'), ('obligations', '义务及里程碑清单', 'text'), ('due', '最近履约日', 'date')], [
                ('signed', '核对已签版', '人工核对签署结果、主体和附件，保留已签版本依据。', ['contract']),
                ('plan', '核对履约计划', '逐项列出交付、收付款、通知及续约期限，记录人工确认。', ['obligations', 'due']),
                ('perform', '登记履约证据', '每项义务核对实际结果，未完成或争议项先解决，不得统一写已履约。', ['obligations']),
                ('decision', '确认续约或终止安排', '记录本人决定和必要专业复核，以及相关归档位置。', ['contract'])]),
        _entry('people', 'B-07', '员工入职', '按岗位收集资料、办理账号和物品，并核对入职结果。',
            [('employee', '员工记录编号', 'text'), ('role', '岗位及入职资料清单', 'text'), ('start', '入职日期', 'date')], [
                ('collect', '核对入职材料', '按岗位清单核对所需材料，缺件先补收，敏感原件留在人事域。', ['employee', 'role', 'start']),
                ('contract', '核对劳动合同办理', '记录合同编号、签收情况和需要跟进的事项，不在此自动签约。', ['employee']),
                ('provision', '核对账号和物品', '实际办理后记录账号授权结果与资产编号，不填写密码。', ['employee', 'role']),
                ('activate', '确认入职完成', '核对材料和办理证据，再在人力台账确认在职，记录对应结果。', ['employee'])]),
        _entry('people', 'B-08', '转正、任职变更与续签', '准备决定所需材料，保留生效事实及历史。',
            [('employee', '员工记录编号', 'text'), ('change', '办理类型与变更内容', 'text'), ('effective', '拟生效日期', 'date')], [
                ('prepare', '收集评价与相关材料', '根据转正、变更或续签事项收集材料，不使用固定结论代替评价。', ['employee', 'change']),
                ('decide', '记录本人决定', '记录同意、延期或其他决定及依据；需要专业复核时先完成。', ['effective']),
                ('record', '登记生效结果', '记录变更前后事实、实际生效日期及相关台账处理情况。', ['change', 'effective']),
                ('follow', '核对后续事项', '核对合同、权限、物品和提醒是否需同步办理，并保留结果。', ['employee'])]),
        _entry('people', 'B-09', '员工离职交接', '核对工作、资产、账号及未结事项后再确认离职办结。',
            [('employee', '员工记录编号', 'text'), ('end', '离职日期', 'date'), ('handover', '交接事项与接收方', 'text')], [
                ('start', '核对离职安排', '核对日期、交接范围和接收人，记录本人确认。', ['employee', 'end', 'handover']),
                ('work', '核对工作与资料交接', '逐项核对实际接收结果和保管位置，未完成项保持待办。', ['handover']),
                ('assets', '核对资产和账号', '检查物品归还、账号停用和授权回收证据，不记录明文凭据。', ['employee']),
                ('settle', '核对未结费用与合同事项', '记录财务及合同事项的处理结论，有争议时暂停并交专业复核。', ['employee']),
                ('finish', '确认离职办结', '核对所有办理证据后，在人力台账完成离职并记录结果。', ['employee', 'end'])]),
        _entry('admin', 'B-10', '办公采购与验收入账资料', '保留从需求到验收、票据和资产登记的办理依据。',
            [('request', '采购申请编号', 'text'), ('items', '需求明细与用途', 'text'), ('amount', '申请金额', 'money'), ('vendor', '供应商及报价依据', 'text')], [
                ('request', '核对采购需求', '明确规格、数量、用途和预算依据，先解决缺项。', ['request', 'items', 'amount']),
                ('compare', '核对报价与供应商', '记录比价结果或免比价原因，以及供应商选择依据。', ['vendor']),
                ('approve', '本人确认采购', '核对最终金额、对象和范围；变化后必须重新确认。', ['amount', 'vendor']),
                ('order', '登记合同或订单结果', '人工下单或签约后记录编号与版本，本流程不会代为下单。', ['request']),
                ('receive', '记录到货验收', '逐项核对数量与质量，部分到货或退货先处理，不得误报全部验收。', ['items']),
                ('close', '核对付款、票据与入库', '核对付款凭据、票据编号及资产或耗材入库结果，再记录归档位置。', ['request'])]),
        _entry('admin', 'B-11', '资产领还、盘点与处置', '记录资产现状、保管变动和盘点处理结果。',
            [('asset', '资产编号', 'text'), ('custodian', '保管人及位置', 'text'), ('operation', '领用、归还、盘点或处置事项', 'text')], [
                ('verify', '核对资产与办理事项', '对照实物和台账核对编号、现状及办理原因。', ['asset', 'custodian', 'operation']),
                ('approve', '确认办理安排', '核对领用资格、交接对象或处置批准依据。', ['operation']),
                ('perform', '记录实际办理结果', '线下办理后记录交接、盘点差异或维修处置凭据。', ['asset']),
                ('reconcile', '核对资产台账', '确认保管人、位置和状态与实物一致，差异未解决时先退回处理。', ['custodian'])]),
        _entry('admin', 'B-12', '证照、租赁与订阅续期', '核对期限和续办条件，记录续办或停用后的新状态。',
            [('subject', '证照或服务名称', 'text'), ('expiry', '原到期日', 'date'), ('decision', '续办或停用决定', 'text')], [
                ('check', '核对期限与材料', '确认主体、原期限、续办条件与缺件清单。', ['subject', 'expiry']),
                ('decide', '本人确认续办安排', '核对费用、用途和继续使用需要，记录决定依据。', ['decision']),
                ('perform', '登记实际办理结果', '实际续办或停用后，记录结果凭据及新期限或终止日期。', ['subject']),
                ('update', '核对台账与旧提醒', '核对新状态并关闭旧事项，仍需跟进的另建办理记录。', ['decision'])]),
        _entry('admin', 'B-13', '会议决议跟进', '保留经确认的纪要和每项决议的执行、验收结果。',
            [('meeting', '会议主题及日期', 'text'), ('minutes', '纪要归档位置', 'text'), ('decisions', '决议、责任人及期限', 'text')], [
                ('minutes', '核对会议纪要', '核对参会、议题及讨论结论，记录确认版本。', ['meeting', 'minutes']),
                ('assign', '确认决议办理安排', '逐项明确责任人、期限和结果要求，不能以会议结束代替落实。', ['decisions']),
                ('follow', '跟进决议办理', '逐项记录实际进展，延期、撤回或变更需保留原因。', ['decisions']),
                ('accept', '验收决议结果', '核对每项完成依据和未结事项，记录验收及归档位置。', ['minutes', 'decisions'])]),
        _b14(),
    ]
