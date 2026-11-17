"""Trusted-source standalone stdlib verifier. No extraction, network or package code."""
import argparse
from bisect import bisect_left, bisect_right
from datetime import date, datetime
from difflib import SequenceMatcher
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import re
import unicodedata
from uuid import UUID
from zipfile import ZipFile, BadZipFile, ZIP_STORED, ZIP_DEFLATED

FORMAT = 'function-legal-document-archive/1'
HISTORY_FORMAT = 'function-legal-document-history/1'
DOCUMENT_SCHEMA = 'contract-document-versions/1'
MAX_BYTES, MAX_FILES = 256 * 1024 * 1024, 5001
HEADING = re.compile(r'^[ \t]*(?:第(?P<cn>[零〇一二三四五六七八九十百千\d０-９]+)条'
    r'|(?:Article|Clause)[ \t]+(?P<en>\d+(?:\.\d+)*)(?=[ \t:：.]|$)'
    r'|(?P<num>\d+(?:\.\d+)*)(?:[.)、．:：]|[ \t]+))', re.IGNORECASE)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return sha256(canonical(value).encode('utf-8')).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def identity(value):
    require(isinstance(value, str) and str(UUID(value)) == value, 'Invalid identity.')
    return value


def instant(value):
    require(isinstance(value, str) and datetime.fromisoformat(value.replace('Z', '+00:00')).tzinfo is not None,
            'Timestamp has no timezone.')


def text(value, minimum=1, maximum=1000):
    require(isinstance(value, str) and minimum <= len(value.strip()) <= maximum, 'Invalid human statement.')


