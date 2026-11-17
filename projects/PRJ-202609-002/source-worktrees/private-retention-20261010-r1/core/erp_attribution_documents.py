"""Render immutable attribution snapshots. No database, network or filesystem I/O.

XLSX uses literal OOXML cells (never formulas), so user-entered names/codes cannot
become spreadsheet commands. Reports share the same server-calculated tables.
"""
from dataclasses import dataclass
from decimal import Decimal
from html import escape
from io import BytesIO
import re
from urllib.parse import quote
from zipfile import ZipFile, ZIP_DEFLATED

LABELS = {'organization': '组织', 'supplier': '供应商', 'project': '项目', 'cost_center': '成本中心'}
KINDS = {'all': '报销与采购分别统计', 'reimbursement': '报销', 'purchase': '采购'}
STATUSES = {'draft': '待补齐', 'submitted': '待批准', 'returned': '已退回', 'approved': '已批准',
    'closed': '已办结', 'cancelled': '已取消', 'requested': '待批准', 'ordered': '已下单',
    'receiving': '分批验收中', 'received': '验收结束', 'archived': '已归档', 'rejected': '已驳回',
    'completed': '已完成'}
MAX_ROWS = 50000
MAX_TEXT = 32767


@dataclass(frozen=True)
class Link:
    text: str
    url: str


def literal(value):
    text = '' if value is None else str(value)
    if len(text) > MAX_TEXT or re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]', text):
        raise ValueError('报告字段过长或含有不支持的字符，请检查原记录后重新生成。')
    return text


def xml(value):
    return escape(literal(value), quote=True)


def refs(values):
    return [' · '.join(str(r.get(k, '')) for k in ('code', 'name')) + f"（ID：{r['id']}，版本：{r['version']}）"
            if (r := values.get(d)) else '未分配' for d in LABELS]


def source_url(origin, source):
    if source.get('office_access') is True:
        return (origin.rstrip('/') + '/?office_kind=' + quote(source['kind'], safe='') +
                '&office_id=' + quote(source['id'], safe=''))
    path = '/api/finance-operations/reimbursements/' if source['kind'] == 'reimbursement' else '/api/admin/purchases/'
    return origin.rstrip('/') + path + quote(source['id'], safe='')


