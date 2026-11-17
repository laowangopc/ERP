"""Conservative, labeled CNY amount evidence. Never sum items or infer tax.

OCR remains untrusted: these observations are proposals, not proof of a real
invoice. Source ambiguity invalidates the bundle; independent human review
remains available and must explicitly acknowledge conflicts.
"""
from dataclasses import dataclass
from decimal import Decimal
import json
import re

MONEY_FIELDS = ('subtotal_fen', 'tax_fen', 'total_fen')
LABELS = dict(zip(MONEY_FIELDS, ('未税金额', '税额', '总金额')))
MAX_FEN = 9_999_999_999_999
NUMBER = r'(?:0|[1-9][0-9]{0,10}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,3})(?:\.[0-9]{1,2})?'
MONEY = rf'(?:[¥￥]\s*)?({NUMBER})\s*(?:元)?'
PAIR = re.compile(rf'^合\s*计\s*[:：]?\s*{MONEY}\s+{MONEY}$')
SMALL = re.compile(rf'^价税合计\s*(?:\(大写\)\s*(.*?)\s*)?\(小写\)\s*[:：]?\s*{MONEY}$')
DIRECT = re.compile(rf'^(价税合计|总金额|未税金额|税额)\s*(?:\(元\))?\s*[:：]\s*{MONEY}$')
ANCHOR = re.compile(r'^(?:价税合计|总金额|未税金额|税额|合\s*计)(?:\s|[:：(]|$)')
UPPER = '零壹贰叁肆伍陆柒捌玖'
TABLE_HEADER = re.compile(r'^金额\s+税率(?:/征收率)?\s+税额$')
ITEM_COLUMN_HEADER = re.compile(r'^(?:未税金额|税额)(?:\(元\))?$')
TABLE_ROW = re.compile(rf'^{MONEY}\s+(?:0|[1-9][0-9]?)(?:\.[0-9]{{1,2}})?%\s+{MONEY}$')


def _fen(value):
    amount = int(Decimal(value.replace(',', '')) * 100)
    return amount if 0 <= amount <= MAX_FEN else None


def _upper_fen(value):
    value = value.replace('圆', '元').replace('圓', '元').replace('正', '整')
    match = re.fullmatch(r'([零壹贰叁肆伍陆柒捌玖拾佰仟万亿]+)元(.*)', value)
    if not match:
        return None
    total = section = 0
    digit = None
    last_small, last_big = 10000, 10**16
    for char in match[1]:
        if char in UPPER:
            current = UPPER.index(char)
            if digit is not None and (digit != 0 or current == 0):
                return None
            digit = current
        elif char in '拾佰仟':
            unit = {'拾':10, '佰':100, '仟':1000}[char]
            if unit >= last_small or digit in (None, 0):
                return None
            section += digit * unit
            digit, last_small = None, unit
        else:
            unit = {'万':10000, '亿':100000000}[char]
            section += digit or 0
            if unit >= last_big or section == 0:
                return None
            total += section * unit
            section, digit, last_small, last_big = 0, None, 10000, unit
    total += section + (digit or 0)
    fraction = match[2]
    if fraction == '整':
        minor = 0
    else:
        parts = re.fullmatch(r'零?(?:([壹贰叁肆伍陆柒捌玖])角)?零?(?:([壹贰叁肆伍陆柒捌玖])分)?(?:整)?', fraction)
        if not parts or not any(parts.groups()):
            return None
        minor = (UPPER.index(parts[1]) * 10 if parts[1] else 0) + (UPPER.index(parts[2]) if parts[2] else 0)
    amount = total * 100 + minor
    return amount if amount <= MAX_FEN else None


@dataclass(frozen=True)
class AmountEvidence:
    values: dict[str, int]
    sources: dict[str, tuple[str, ...]]
    detected: bool = False
    ambiguous: bool = False


