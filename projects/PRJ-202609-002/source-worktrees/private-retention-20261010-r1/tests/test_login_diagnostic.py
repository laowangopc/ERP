import importlib.util
from pathlib import Path

import pytest

from core.auth import Auth


spec = importlib.util.spec_from_file_location('login_diagnostic', Path(__file__).resolve().parents[1] / 'scripts/Check-Login.py')
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


@pytest.mark.parametrize('current,installed,entered,expected', [
    ('Fixture-Password-2026!',) * 3 + ((True, True, True),),
    ('Fixture-Password-2026!', 'Fixture-Password-2026!', 'Wrong-Password-2026!', (False, False, True)),
    ('New-Password-2026!', 'Old-Password-2026!', 'New-Password-2026!', (True, False, False)),
    ('New-Password-2026!', 'Old-Password-2026!', 'Old-Password-2026!', (False, True, False)),
    (' 空格中文-Pass-2026! ',) * 3 + ((True, True, True),),
    (' 空格中文-Pass-2026! ', ' 空格中文-Pass-2026! ', '空格中文-Pass-2026!', (False, False, True)),
])
def test_read_only_comparison(current, installed, entered, expected, capsys):
    account = {'salt': 'fixture-salt', 'password_hash': Auth.hash(current, 'fixture-salt')}
    original = dict(account)
    assert tuple(check.compare_passwords(account, installed, entered).values()) == expected
    assert account == original
    assert capsys.readouterr().out == ''