def monthly_tables(snapshot, origin):
    monthly = snapshot.get('monthly_comparison')
    if not monthly:
        return []
    rows = [['月份', '分组 ID', '分组编码', '分组名称', '本次开始日期', '本次结束日期', '完整月份',
        '报销笔数', '报销金额（元）', '报销金额（精确文本）', '报销环比金额（元）', '报销环比（%）', '报销对比说明',
        '采购笔数', '采购金额（元）', '采购金额（精确文本）', '采购环比金额（元）', '采购环比（%）', '采购对比说明',
        '报销未计入笔数', '采购未计入笔数', '范围内无原单补零']]
    lookup = {}
    for row in monthly['rows']:
        lookup[(row['id'], row['month'])] = row
        values = [row['month'], row['id'], row['code'], row['name'], row['period']['from'], row['period']['to'],
            '是' if row['period']['whole_month'] else '否']
        for kind in ('reimbursement', 'purchase'):
            change = row['comparison'][kind]
            values += [row[kind]['count'], Decimal(row[kind]['amount']), row[kind]['amount'],
                Decimal(change['amount_change']) if change['amount_change'] is not None else '',
                Decimal(change['rate_percent']) if change['rate_percent'] is not None else '', change['note']]
        values += [row['excluded_by_kind']['reimbursement'], row['excluded_by_kind']['purchase'], '是' if row['zero_filled'] else '否']
        rows.append(values)
    comparisons = []
    for kind in ('reimbursement', 'purchase'):
        header = ['分组 ID', '分组编码', '分组名称']
        for period in monthly['periods']:
            label = period['month'] + ('（非整月）' if not period['whole_month'] else '')
            header += [label + '金额（元）', label + '环比金额（元）', label + '环比（%）或说明']
        matrix = [header]
        for group in monthly['groups']:
            values = [group['id'], group['code'], group['name']]
            for period in monthly['periods']:
                row = lookup[(group['id'], period['month'])]
                change = row['comparison'][kind]
                values += [Decimal(row[kind]['amount']), Decimal(change['amount_change']) if change['amount_change'] is not None else '',
                    Decimal(change['rate_percent']) if change['rate_percent'] is not None else change['note']]
            matrix.append(values)
        comparisons.append((KINDS[kind] + '跨月对比', matrix))
    total_rows = [['月份', '开始日期', '结束日期', '完整月份', '报销笔数', '报销金额（元）', '报销金额（精确文本）',
                   '采购笔数', '采购金额（元）', '采购金额（精确文本）', '报销未计入笔数', '采购未计入笔数']]
    for row in monthly['month_totals']:
        total_rows.append([row['month'], row['period']['from'], row['period']['to'], '是' if row['period']['whole_month'] else '否',
            row['reimbursement']['count'], Decimal(row['reimbursement']['amount']), row['reimbursement']['amount'],
            row['purchase']['count'], Decimal(row['purchase']['amount']), row['purchase']['amount'],
            row['excluded_by_kind']['reimbursement'], row['excluded_by_kind']['purchase']])
    undated = [['分组 ID', '分组编码', '分组名称', '未归月计入报销笔数', '未归月计入报销金额（元）', '报销金额（精确文本）',
               '未归月计入采购笔数', '未归月计入采购金额（元）', '采购金额（精确文本）', '原查询报销未计入笔数', '原查询采购未计入笔数']]
    for row in monthly['undated_rows']:
        undated.append([row['id'], row['code'], row['name'], row['reimbursement']['count'], Decimal(row['reimbursement']['amount']),
            row['reimbursement']['amount'], row['purchase']['count'], Decimal(row['purchase']['amount']), row['purchase']['amount'],
            row['excluded_by_kind']['reimbursement'], row['excluded_by_kind']['purchase']])
    linked = [['月份', '分组 ID', '分组编码', '分组名称', '业务类型', '原单编号', '原单名称', '原单 ID', '原单版本',
        '业务日期', '日期口径', '原单链接', '原单金额（元）', '金额（精确文本）', '是否计入原查询', '是否计入月份',
        '月度计入依据', '月度排除原因', '原查询计入依据', '原查询排除原因', '日期待核对原因']]
    by_source = {(item['source']['kind'], item['source']['id']): item for item in
        [*snapshot['items'], *snapshot['hidden_exclusions'], *snapshot.get('date_exclusions', [])]}
    for row in [*monthly['rows'], *monthly['undated_rows']]:
        for ref in row['source_refs']:
            item = by_source[(ref['kind'], ref['id'])]
            source = item['source']
            linked.append([row['month'] or '日期未定', row['id'], row['code'], row['name'], KINDS[source['kind']], source['code'],
                source['title'], source['id'], source['version'], source['business_date'] or '待核对', source['date_basis'],
                Link('打开原记录', source_url(origin, source)), Decimal(source['amount']), source['amount'],
                '是' if item['included'] else '否', '是' if ref['month_included'] else '否',
                ref['inclusion_basis'], ref['excluded_reason'], item['inclusion_basis'], item['excluded_reason'], source['date_problem']])
    return [('月度归属汇总', rows), *comparisons, ('各月金额合计', total_rows), ('日期未定归属', undated), ('月度原单关联', linked)]


