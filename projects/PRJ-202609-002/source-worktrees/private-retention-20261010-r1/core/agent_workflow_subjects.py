"""Project opaque owner-selected UUIDs into trusted native SOP selectors.

No native state is changed here. The existing workflow constructor still owns
template, kind, identity, source and transaction validation after approval.
"""
from uuid import UUID

from core.store import Conflict


def subjects(engine):
    rows = engine.subjects()
    if engine.domain == 'people' and hasattr(engine.business, 'lifecycle_subjects'):
        rows = rows + engine.business.lifecycle_subjects()
    return rows


def selection(engine, definition, identifier):
    if identifier is None:
        return None
    try:
        if not isinstance(identifier, str) or str(UUID(identifier)) != identifier:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise ValueError('请从列表重新选择办理对象。') from None
    actions = [step.get('action', 'record') for step in definition['steps']]
    uses = lambda prefix: any(action.startswith(prefix) for action in actions)
    if engine.domain == 'legal':
        review, document = uses('legal.review_'), uses('legal.document_')
        if review and document:
            raise ValueError('办理模板已变化，请重新选择。')
        if review or document:
            return ('review:' if review else 'document:') + identifier
    elif engine.domain == 'people':
        if uses('people.payroll_'):
            return 'payroll:' + identifier
        if uses('people.lifecycle_'):
            from core.people_lifecycle_workflow import CODES
            kind = CODES.get(definition['code'])
            if kind is None:
                raise ValueError('请选择对应的转正、任职或续签模板。')
            return kind + ':' + identifier
    elif engine.domain == 'finance' and uses('finance.handover_'):
        return 'handover:' + identifier
    elif engine.domain == 'admin' and uses('admin.renewal_'):
        # The cycle UUID, not the ledger UUID, identifies the owner's selection.
        # All retained cycles are searched; never substitute the latest cycle.
        with engine._lock():
            choices = engine.business.renewal_workflows.subjects()
        found = [row['id'] for row in choices if row['kind'] == 'renewal' and row['cycle_id'] == identifier]
        if len(found) != 1:
            raise Conflict('所选办理周期无法唯一核对，请重新打开原期限台账选择。')
        _, cycle_id = engine.business.renewal_workflows.parse_selection(found[0])
        if cycle_id != identifier:
            raise Conflict('所选办理周期已变化，请重新选择。')
        return found[0]
    return identifier