def invoice_amounts(text: str | None, currency: str | None) -> AmountEvidence:
    if not text or currency != 'CNY' or len(text) > 200000:
        return AmountEvidence({}, {})
    seen = {key: [] for key in MONEY_FIELDS}
    sources = {key: [] for key in MONEY_FIELDS}
    detected = ambiguous = False
    invoice = '发票' in text and '价税合计' in text
    def record(key, value, line):
        nonlocal ambiguous
        if value is None:
            ambiguous = True
        else:
            seen[key].append(value)
            sources[key].append(line[:256])
    lines = text.splitlines()
    prepared = []
    index = 0
    while index < len(lines):
        raw = lines[index]
        # A standard invoice often places the small-print total on the next
        # line. Join only immediately adjacent, explicitly labeled halves.
        compact = raw.strip().replace('（', '(').replace('）', ')')
        if compact.startswith('价税合计(大写)') and '(小写)' not in compact and index + 1 < len(lines):
            following = lines[index + 1].strip().replace('（', '(').replace('）', ')')
            if following.startswith('(小写)'):
                raw += ' ' + lines[index + 1]
                index += 1
        prepared.append(raw)
        index += 1
    for raw in prepared:
        line = raw.strip().replace('（', '(').replace('）', ')')
        if len(line) > 512:
            if ANCHOR.match(line):
                detected = ambiguous = True
            continue
        direct = DIRECT.fullmatch(line)
        if direct:
            detected = True
            label, number = direct.groups()
            key = {'未税金额':'subtotal_fen','税额':'tax_fen'}.get(label, 'total_fen')
            record(key, _fen(number), raw)
            continue
        if not invoice:
            continue
        small = SMALL.fullmatch(line)
        pair = PAIR.fullmatch(line)
        if small:
            detected = True
            upper, number = small.groups()
            record('total_fen', _fen(number), raw)
            if upper is not None:
                record('total_fen', _upper_fen(upper.strip()), raw)
        elif pair:
            detected = True
            record('subtotal_fen', _fen(pair[1]), raw)
            record('tax_fen', _fen(pair[2]), raw)
        elif ITEM_COLUMN_HEADER.fullmatch(line):
            # A repeated item-table column heading is not a second, unreadable
            # invoice-level amount. Explicit label/value conflicts still fail.
            continue
        elif ANCHOR.match(line):
            # A label with an unreadable amount is not permission to select a
            # different, convenient observation from another page/line.
            detected = ambiguous = True
    # The only supported item-table shortcut is one fully labeled row,
    # immediately followed by the total. Never add multiple line items.
    if invoice and not seen['subtotal_fen'] and not seen['tax_fen']:
        for index, line in enumerate(prepared[:-2]):
            if TABLE_HEADER.fullmatch(line.strip()):
                row = TABLE_ROW.fullmatch(prepared[index + 1].strip())
                if row and prepared[index + 2].strip().startswith('价税合计'):
                    record('subtotal_fen', _fen(row[1]), prepared[index + 1])
                    record('tax_fen', _fen(row[2]), prepared[index + 1])
    if any(len(set(values)) > 1 for values in seen.values()):
        ambiguous = True
    values = {key: entries[0] for key, entries in seen.items() if entries}
    if all(key in values for key in MONEY_FIELDS) and values['subtotal_fen'] + values['tax_fen'] != values['total_fen']:
        ambiguous = True
    return AmountEvidence({} if ambiguous else values,
                          {key: tuple(dict.fromkeys(lines)) for key, lines in sources.items() if lines},
                          detected, ambiguous)


def reconcile_amounts(body: bytes, text: str) -> bytes:
    """Normalize only evidence-supported observations, retain raw provider body."""
    envelope = json.loads(body)
    fields, confidence = envelope['fields'], envelope['confidence']
    evidence = invoice_amounts(text, fields.get('currency'))
    if not evidence.detected:
        return body
    for key in MONEY_FIELDS:
        value = evidence.values.get(key)
        if value != fields.get(key):
            fields[key] = value
            confidence.pop(key, None)
            if value is not None:
                # A parser correction is not a model confidence estimate.
                confidence[key] = 0.0
        elif evidence.ambiguous:
            confidence.pop(key, None)
    return json.dumps(envelope, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def amount_conflicts(fields: dict, text: str | None) -> tuple[AmountEvidence, tuple[str, ...]]:
    evidence = invoice_amounts(text, fields.get('currency'))
    if evidence.ambiguous:
        return evidence, MONEY_FIELDS
    return evidence, tuple(key for key, amount in evidence.values.items() if fields.get(key) != amount)