def parse(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, 'Duplicate JSON key.')
            result[key] = value
        return result
    return json.loads(raw.decode('utf-8'), object_pairs_hook=unique,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Non-finite JSON.')))


def safe_name(name):
    require(isinstance(name, str) and name and not PurePosixPath(name).is_absolute()
            and '\\' not in name and ':' not in name
            and all(part not in {'', '.', '..'} for part in name.split('/')), 'Unsafe member name.')


def file_suffix(filename):
    extension = PurePosixPath(filename).suffix.lower()
    return extension if extension in {'.txt', '.csv', '.pdf', '.docx', '.png', '.jpg', '.jpeg', '.webp'} else '.bin'


def source(row):
    require(row['kind'] == 'contract' and type(row['version']) is int and row['version'] >= 1, 'Invalid contract row.')
    value = row['data']['source']
    require(isinstance(value, str) and 15 <= len(value) <= 100000
            and sha256(value.encode('utf-8')).hexdigest() == row['data']['source_sha256'], 'Invalid complete source.')
    return value


def fields(value):
    require(isinstance(value, dict) and all(isinstance(value.get(key), str) and value[key].strip()
            for key in ('title', 'party', 'amount', 'due', 'obligation')), 'Unconfirmed contract fields.')


RISK_FACT_SCHEMA = 'contract-final-risk-facts/1'
RISK_CHECKLIST_VERSION = 'local-clause-checks/1'
RISK_CHECKS = (
    ('payment', '付款与结算', 'medium', r'付款|结算|payment|settlement', '核对付款触发条件、发票/验收前置和逾期后果。'),
    ('late-performance', '逾期与违约责任', 'high', r'违约金|违约责任|逾期|滞纳|penalty|liquidated', '核对触发条件、计算基数、上限和双方责任是否对称。'),
    ('termination', '解除与终止', 'high', r'解除|终止|termination|terminate', '核对通知方式、期限、解除条件及终止后的结算和资料返还。'),
    ('renewal', '续期与自动续约', 'medium', r'自动续期|自动续约|续租|续签|renewal|renew', '核对续期触发、提前通知期限和不续约流程。'),
    ('confidentiality', '保密义务', 'medium', r'保密|保密义务|confidential|non-disclosure', '核对保密范围、例外、期限和违约处理。'),
    ('personal-data', '个人信息与数据', 'high', r'个人信息|敏感个人信息|数据处理|隐私|personal data|privacy', '核对处理目的、权限、保存期限、跨境和安全责任。'),
    ('liability', '赔偿与责任限制', 'high', r'赔偿|赔付|责任限制|责任上限|indemn|liability', '核对责任范围、上限、例外和索赔程序。'),
    ('dispute', '争议解决', 'high', r'争议|仲裁|诉讼|管辖|dispute|arbitration|jurisdiction', '核对适用法律、管辖/仲裁机构、地点和语言。'),
    ('intellectual-property', '知识产权', 'medium', r'知识产权|著作权|专利|商标|许可|intellectual property|copyright', '核对成果归属、许可范围、交付物和第三方权利。'),
    ('acceptance-audit', '验收与审计', 'medium', r'验收|审计|检查|audit|acceptance', '核对验收标准、期限、拒收/整改机制和审计边界。'),
)


SEMANTIC_SCHEMA = 'contract-semantic-review/1'


def semantic_source_token(data):
    document = data.get('source_document')
    return digest({'source_sha256': data['source_sha256'], 'fields': data.get('fields'),
        'review': data.get('review'), 'source_document':
        {key: document[key] for key in ('filename', 'size', 'sha256', 'text_sha256')} if document else None})


def semantic_findings(value, decision):
    """Validate model annotations against exact source; never infer an action."""
    require(type(decision) is dict and set(decision) == {'findings'}, 'Invalid semantic review fields.')
    rows = decision['findings']
    require(type(rows) is list and len(rows) <= 8, 'Too many semantic findings.')
    lines, result, seen = value.split('\n'), [], set()
    categories = {row[0] for row in RISK_CHECKS}
    for row in rows:
        require(type(row) is dict and set(row) == {'category', 'quote', 'line', 'issue', 'suggestion'},
                'Unknown semantic finding fields.')
        require(type(row['category']) is str and row['category'] in categories, 'Unknown review category.')
        require(type(row['line']) is int and 1 <= row['line'] <= len(lines), 'Invalid evidence line.')
        for key, low, high in (('quote', 2, 500), ('issue', 2, 240), ('suggestion', 2, 300)):
            text(row[key], low, high)
            require(row[key] == row[key].strip() and not any(ord(c) < 32 for c in row[key]),
                    'Invalid semantic text.')
        require(lines[row['line']-1].count(row['quote']) == 1, 'Missing or ambiguous original quote.')
        fingerprint = digest(row)
        require(fingerprint not in seen, 'Duplicate semantic finding.')
        seen.add(fingerprint); result.append(dict(row))
    return result


def semantic_snapshot(row):
    """Current accepted input, or an explicit owner's current-source dismissal."""
    data = row['data']
    if 'semantic_review' not in data:
        return None
    item = data['semantic_review']
    keys = {'schema', 'id', 'contract_id', 'source_sha256', 'source_token', 'model', 'state',
            'requested', 'completed_at', 'request_hash', 'findings', 'failure', 'dismissal'}
    require(type(item) is dict and set(item) == keys and item['schema'] == SEMANTIC_SCHEMA,
            'Semantic review is incomplete.')
    identity(item['id']); require(item['contract_id'] == row['id'], 'Review belongs to another contract.')
    require(all(type(item[key]) is str and re.fullmatch('[a-f0-9]{64}', item[key])
                for key in ('source_sha256', 'source_token')), 'Invalid semantic source reference.')
    require(type(item['model']) is str and re.fullmatch('[A-Za-z0-9][A-Za-z0-9._/:-]{0,199}', item['model']),
            'Invalid model identity.')
    requested = item['requested']
    require(type(requested) is dict and set(requested) == {'by', 'at'}, 'Missing review requester.')
    text(requested['by']); instant(requested['at'])
    require(item['state'] in {'ready', 'dismissed'}, 'Model review is unfinished; resolve it before finalizing.')
    if item['request_hash'] is not None:
        require(type(item['request_hash']) is str and re.fullmatch('[a-f0-9]{64}', item['request_hash']),
                'Invalid audited model request reference.')
    if item['completed_at'] is not None:
        instant(item['completed_at'])
    token = semantic_source_token(data)
    if item['state'] == 'ready':
        require(item['source_sha256'] == data['source_sha256'] and item['source_token'] == token,
                'Model review source or confirmed fields changed.')
        require(item['request_hash'] is not None and item['completed_at'] is not None
                and item['failure'] is None and item['dismissal'] is None, 'Model result is not complete.')
        findings = semantic_findings(data['source'], {'findings': item['findings']})
        return {**item, 'findings': findings}
    dismissal = item['dismissal']
    require(type(dismissal) is dict and set(dismissal) == {'by', 'at', 'note', 'source_token'}
            and dismissal['source_token'] == token, 'Manual takeover has not been confirmed for this source.')
    text(dismissal['by']); instant(dismissal['at']); text(dismissal['note'], 2, 500)
    # Dismissed old model text is retained in domain history, not promoted to
    # evidence for a different current source.
    return {key: item[key] for key in keys - {'findings', 'failure'}}


def semantic_checks(value, snapshot):
    if not snapshot or snapshot['state'] != 'ready':
        return []
    lines = value.split('\n'); starts = []; offset = 0
    for line in lines:
        starts.append(offset); offset += len(line)+1
    categories = {item[0]: item for item in RISK_CHECKS}
    result = []
    for finding in snapshot['findings']:
        category = categories[finding['category']]
        start = starts[finding['line']-1]+lines[finding['line']-1].index(finding['quote'])
        result.append({'id': 'model-'+digest([snapshot['id'], finding])[:24],
            'label': category[1]+'（模型意见）', 'severity': category[2], 'status': 'candidate',
            'evidence': [{'quote': finding['quote'], 'line': finding['line'], 'start': start,
                          'end': start+len(finding['quote'])}],
            'question': finding['issue']+' 建议：'+finding['suggestion'],
            'note': '模型意见需对照完整条款人工处理，不是法律结论或办理授权。'})
    return result


def risk_checklist(value, source_digest, *, context=None):
    """Reconstruct the deployed checklist from complete source using only stdlib.

    The online finalization and trusted offline consumer share this computation.
    A future checklist version must update this trusted-source contract explicitly;
    a package cannot provide its own checklist or substitute guessed excerpts.
    """
    require(isinstance(value, str) and 15 <= len(value) <= 100000
        and sha256(value.encode('utf-8')).hexdigest() == source_digest, 'Invalid complete risk-review source.')
    checks, newlines = [], [match.start() for match in re.finditer('\n', value)]
    for check_id, label, severity, expression, question in RISK_CHECKS:
        matches, seen_lines = [], set()
        for match in re.finditer(expression, value, flags=re.IGNORECASE):
            start, end = match.span()
            line = bisect_left(newlines, start) + 1
            if line in seen_lines:
                continue
            seen_lines.add(line)
            line_start = newlines[line - 2] + 1 if line > 1 else 0
            line_end = newlines[line - 1] if line <= len(newlines) else len(value)
            quote_start, quote_end = max(line_start, start - 48), min(line_end, end + 64)
            quote = value[quote_start:quote_end].replace('\r', '').strip()
            if quote_start > line_start:
                quote = '…' + quote
            if quote_end < line_end:
                quote += '…'
            matches.append({'quote': quote, 'line': line, 'start': start, 'end': end})
            if len(matches) == 5:
                break
        checks.append({'id': check_id, 'label': label, 'severity': severity,
            'status': 'candidate' if matches else 'not-found', 'evidence': matches,
            'question': question,
            'note': '文本命中仅代表待核对线索，不是法律结论；请打开原件阅读完整条款。'})
    semantic = semantic_snapshot(context) if context is not None else None
    checks.extend(semantic_checks(value, semantic))
    result = {'schema': 'contract-risk-review/1', 'checklist_version': RISK_CHECKLIST_VERSION,
        'source_sha256': source_digest, 'checks': checks,
        'candidate_count': sum(item['status'] == 'candidate' for item in checks),
        'message': '已生成本地审阅线索。未命中不代表不存在风险，命中也不代表条款有问题。',
        'data_boundary': '仅扫描本地已保存合同正文；不调用模型、不发送云端、不修改合同字段。'}
    if semantic is not None:
        result.update(checklist_version='local-and-semantic-clause-checks/1', semantic_review=semantic,
            message='请逐项处理本地线索和模型意见；没有意见不代表没有风险。',
            data_boundary='本页面读取已保存的本地线索与经授权生成的模型意见，不会再次调用模型。')
    return result


def risk_review_facts(value, source_digest, stored, *, present, context=None):
    expected = risk_checklist(value, source_digest, context=context)
    common = {'schema': RISK_FACT_SCHEMA, 'checklist_version': expected['checklist_version'],
        'source_sha256': source_digest, 'candidate_count': expected['candidate_count'],
        'checks_fingerprint': digest(expected['checks'])}
    if not present:
        require(expected['candidate_count'] == 0 and 'semantic_review' not in expected,
                'Risk-review candidates or a model result have not been handled.')
        # This is not an invented standalone review. Its human actor, statement
        # and full_document_checked=True are supplied by the finalization event.
        return {**common, 'method': 'complete-document-check-zero-candidates',
                'decisions': [], 'reviewed': None, 'review_fingerprint': None}
    require(isinstance(stored, dict) and set(stored) == set(expected) | {'decisions', 'reviewed', 'status'},
        'Incomplete or unknown stored risk review.')
    require(digest({key: stored[key] for key in expected}) == digest(expected),
        'Risk checklist version, complete source or candidate evidence differs.')
    candidates = {item['id'] for item in expected['checks'] if item['status'] == 'candidate'}
    decisions = stored['decisions']
    require(isinstance(decisions, list) and len(decisions) == len(candidates), 'Risk candidates are not completely handled.')
    selected = set()
    for decision in decisions:
        require(isinstance(decision, dict) and set(decision) == {'check_id', 'disposition', 'note'}, 'Invalid risk decision.')
        identifier = decision['check_id']
        require(isinstance(identifier, str) and identifier in candidates and identifier not in selected,
                'Unknown or duplicate risk decision.')
        require(decision['disposition'] in {'accepted', 'rejected'}, 'Risk review still has deferred candidates.')
        text(decision['note'], 2, 500)
        selected.add(identifier)
    require(selected == candidates and stored['status'] == 'reviewed', 'Risk review has not been completed.')
    reviewed = stored['reviewed']
    require(isinstance(reviewed, dict) and set(reviewed) == {'by', 'at', 'note'}, 'Human risk-review record missing.')
    text(reviewed['by']); instant(reviewed['at']); text(reviewed['note'], 2, 500)
    return {**common, 'method': 'human-checklist-reviewed', 'decisions': decisions,
        'reviewed': reviewed, 'review_fingerprint': digest(stored)}


def number(value):
    value = unicodedata.normalize('NFKC', value)
    if re.fullmatch(r'\d+(?:\.\d+)*', value):
        parts = value.split('.')
        return '.'.join(str(int(item)) for item in parts) if len(parts) <= 4 and all(int(item) <= 9999 for item in parts) else None
    digits = dict(zip('零〇一二三四五六七八九', (0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9)))
    units, total, pending, last = {'十': 10, '百': 100, '千': 1000}, 0, None, 10000
    for character in value:
        if character in digits:
            if pending not in (None, 0):
                return None
            pending = digits[character]
        elif character in units:
            unit = units[character]
            if unit >= last:
                return None
            total += (pending if pending is not None else 1) * unit
            pending, last = None, unit
        else:
            return None
    return str(total + (pending or 0)) if value else None


def line_offsets(value):
    lines, starts, offset = value.splitlines(keepends=True), [], 0
    for line in lines:
        starts.append(offset)
        offset += len(line)
    return lines, starts


def sections(value):
    lines, starts = line_offsets(value)
    headings = []
    for line, offset in zip(lines, starts):
        match = HEADING.match(line.rstrip('\r\n'))
        if match:
            key = number(next(group for group in match.groups() if group is not None))
            if key is None:
                return None
            headings.append(('article:' + key, offset, line.strip()))
    if not headings or len({item[0] for item in headings}) != len(headings):
        return None
    if headings[0][1]:
        headings.insert(0, ('preamble', 0, '前言'))
    return [{'key': key, 'start': start, 'end': headings[index + 1][1] if index + 1 < len(headings) else len(value), 'label': label}
            for index, (key, start, label) in enumerate(headings)]


def location(value, start, end):
    if start == end:
        return None
    _, starts = line_offsets(value)
    excerpt = value[start:end]
    require(len(excerpt) <= 2000, 'Incomplete clause excerpt cannot establish finalization.')
    return {'char_start': start, 'char_end': end, 'line_start': bisect_right(starts, start),
            'line_end': bisect_right(starts, end - 1), 'sha256': sha256(excerpt.encode('utf-8')).hexdigest(),
            'excerpt': excerpt, 'truncated': False}


def comparison(previous, current):
    old_source, new_source = source(previous), source(current)
    old_lines, new_lines = old_source.splitlines(), new_source.splitlines()
    require(max(len(old_lines), len(new_lines)) <= 2000, 'Incomplete line comparison.')
    hunks = []
    for tag, a, b, c, d in SequenceMatcher(None, old_lines, new_lines, autojunk=True).get_opcodes():
        if tag == 'equal':
            continue
        before, after = old_lines[a:b], new_lines[c:d]
        require(len(hunks) < 80 and max(len(before), len(after)) <= 16
                and all(len(line.replace('\r', '')) <= 360 for line in [*before, *after]), 'Clipped line comparison.')
        hunks.append({'kind': 'added' if tag == 'insert' else 'removed' if tag == 'delete' else 'changed',
            'old_start': a + 1, 'old_count': b - a, 'new_start': c + 1, 'new_count': d - c,
            'old_lines': [line.replace('\r', '') for line in before], 'new_lines': [line.replace('\r', '') for line in after],
            'old_omitted': 0, 'new_omitted': 0})
    line_fingerprint = digest({'schema': 'contract-revision-diff/1',
        'previous': {'id': previous['id'], 'source_sha256': previous['data']['source_sha256']},
        'current': {'id': current['id'], 'source_sha256': current['data']['source_sha256']},
        'hunks': hunks, 'truncated': False})
    old, new = sections(old_source), sections(new_source)
    mode = 'numbered_clauses' if old is not None and new is not None else 'source_fragments'
    changes = []
    if mode == 'numbered_clauses':
        before_map, after_map = {item['key']: item for item in old}, {item['key']: item for item in new}
        common = set(before_map) & set(after_map)
        old_order, new_order = [item['key'] for item in old if item['key'] in common], [item['key'] for item in new if item['key'] in common]
        stable = set()
        for tag, a, b, _, _ in SequenceMatcher(None, old_order, new_order, autojunk=False).get_opcodes():
            if tag == 'equal':
                stable.update(old_order[a:b])
        for key in [item['key'] for item in new] + [item['key'] for item in old if item['key'] not in after_map]:
            before, after = before_map.get(key), after_map.get(key)
            moved = key in common and key not in stable
            changed = bool(before and after and old_source[before['start']:before['end']] != new_source[after['start']:after['end']])
            if before and after and not changed and not moved:
                continue
            changes.append({'kind': 'added' if before is None else 'removed' if after is None else 'changed' if changed else 'moved',
                'moved': moved, 'key': key, 'label': (after or before)['label'],
                'previous': location(old_source, before['start'], before['end']) if before else None,
                'current': location(new_source, after['start'], after['end']) if after else None})
    else:
        old_values, old_starts = line_offsets(old_source)
        new_values, new_starts = line_offsets(new_source)
        old_starts.append(len(old_source)); new_starts.append(len(new_source))
        for tag, a, b, c, d in SequenceMatcher(None, old_values, new_values, autojunk=False).get_opcodes():
            if tag != 'equal':
                changes.append({'kind': 'added' if tag == 'insert' else 'removed' if tag == 'delete' else 'changed',
                    'moved': False, 'key': None, 'label': '正文变更 ' + str(len(changes) + 1),
                    'previous': location(old_source, old_starts[a], old_starts[b]),
                    'current': location(new_source, new_starts[c], new_starts[d])})
    require(len(changes) <= 100, 'Incomplete clause comparison.')
    context = {'schema': 'contract-clause-comparison/1', 'previous_id': previous['id'], 'current_id': current['id'],
        'previous_source_sha256': previous['data']['source_sha256'], 'current_source_sha256': current['data']['source_sha256']}
    for change in changes:
        change['id'] = digest({**context, 'mode': mode, 'change': change})
    return line_fingerprint, digest({**context, 'mode': mode, 'changes': [item['id'] for item in changes]}), changes


def facts(row, records, snapshots, *, include_risk=True):
    data = row['data']
    source(row); fields(data.get('fields'))
    review = data.get('review')
    require(isinstance(review, dict) and review.get('method') == 'human-confirmed'
            and review.get('source_sha256') == data['source_sha256'], 'Current fields not human-confirmed.')
    previous, revision = None, None
    if data.get('previous_id'):
        prior = records[data['previous_id']]
        line_fp, clause_fp, changes = comparison(prior, row)
        opinions = data.get('clause_revision_review') or {}
        require(opinions.get('schema') == 'contract-clause-comparison/1'
            and opinions.get('comparison_fingerprint') == clause_fp
            and opinions.get('previous_source_sha256') == prior['data']['source_sha256']
            and opinions.get('current_source_sha256') == data['source_sha256'], 'Unrelated clause opinions.')
        decisions, accepted = opinions.get('decisions') or {}, {}
        for change in changes:
            opinion = decisions.get(change['id'])
            require(isinstance(opinion, dict) and opinion.get('disposition') == 'accepted', 'Unaccepted complete-source change.')
            text(opinion.get('note'), 2, 500); text(opinion.get('by')); instant(opinion.get('at'))
            history = opinion.get('history')
            require(isinstance(history, list) and history and history[-1] == {key: value for key, value in opinion.items() if key != 'history'}, 'Opinion history differs.')
            accepted[change['id']] = opinion
        overall = data.get('revision_review') or {}
        require(overall.get('comparison_fingerprint') == line_fp
            and overall.get('clause_decision_fingerprint') == digest(accepted) and overall.get('status') == 'reviewed'
            and (overall.get('reviewed') or {}).get('disposition') == 'accepted', 'Overall acceptance is stale or incomplete.')
        text(overall['reviewed'].get('by')); instant(overall['reviewed'].get('at'))
        previous = {'id': prior['id'], 'source_sha256': prior['data']['source_sha256']}
        revision = {'comparison_fingerprint': line_fp, 'clause_comparison_fingerprint': clause_fp,
            'decision_fingerprint': digest(accepted), 'clause_review': opinions, 'overall_review': overall}
    base = data.get('base_contract_id')
    if any(key in data for key in ('base_contract_id', 'base_contract_snapshot', 'base_contract_history')):
        identity(base)
        saved = data.get('base_contract_snapshot')
        require(isinstance(saved, dict), 'Missing original-contract snapshot.')
        parent = snapshots.get((base, saved['version']))
        require(parent is not None, 'Original-contract version proof missing.')
        require(saved == {'schema': 'contract-base-reference/1', 'id': base, 'version': parent['version'],
            'status': parent['data']['status'], 'source_sha256': parent['data']['source_sha256'], 'fields': parent['data']['fields']}, 'Original-contract snapshot differs.')
        fields(parent['data']['fields']); source(parent)
        require(isinstance(data.get('base_contract_history', []), list), 'Original-contract history missing.')
    doc = data.get('source_document')
    result = {'contract_id': row['id'], 'source_sha256': data['source_sha256'], 'fields': data['fields'], 'review': review,
        'source_document': {key: doc[key] for key in ('filename', 'size', 'sha256', 'text_sha256')} if doc else None,
        'previous': previous, 'revision': revision, 'base_contract_id': base,
        'base_contract_snapshot': data.get('base_contract_snapshot'), 'base_contract_history': data.get('base_contract_history')}
    if include_risk:
        result['risk_review'] = risk_review_facts(data['source'], data['source_sha256'],
            data.get('risk_review'), present='risk_review' in data, context=row)
    return result


def original_metadata(value):
    return {key: value[key] for key in ('id', 'owner_id', 'sha256', 'size', 'filename')}


def signing_snapshot(row, entry, originals):
    data = row['data']
    selected = entry['evidence']
    require(isinstance(selected, list) and selected and len(set(selected)) == len(selected), 'Invalid signing original selection.')
    metadata = [original_metadata(originals[(row['id'], ref)]) for ref in selected]
    return {'contract_id': row['id'], 'source_sha256': data['source_sha256'], 'fields': data['fields'], 'review': data['review'],
        'document_sha256': (data.get('source_document') or {}).get('sha256'), 'signed_on': entry['signed_on'],
        'method': entry['method'], 'our_signer': entry['our_signer'], 'counterparty_signer': entry['counterparty_signer'],
        'evidence': metadata, 'seal_id': entry.get('seal_id'), 'seal_check': entry.get('seal_check')}


def command_for(proof, version, action, body, actor, row):
    matches = []
    for item in proof['commands']:
        cached = item['result']
        if cached['version'] != version:
            continue
        request = {'version': version - 1, 'key': item['key'], **body}
        expected = digest([row['id'], version - 1, action, [request, actor]])
        if item['fingerprint'] == expected:
            matches.append(cached)
    require(matches and all(value == matches[0] for value in matches), 'Operation cache does not prove this human action.')
    return matches[0]


def signed_binding(row, final, entry, originals, proof):
    signature = row['data'].get('execution')
    require(isinstance(signature, dict) and signature.get('action') == 'sign', 'No selected signing fact.')
    marker = signature.get('event_id') or signature.get('at')
    require(marker == entry['signing_event_id'] and signature == row['data']['execution_history'][-1], 'Signing event is not current.')
    require(signature['method'] in {'paper', 'electronic'}, 'Invalid recorded signing method.')
    date.fromisoformat(signature['signed_on'])
    text(signature.get('our_signer'), 2, 120); text(signature.get('counterparty_signer'), 2, 120)
    text(signature.get('actor')); instant(signature.get('at'))
    signature_fingerprint = digest(signing_snapshot(row, signature, originals))
    require(signature_fingerprint == signature['fingerprint'], 'Signing source and originals differ.')
    sign_events = [event for event in proof['events'] if event['object_id'] == row['id'] and event['action'] == 'contract.sign']
    found = False
    for event in sign_events:
        body = {'confirmed': True, **{key: signature[key] for key in ('signed_on', 'method', 'our_signer', 'counterparty_signer', 'evidence', 'note')}, 'seal_id': signature.get('seal_id')}
        try:
            saved = command_for(proof, event['version'], 'contract.sign', body, signature['actor'], row)
        except ValueError:
            continue
        if saved['data'].get('execution') == signature:
            found = True
    require(found, 'Selected signing event has no retained commit proof.')
    selected = entry['signed_originals']
    require(selected and len(set(selected)) == len(selected) and set(selected) <= set(signature['evidence']), 'Unselected signed file.')
    metadata = [original_metadata(originals[(row['id'], ref)]) for ref in selected]
    forbidden = {row['data']['source_sha256'], (row['data'].get('source_document') or {}).get('sha256')}
    require(all(item['owner_id'] == row['id'] and item['sha256'] not in forbidden for item in metadata), 'Unsigned source or foreign file masquerades as signed.')
    return {'contract_id': row['id'], 'finalization_id': final['id'], 'finalization_fingerprint': final['fingerprint'],
        'signing_event_id': marker, 'signing_fingerprint': signature_fingerprint, 'originals': metadata}


def ledger(row, records, snapshots, originals, proof):
    value = row['data'].get('document_versions')
    if value is None and 'document_versions' not in row['data']:
        return None, None
    require(isinstance(value, dict) and set(value) == {'schema', 'finalization', 'signed', 'history'}
        and value['schema'] == DOCUMENT_SCHEMA and isinstance(value['history'], list) and len(value['history']) <= 1000, 'Invalid document history.')
    final, signed, previous_hash, previous_version, identifiers = None, None, None, 0, set()
    actions = {'finalize': 'legal.document_finalized', 'withdraw_final': 'legal.document_final_withdrawn', 'confirm_signed': 'legal.document_signed_confirmed'}
    owner_events = {event['version']: event for event in proof['events'] if event['object_id'] == row['id']}
    for index, entry in enumerate(value['history']):
        identity(entry['id']); require(entry['id'] not in identifiers, 'Duplicate document operation.')
        identifiers.add(entry['id'])
        version = entry['record_version']
        require(type(version) is int and previous_version < version <= row['version'], 'Reordered document operations.')
        require(entry['previous_hash'] == previous_hash and entry['entry_hash'] == digest({key: item for key, item in entry.items() if key != 'entry_hash'}), 'Document operation hash differs.')
        text(entry.get('actor')); text(entry.get('note'), 2, 500); instant(entry.get('at'))
        action = entry['action']; require(action in actions and owner_events[version]['action'] == actions[action], 'Document action has no matching audit.')
        body = {'confirmed': True, 'note': entry['note']}
        if action == 'finalize':
            require(entry.get('full_document_checked') is True, 'Complete document was not confirmed.')
            body.update(full_document_checked=True, source_sha256=entry['source_sha256'], review_fingerprint=entry['fingerprint'])
        elif action == 'confirm_signed':
            require(entry.get('pages_checked') is True and final and entry['finalization_id'] == final['id'], 'No explicit final-to-signed confirmation.')
            body.update(pages_checked=True, finalization_id=entry['finalization_id'], signing_event_id=entry['signing_event_id'], signed_originals=entry['signed_originals'])
        else:
            require(final and entry['previous_finalization_id'] == final['id'], 'Withdrawal targets another finalization.')
        snapshot = command_for(proof, version, actions[action], body, entry['actor'], row)
        require(snapshot['data']['document_versions']['history'] == value['history'][:index + 1], 'Retained command history differs from document history.')
        if action == 'finalize':
            # Legacy operations remain readable as historical operations, never
            # silently promoted to current risk-aware finalization. The current
            # check at the end always reconstructs the new complete facts.
            expected = facts(snapshot, records, snapshots, include_risk='risk_review' in entry['facts'])
            require(entry['facts'] == expected and entry['fingerprint'] == digest(expected)
                and entry['source_sha256'] == expected['source_sha256'], 'Finalization content differs from its committed complete document.')
            final = entry
        elif action == 'confirm_signed':
            expected = signed_binding(snapshot, final, entry, originals, proof)
            require(entry['binding'] == expected and entry['fingerprint'] == digest(expected), 'Signed correspondence differs from retained signature proof.')
            signed = entry
        else:
            final = None
        previous_version, previous_hash = version, entry['entry_hash']
    require(value['finalization'] == final and value['signed'] == signed, 'Document pointers do not reconstruct from history.')
    return final, signed


def verify_bytes(raw, *, historical=False):
    try:
        return _verify(raw, historical=historical)
    except (KeyError, TypeError, AttributeError, IndexError, UnicodeError, BadZipFile, OSError, RuntimeError, RecursionError) as error:
        raise ValueError('Malformed or incomplete document materials.') from error


def _verify(raw, *, historical=False):
    require(isinstance(raw, bytes) and len(raw) <= MAX_BYTES, 'Archive exceeds limit.')
    with ZipFile(BytesIO(raw)) as package:
        entries = package.infolist()
        require(0 < len(entries) <= MAX_FILES and len({item.filename for item in entries}) == len(entries)
                and sum(item.file_size for item in entries) <= MAX_BYTES, 'Duplicate members or oversized archive.')
        files = {}
        for item in entries:
            safe_name(item.filename)
            require(not item.is_dir() and not item.flag_bits & 1 and item.compress_type in {ZIP_STORED, ZIP_DEFLATED}
                    and (item.external_attr >> 16) & 0o170000 != 0o120000, 'Linked or encrypted member.')
            files[item.filename] = package.read(item)
    manifest = parse(files['manifest.json'])
    require(type(historical) is bool, 'Historical scope must be explicit.')
    require(manifest['format'] == (HISTORY_FORMAT if historical else FORMAT) and manifest['domain'] == 'legal' and manifest['mode'] in {'production', 'synthetic-only'}, 'Wrong archive type.')
    require(manifest['document_current_at_export'] is (not historical) and all(manifest[key] is False for key in
        ('fulfillment_closed_verified', 'professional_approval_verified', 'source_authenticity_verified')), 'Unsupported assurance claim.')
    require(set(files) == {'manifest.json', *manifest['files']}, 'Unlisted member.')
    for name, metadata in manifest['files'].items():
        require(type(metadata['size']) is int and len(files[name]) == metadata['size']
                and sha256(files[name]).hexdigest() == metadata['sha256'], 'Member byte integrity differs.')
    records, proofs, snapshots, originals, expected_files = {}, {}, {}, {}, {'manifest.json', 'README.md', 'Verify-Contract-Documents.py'}
    sources = manifest['sources']
    require(isinstance(sources, list) and 1 <= len(sources) <= 500, 'Invalid selected contract scope.')
    primary_id = identity(manifest['contract']['id'])
    for selected in sources:
        identifier = identity(selected['id'])
        require(identifier not in records and selected['domain'] == 'legal' and selected['kind'] == 'contract', 'Duplicate or foreign contract scope.')
        require(selected['relationship'] == (('selected-historical-contract' if historical else 'selected-current-contract')
                if identifier == primary_id else 'direct-retained-previous-or-base'), 'Contract relationship differs.')
        prefix = 'contracts/' + identifier + '/'
        row = parse(files[prefix + 'record.json'])
        require(row['id'] == identifier and row['version'] == selected['version'], 'Contract identity differs.')
        value = source(row)
        require(files[prefix + 'source.txt'] == value.encode('utf-8'), 'Complete source differs.')
        expected_files.update(prefix + item for item in ('record.json', 'source.txt', 'originals.json', 'proof.json'))
        doc = row['data'].get('source_document')
        if doc:
            name = prefix + 'source-original' + file_suffix(doc['filename'])
            require(type(doc['size']) is int and len(files[name]) == doc['size'] and sha256(files[name]).hexdigest() == doc['sha256']
                and doc['text_sha256'] == row['data']['source_sha256'], 'Source file differs from complete extracted text binding.')
            expected_files.add(name)
        metadata = parse(files[prefix + 'originals.json'])
        require(metadata['owner_id'] == identifier and isinstance(metadata['originals'], list), 'Original metadata owner differs.')
        for item in metadata['originals']:
            ref, meta = identity(item['id']), item['metadata']
            require((identifier, ref) not in originals and item['kind'] == 'contract_original' and item['version'] == 1
                    and meta['id'] == ref and meta['owner_id'] == identifier and ref in row['data']['originals'], 'Foreign or duplicate original.')
            name = prefix + 'originals/' + ref + file_suffix(meta['filename'])
            require(type(meta['size']) is int and meta['size'] > 0 and len(files[name]) == meta['size']
                    and sha256(files[name]).hexdigest() == meta['sha256'], 'Signed original bytes differ.')
            expected_files.add(name); originals[(identifier, ref)] = meta
        proof = parse(files[prefix + 'proof.json'])
        objects = [identifier, *[item['id'] for item in metadata['originals']]]
        require(proof['scope'] == 'selected-object-events-not-complete-global-chain' and proof['objects'] == objects, 'Audit object scope differs.')
        versions, last_seq, last_event, keys = {}, 0, None, set()
        for event in proof['events']:
            require(set(event) == {'seq', 'object_id', 'action', 'version', 'at', 'previous', 'digest'}
                and event['object_id'] in objects and type(event['seq']) is int and event['seq'] > last_seq
                and type(event['version']) is int and event['version'] == versions.get(event['object_id'], 0) + 1, 'Incomplete or reordered selected audit.')
            instant(event['at'])
            require(re.fullmatch('[a-f0-9]{64}', event['previous']) and event['digest'] == digest(['legal', event['object_id'], event['action'], event['version'], event['at'], event['previous']]), 'Selected audit digest differs.')
            if last_event and event['seq'] == last_seq + 1:
                require(event['previous'] == last_event['digest'], 'Adjacent audit chain differs.')
            if event['version'] == 1:
                require(event['action'] == 'created', 'Object creation audit missing.')
            versions[event['object_id']] = event['version']; last_seq, last_event = event['seq'], event
        require(versions == {identifier: row['version'], **{ref: 1 for ref in objects[1:]}}, 'Selected audit final versions differ.')
        for command in proof['commands']:
            require(set(command) == {'key', 'fingerprint', 'result'} and isinstance(command['key'], str)
                and 8 <= len(command['key']) <= 128 and command['key'] not in keys
                and re.fullmatch('[a-f0-9]{64}', command['fingerprint']), 'Invalid operation cache.')
            cached = command['result']; keys.add(command['key'])
            require(cached['id'] == identifier and cached['kind'] == 'contract' and type(cached['version']) is int
                and 1 <= cached['version'] <= row['version'], 'Foreign operation result.')
            source(cached)
            coordinate = (identifier, cached['version'])
            require(coordinate not in snapshots or snapshots[coordinate] == cached, 'Contradictory cached version.')
            snapshots[coordinate] = cached
        records[identifier], proofs[identifier] = row, proof
        snapshots.setdefault((identifier, row['version']), row)
    require(set(files) == expected_files, 'Unexpected member outside selected chain.')
    require(primary_id in records, 'Selected primary contract missing.')
    edges = {identifier: [ref for ref in (row['data'].get('previous_id'), row['data'].get('base_contract_id')) if ref]
             for identifier, row in records.items()}
    visited = set()
    def visit(identifier, active):
        require(identifier in records and identifier not in active, 'Broken or cyclic contract relationship.')
        if identifier in visited:
            return
        for ref in edges[identifier]:
            visit(ref, active | {identifier})
        visited.add(identifier)
    visit(primary_id, set())
    require(visited == set(records), 'Unrelated contract was included.')
    for identifier, row in records.items():
        ledger(row, records, snapshots, originals, proofs[identifier])
    primary = records[primary_id]
    require(manifest['contract'] == {'id': primary_id, 'version': primary['version'], 'status': primary['data']['status']}
        and primary['data']['status'] in ({'active', 'completed', 'archived', 'superseded'} if historical else {'active', 'completed', 'archived'}), 'Primary contract is not current or retained history.')
    final, signed = ledger(primary, records, snapshots, originals, proofs[primary_id])
    if not historical:
        require(final and signed and final['fingerprint'] == digest(facts(primary, records, snapshots))
            and signed['finalization_id'] == final['id']
            and signed['fingerprint'] == digest(signed_binding(primary, final, signed, originals, proofs[primary_id])), 'Current document correspondence is stale.')
    return {'contract_id': primary_id, 'contract_records': len(records), 'document_operations': len((primary['data'].get('document_versions') or {}).get('history', [])),
            'direct_originals': len(originals), 'fulfillment_closed_verified': False, 'source_authenticity_verified': False}


def main():
    parser = argparse.ArgumentParser(description='Read-only selected contract document materials check; not signature authentication.')
    parser.add_argument('archive')
    arguments = parser.parse_args()
    try:
        selected = Path(arguments.archive)
        require(selected.is_file() and not selected.is_symlink() and selected.stat().st_size <= MAX_BYTES, 'Invalid archive input.')
        result = verify_bytes(selected.read_bytes())
    except (ValueError, OSError) as error:
        print('FAIL: ' + str(error))
        return 2
    print('PASS: ' + json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
