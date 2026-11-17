"""Explicit current-employer opening and confirmed income totals, CNY cents.

Modified from SuruchBoss/Cwork year-to-date.ts add/sum partition arithmetic.
Copyright 2026 Suruch Chakrapeesirisuk. SPDX-License-Identifier: Apache-2.0
Changes: Decimal/CNY, explicit mandatory opening, retained confirmed receipts,
income/exempt/withheld partitions, no default missing zero, previous-employer
merge, Thai statutory projection, social-security or filing implementation.
"""
from decimal import Decimal
from core.compensation_rules import amount,money

KEYS=('income','exempt','withheld')


def checked(values):
    if set(values)!=set(KEYS):raise ValueError('explicit income/exempt/withheld totals required')
    result={k:money(amount(values[k])) for k in KEYS}
    if any(v<0 or v>=Decimal('1000000000000') for v in result.values()) or result['exempt']>result['income']:
        raise ValueError('inconsistent current-employer amounts')
    return result


def totals(opening,receipts):
    before=checked(opening);managed={k:Decimal('0') for k in KEYS}
    for receipt in receipts:
        values=checked(receipt)
        for key in KEYS:managed[key]+=values[key]
    combined=checked({k:before[k]+managed[k] for k in KEYS})
    return {'opening':{k:format(v,'.2f') for k,v in before.items()},
        'managed':{k:format(v,'.2f') for k,v in managed.items()},
        'this_employer':{k:format(v,'.2f') for k,v in combined.items()}}
