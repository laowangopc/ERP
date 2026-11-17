# Copyright 2026 Suruch Chakrapeesirisuk
# SPDX-License-Identifier: Apache-2.0
# Modified 2026-11-04: Python/Decimal port of selected Cwork kpi-scoring.ts
# achievement, weighted-score, competency, blend and grade functions.
# Changes: strict nonnegative inputs, explicit cap/scale/weights, positive higher
# baseline gap, direct cap for zero lower actual, null incomplete final scores,
# no missing-component reweighting or all-zero equal-weight fallback.
"""Pure appraisal arithmetic; no inferred wage, target, calibration or decision."""
from decimal import Decimal,ROUND_HALF_UP,localcontext


def number(value):
    result=Decimal(str(value))
    if not result.is_finite() or result<0:raise ValueError('finite nonnegative appraisal value required')
    return result


def rounded(value):return number(value).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)


def achievement(goal,actual,cap):
    if actual is None:return None
    target=number(goal['target']);actual=number(actual);cap=number(cap)
    if cap<100:raise ValueError('achievement cap must cover 100 percent')
    with localcontext() as ctx:
        ctx.prec=28
        if goal['direction']=='higher':
            baseline=number(goal['baseline']) if goal.get('baseline') is not None else None
            if baseline is not None:
                if baseline>=target:raise ValueError('higher baseline must be below target')
                result=(actual-baseline)/(target-baseline)*100
            elif target==0:result=Decimal(100) if actual>0 else Decimal(0)
            else:result=actual/target*100
        elif goal['direction']=='lower':
            if target==0:result=Decimal(100) if actual==0 else Decimal(0)
            elif actual==0:result=cap
            else:result=target/actual*100
        elif goal['direction']=='exact':
            result=(Decimal(100) if actual==0 else Decimal(0)) if target==0 else Decimal(100)-abs(actual-target)/target*100
        else:raise ValueError('unknown goal direction')
        return rounded(max(Decimal(0),min(result,cap)))


def kpi_score(goals):
    total=sum((number(x['weight']) for x in goals),Decimal(0))
    scored=[x for x in goals if x['achievement'] is not None]
    weight=sum((number(x['weight']) for x in scored),Decimal(0))
    with localcontext() as ctx:
        ctx.prec=28
        provisional=rounded(sum((number(x['achievement'])*number(x['weight']) for x in scored),Decimal(0))/weight) if weight else None
    return {'total_weight':str(rounded(total)),'provisional':str(provisional) if provisional is not None else None,
        'final':str(provisional) if total==100 and len(scored)==len(goals) and provisional is not None else None,
        'scored_goals':len(scored),'unscored_goals':len(goals)-len(scored),'is_weight_valid':total==100}


def competency_score(definitions,ratings,max_scale):
    if not definitions or {x['code'] for x in definitions}!={x['code'] for x in ratings}:return None
    if len({x['code'] for x in ratings})!=len(ratings):raise ValueError('duplicate competency rating')
    total=sum((number(x['weight']) for x in definitions),Decimal(0));scale=number(max_scale)
    if total!=100 or not scale:raise ValueError('explicit competency weights/scale required')
    values={x['code']:number(x['score']) for x in ratings}
    if any(x>scale for x in values.values()):raise ValueError('competency exceeds configured scale')
    with localcontext() as ctx:
        ctx.prec=28
        return rounded(sum((values[x['code']]*number(x['weight']) for x in definitions),Decimal(0))/total/scale*100)


def overall_score(kpi,competency,kpi_weight,competency_weight):
    a,b=number(kpi_weight),number(competency_weight)
    if a+b!=100:raise ValueError('cycle weights must total 100')
    if a and kpi is None or b and competency is None:return None
    return rounded((number(kpi or 0)*a+number(competency or 0)*b)/100)


def grade(score,bands):
    if score is None:return None
    return next((x['grade'] for x in sorted(bands,key=lambda x:number(x['minimum']),reverse=True) if number(score)>=number(x['minimum'])),None)
