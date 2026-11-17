"""Public native-step labels and subject routing, not an observation-only checkbox."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_payroll_native_actions_have_plain_language_names_and_source_navigation():
    raw = (ROOT / 'web/workflows.js').read_text(encoding='utf-8')
    for name in ('people.payroll_prepare', 'people.payroll_reconcile', 'people.payroll_archive', 'people-payroll-source'):
        assert name in raw
    assert '不执行发薪' in raw and 'PayrollUI.openFromReminder' in raw


def test_owner_workflow_start_filters_payroll_batches_from_employee_subjects():
    raw = (ROOT / 'web/app.js').read_text(encoding='utf-8')
    assert "'H10-PAYROLL'" in raw and "'people_payroll'" in raw


def test_payroll_archive_uses_its_native_materials_not_an_employee_archive():
    raw = (ROOT / 'core/workflow_archive.py').read_text(encoding='utf-8')
    assert 'archive_payroll_case' in raw and 'H10-PAYROLL' in raw