def tables(snapshot, meta, origin):
    query = snapshot['query']
    notes = [['项目', '内容'], ['报告编号', meta['number']], ['报告 ID', meta['id']],
        ['生成时间（UTC）', meta['created_at']], ['生成人', meta.get('created_by_display', meta['created_by'])],
        ['资料范围', '测试资料' if meta['mode'] == 'synthetic-only' else '公司事务资料'],
        ['数据读取时间（UTC）', snapshot['observed_at']], ['数据摘要', snapshot['fingerprint']],
        ['业务类型', KINDS[query['kind']]], ['分组依据', LABELS[query['group_by']]],
        ['汇总方式', '月份与归属对比' if query.get('view_mode') == 'month_attribution' else '归属汇总'],
        ['名称或编号', query['q'] or '全部'], ['显示已取消或驳回', '是' if query['include_cancelled'] else '否'],
        ['开始日期', query.get('date_from') or '不限'], ['结束日期', query.get('date_to') or '不限'],
        ['开始月份', query.get('month_from') or '不限'], ['结束月份', query.get('month_to') or '不限'],
        ['实际筛选开始日期', snapshot.get('date_scope', {}).get('from') or '不限'],
        ['实际筛选结束日期', snapshot.get('date_scope', {}).get('to') or '不限'],
        ['日期口径', snapshot.get('date_scope_note', '历史报告未记录日期条件')],
        ['显示记录数', len(snapshot['items'])], ['默认隐藏的排除记录数', len(snapshot['hidden_exclusions'])],
        ['日期待核对而未计入的记录数', len(snapshot.get('date_exclusions', []))],
        ['计入报销笔数', snapshot['totals']['reimbursement']['count']],
        ['计入报销申请金额（元，精确文本）', snapshot['totals']['reimbursement']['amount']],
        ['计入采购笔数', snapshot['totals']['purchase']['count']],
        ['计入采购登记金额（元，精确文本）', snapshot['totals']['purchase']['amount']]]
    for d, name in LABELS.items():
        ref = snapshot['filter_labels'].get(d)
        notes.append([name + '筛选', f"{ref['code']} · {ref['name']}（ID：{ref['id']}，版本：{ref['version']}）" if ref else '全部'])
    notes.extend([
        ['统计口径', snapshot['scope_note']],
        ['计入规则', '仅按原单 ID 计一次；已核对且有效的原单计入对应业务金额；未分配归属仍单列计入。归属选择不是审批或付款凭证。'],
        ['排除范围', '满足归属、关键字和期间条件，但原单变更待核对或已取消/驳回的记录列入排除明细。按期间查询时，业务日期缺失或无法核对的记录也列入排除明细；有效日期在期间之外的原单不属于本报告范围。'],
        ['日期缺失处理', '未限定日期时保留原统计口径，日期缺失单列提示；限定日期或月份时，无法确认业务日期的原单不计入。历史归属快照未保存日期时明确标注，不从当前日期倒填历史。'],
        ['原单链接', '链接需登录且指向当前原单；本报告金额、归属和历史为生成时快照，不随原单后续修改而变化。'],
        ['历史范围', '保留本次范围内各原单的全部归属修改快照，含后来改变归属前的旧关联；原业务修改和批准记录仍在原业务页保留。'],
        ['数值精度', '金额来自服务端十进制汇总。数值超过 Excel 15 位有效数字时以文本保存；精确文本金额列始终保留。'],
        ['版本保留', '每次生成新增报告，所有文件同时保存；旧报告不覆盖、不重新计算。']])
    monthly = snapshot.get('monthly_comparison')
    if monthly:
        notes.extend([['月度对比口径', monthly['scope_note']], ['月度范围', monthly['range_basis']],
            ['对比月份数', len(monthly['periods'])], ['对比归属数', len(monthly['groups'])],
            ['已归月报销金额（元）', monthly['dated_totals']['reimbursement']['amount']],
            ['未归月计入报销金额（元）', monthly['undated_totals']['reimbursement']['amount']],
            ['已归月采购金额（元）', monthly['dated_totals']['purchase']['amount']],
            ['未归月计入采购金额（元）', monthly['undated_totals']['purchase']['amount']],
            ['月度核对依据', '已归月计入金额加未归月计入金额，分别对应原查询的报销、采购金额。月度排除笔数含已隐藏的取消/驳回原单，不计入金额。'],
            ['分组关联', '月度原单关联逐单记录月份、归属 ID、原单 ID/链接、计入依据和排除原因；旧归属快照仍在归属修改记录中。']])
    grouped = [['分组 ID', LABELS[query['group_by']] + '编码', LABELS[query['group_by']] + '名称',
        '报销笔数', '报销申请金额（元）', '报销金额（精确文本）', '采购笔数', '采购登记金额（元）', '采购金额（精确文本）', '未计入笔数（页面可见）']]
    for group in snapshot['groups']:
        grouped.append([group['id'], group['code'], group['name'], group['reimbursement']['count'],
            Decimal(group['reimbursement']['amount']), group['reimbursement']['amount'], group['purchase']['count'],
            Decimal(group['purchase']['amount']), group['purchase']['amount'], group['excluded_count']])
    headers = ['业务类型', '原单编号', '原单名称', '原单 ID', '原单版本', '原单状态',
        '业务日期', '业务月份', '日期口径', '日期待核对原因', '原单链接',
        '原单金额（元）', '金额（精确文本）', '金额口径', *LABELS.values(), '归属版本', '是否计入',
        '计入依据', '排除原因', '是否显示在查询页', '归属核对人', '归属核对时间（UTC）', '调整原因',
        '上次核对原单版本', '上次核对原单金额', '提示', '原单数据摘要', '归属历史摘要']
    details, exclusions = [headers], [headers]
    history = [['业务类型', '原单编号', '原单 ID', '原单链接', '归属版本', '快照位置',
        '当时原单编号', '当时原单版本', '当时业务日期', '当时业务月份', '当时日期口径',
        '当时原单金额（元）', '当时金额（精确文本）',
        *LABELS.values(), '操作人', '时间（UTC）', '修改或核对原因']]
    for item in snapshot['items'] + snapshot['hidden_exclusions'] + snapshot.get('date_exclusions', []):
        source = item['source']
        pinned = item.get('source_snapshot') or {}
        link = Link('打开原记录', source_url(origin, source))
        row = [KINDS[source['kind']], source['code'], source['title'], source['id'], source['version'],
            STATUSES.get(source['status'], '待核对（' + source['status'] + '）'),
            source.get('business_date') or '待补齐', source.get('business_month') or '待补齐',
            source.get('date_basis'), source.get('date_problem'), link,
            Decimal(source['amount']), source['amount'], source['amount_basis'], *refs(item['references']),
            item['version'], '是' if item['included'] else '否', item['inclusion_basis'], item['excluded_reason'],
            '是' if item['visible_in_query'] else '否', item.get('actor'), item.get('changed_at'), item['reason'],
            pinned.get('version'), pinned.get('amount'), '；'.join(item['warnings']),
            item['source_fingerprint'], item['history_digest']]
        details.append(row)
        if not item['included']:
            exclusions.append(row)
        snapshots = [(h['version'], '修改前', h['before']) for h in item.get('history', [])]
        if item.get('changed_at'):
            snapshots.append((item['version'], '当前归属', item))
        for version, position, value in snapshots:
            original = value.get('source_snapshot') or {}
            history.append([KINDS[source['kind']], source['code'], source['id'], link, version, position,
                original.get('code'), original.get('version'),
                (original.get('business_date') or '待核对') if 'business_date' in original else '旧记录未保存日期快照',
                original.get('business_month'), original.get('date_basis'),
                Decimal(original['amount']) if original.get('amount') is not None else '', original.get('amount'),
                *refs(value.get('references') or {}), value.get('actor'), value.get('changed_at'), value.get('reason')])
    sheets = [('查询说明', notes), ('归属汇总', grouped), *monthly_tables(snapshot, origin),
              ('原单与归属', details), ('排除明细', exclusions), ('归属修改记录', history)]
    for _, rows in sheets:
        if len(rows) > MAX_ROWS:
            raise ValueError('本次报告明细或修改记录超过 50000 行，请缩小查询范围后重新生成。')
        for row in rows:
            for cell in row:
                literal(cell.text if isinstance(cell, Link) else cell)
    return sheets


