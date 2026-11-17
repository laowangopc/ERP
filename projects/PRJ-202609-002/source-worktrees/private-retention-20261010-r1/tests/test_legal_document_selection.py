"""Do not resolve files outside the current signature event's closed choices."""
from tests.test_flows import TEXT, confirm, intake
from tests.test_legal_document_versions import atomic, ready_signed, signed_body, upload


def test_unselected_original_rejected_before_loading_foreign_metadata(client, setup, monkeypatch):
    row, _ = ready_signed(client)
    other = confirm(client, intake(client, TEXT + '\n另一个独立合同。'))
    other, alien = upload(client, other)
    evidence = setup[1].state.domains['legal'].milestones.evidence
    original_check = evidence.check
    touched = []

    def observe(owner, refs, db):
        if alien['id'] in refs:
            touched.append(alien['id'])
            raise AssertionError('Foreign/unselected reference was resolved before candidate validation')
        return original_check(owner, refs, db)

    monkeypatch.setattr(evidence, 'check', observe)
    atomic(client, setup, row, '/confirm-signed', signed_body(client, row, [alien]))
    assert touched == []
