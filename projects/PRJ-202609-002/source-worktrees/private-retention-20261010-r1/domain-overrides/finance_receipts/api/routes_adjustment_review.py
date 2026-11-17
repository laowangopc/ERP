"""Native HTML owner-review entry; the existing reconfirm API is the only writer."""
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from finance_receipts.api.routes_auth import require_authenticated_session
from finance_receipts.api.routes_review import adjustment_review_preview
from finance_receipts.api.routes_workbench import render
from finance_receipts.review.adjustments import RELATION_LABELS
from finance_receipts.workbench.service import yuan

router = APIRouter()
FIELDS = (('issuer_name','开票方'),('invoice_number','发票号码'),('issue_date','开票日期'),
    ('currency','币种'),('subtotal_fen','未税金额（元）'),('tax_fen','税额（元）'),('total_fen','总金额（元）'))


def shown(fields, key):
    value = fields[key]
    if key.endswith('_fen'): return yuan(value)
    if key == 'currency': return '人民币' if value == 'CNY' else value
    return str(value or '未填写')


def output(request, status=200, **context):
    response = render(request, 'adjustment_review.html', nav='inbox', **context)
    response.status_code = status
    response.headers.update({'Cache-Control':'no-store','Referrer-Policy':'no-referrer','X-Content-Type-Options':'nosniff'})
    return response


@router.get('/receipts/{receipt_id}/adjustments/{relation_id}/review-page', response_class=HTMLResponse)
def review_page(request: Request, receipt_id: str, relation_id: str):
    try:
        require_authenticated_session(request)
        if str(UUID(receipt_id)) != receipt_id or str(UUID(relation_id)) != relation_id:
            raise HTTPException(404)
        preview = adjustment_review_preview(request,receipt_id,relation_id)
        identity = require_authenticated_session(request)
        basis = preview['basis']; relation = basis['relation']
        cards = []
        for kind,title in (('original','原票'),('adjustment','更正票')):
            identifier = relation[kind+'_receipt_id']
            node = next(row for row in basis['receipts'] if row['id'] == identifier)
            old = relation[kind+'_fields']; current = node['fields']
            cards.append({'id':identifier, 'title':title, 'current_revision':node['review_revision'],
                'old_revision':relation[kind+'_revision'], 'rows':[{'label':label,'old':shown(old,key),
                    'current':shown(current,key),'changed':old[key]!=current[key]} for key,label in FIELDS]})
        history = []
        for row in preview['review_history']:
            at = datetime.fromisoformat(row['created_at'].replace('Z','+00:00'))
            history.append({'note':row['note'],'actor':row['actor_id'],
                'time':at.astimezone(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M'),
                'sequence':row['sequence']})
        return output(request,receipt_id=receipt_id,relation_id=relation_id,cards=cards,history=history,
            relation_label=RELATION_LABELS[relation['relation_type']],reason=relation['reason'],effective_on=relation['effective_on'],
            requires_review=preview['requires_review'],csrf_token=identity.csrf_token,request_id=str(uuid4()),
            expected_sequence=preview['expected_sequence'],basis_fingerprint=preview['basis_fingerprint'])
    except HTTPException as error:
        status = error.status_code if error.status_code in {401,403,404,409,422,503} else 503
        messages = {401:'登录已失效，请重新登录后打开这条更正关系。',403:'页面已过期，请重新打开后核对。',
            404:'没有找到对应的更正关系，请返回票据重新选择。',409:'票据已变化，请返回两张票据核对后重新打开。',
            422:'本次暂时不能重核，请核对两张票据及原件后重新打开。',503:'暂时不能打开重核页面，请稍后重新打开。'}
        return output(request,status=status,error_message=messages[status],login_required=status==401)
    except (ValueError,KeyError,TypeError,StopIteration):
        return output(request,status=422,error_message='本次依据无法核对，请返回两张票据检查后重新打开。')