def column(number):
    result = ''
    while number:
        number, remainder = divmod(number - 1, 26)
        result = chr(65 + remainder) + result
    return result


def workbook(sheets):
    """Small dependency-free OOXML serializer; all dynamic text is inlineStr."""
    out = BytesIO()
    ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    rel_ns = 'http://schemas.openxmlformats.org/package/2006/relationships'
    types = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
    with ZipFile(out, 'w', ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            + ''.join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' for i in range(1, len(sheets) + 1)) + '</Types>')
        archive.writestr('_rels/.rels', f'<Relationships xmlns="{rel_ns}"><Relationship Id="rId1" Type="{types}officeDocument" Target="xl/workbook.xml"/></Relationships>')
        archive.writestr('xl/workbook.xml', f'<workbook xmlns="{ns}" xmlns:r="{types[:-1]}"><bookViews><workbookView/></bookViews><sheets>'
            + ''.join(f'<sheet name="{xml(name)}" sheetId="{i}" r:id="rId{i}"/>' for i, (name, _) in enumerate(sheets, 1))
            + '</sheets></workbook>')
        archive.writestr('xl/_rels/workbook.xml.rels', f'<Relationships xmlns="{rel_ns}">'
            + ''.join(f'<Relationship Id="rId{i}" Type="{types}worksheet" Target="worksheets/sheet{i}.xml"/>' for i in range(1, len(sheets) + 1))
            + f'<Relationship Id="rId{len(sheets) + 1}" Type="{types}styles" Target="styles.xml"/></Relationships>')
        archive.writestr('xl/styles.xml', f'<styleSheet xmlns="{ns}"><fonts count="2">'
            '<font><sz val="11"/><name val="Microsoft YaHei"/></font><font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Microsoft YaHei"/></font></fonts>'
            '<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FF244C68"/><bgColor indexed="64"/></patternFill></fill></fills>'
            '<borders count="1"><border/></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            '<cellXfs count="3"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>'
            '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>'
            '<xf numFmtId="4" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"><alignment vertical="top"/></xf></cellXfs>'
            '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')
        for i, (_, rows) in enumerate(sheets, 1):
            body, links = [], []
            width = max(len(row) for row in rows)
            for r, values in enumerate(rows, 1):
                cells = []
                for c, value in enumerate(values, 1):
                    address = f'{column(c)}{r}'
                    if isinstance(value, Link):
                        links.append((address, value.url))
                        value = value.text
                    number = isinstance(value, (int, Decimal)) and not isinstance(value, bool)
                    # Excel has 15 significant decimal digits; never round a
                    # larger value to fit a float. Exact text columns also remain.
                    if number and len(Decimal(value).as_tuple().digits) <= 15 and abs(value) < 10 ** 15:
                        cells.append(f'<c r="{address}" s="{1 if r == 1 else 2 if isinstance(value, Decimal) else 0}"><v>{value}</v></c>')
                    else:
                        cells.append(f'<c r="{address}" s="{1 if r == 1 else 0}" t="inlineStr"><is><t xml:space="preserve">{xml(value)}</t></is></c>')
                body.append(f'<row r="{r}">' + ''.join(cells) + '</row>')
            link_xml = '<hyperlinks>' + ''.join(f'<hyperlink ref="{address}" r:id="rId{j}"/>' for j, (address, _) in enumerate(links, 1)) + '</hyperlinks>' if links else ''
            archive.writestr(f'xl/worksheets/sheet{i}.xml', f'<worksheet xmlns="{ns}" xmlns:r="{types[:-1]}">'
                f'<dimension ref="A1:{column(width)}{len(rows)}"/><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
                + (f'<cols><col min="1" max="1" width="28" customWidth="1"/><col min="2" max="2" width="100" customWidth="1"/></cols>'
                 if i == 1 else f'<cols><col min="1" max="{width}" width="24" customWidth="1"/></cols>') + '<sheetData>' + ''.join(body)
                + f'</sheetData><autoFilter ref="A1:{column(width)}{len(rows)}"/>' + link_xml + '</worksheet>')
            if links:
                archive.writestr(f'xl/worksheets/_rels/sheet{i}.xml.rels', f'<Relationships xmlns="{rel_ns}">'
                    + ''.join(f'<Relationship Id="rId{j}" Type="{types}hyperlink" Target="{xml(url)}" TargetMode="External"/>' for j, (_, url) in enumerate(links, 1)) + '</Relationships>')
    return out.getvalue()


def html_report(sheets, meta):
    title = meta.get('title', '报销与采购归属汇总报告')
    def cell(value):
        return f'<a href="{xml(value.url)}">{xml(value.text)}</a>' if isinstance(value, Link) else xml(value)
    sections = []
    for name, rows in sheets:
        sections.append('<section><h2>' + xml(name) + '</h2><div class="table"><table><thead><tr>'
            + ''.join('<th>' + cell(v) + '</th>' for v in rows[0]) + '</tr></thead><tbody>'
            + ''.join('<tr>' + ''.join('<td>' + cell(v) + '</td>' for v in row) + '</tr>' for row in rows[1:])
            + '</tbody></table></div>' + ('<p>本节无符合条件的记录。</p>' if len(rows) == 1 else '') + '</section>')
    return ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>' + xml(title) + '</title><style>body{font:15px/1.6 "Microsoft YaHei",sans-serif;color:#203744;margin:32px}'
        'h1,h2{color:#244c68}.table{overflow-x:auto}table{border-collapse:collapse;min-width:700px;width:100%}'
        'td,th{padding:8px;border:1px solid #ccd7dd;text-align:left;vertical-align:top;white-space:pre-wrap;overflow-wrap:anywhere}'
        'th{background:#edf3f7}section{margin:28px 0}a{color:#165080}@media print{.table{overflow:visible}table{font-size:9px}thead{display:table-header-group}}'
        '</style><body><h1>' + xml(title) + '</h1><p>报告编号：' + xml(meta['number']) + '</p>'
        + ''.join(sections) + '</body></html>').encode('utf-8')


def markdown_report(sheets, meta):
    def cell(value):
        if isinstance(value, Link):
            return f'[{value.text}]({value.url})'
        raw = re.sub(r'([\\`*_\[\]{}()#!])', lambda match: '\\' + match.group(1), escape(literal(value)))
        return raw.replace('|', '&#124;').replace('\r', '').replace('\n', '<br>')
    sections = ['# ' + escape(literal(meta.get('title', '报销与采购归属汇总报告'))), '', '报告编号：' + meta['number'], '']
    for name, rows in sheets:
        sections += ['## ' + name, '', '| ' + ' | '.join(cell(v) for v in rows[0]) + ' |',
            '| ' + ' | '.join('---' for _ in rows[0]) + ' |']
        sections += ['| ' + ' | '.join(cell(v) for v in row) + ' |' for row in rows[1:]]
        if len(rows) == 1:
            sections += ['', '本节无符合条件的记录。']
        sections += ['']
    return '\n'.join(sections).encode('utf-8')
