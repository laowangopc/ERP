"""Local administrator-only, read-only password comparison. Never attempts login.

No password, hash, salt, signing key or exception detail is printed or saved.
Only three comparison results leave the process. No account/service changes.
"""
import ctypes
import getpass
from hashlib import scrypt
import json
from pathlib import Path
import secrets
import sys
import warnings

ROOT = Path('D:/CodexRuntime/function-agents-integration/lan-production-01')


def compare_passwords(account, installed, entered):
    def matches(value):
        hashed = scrypt(value.encode('utf-8'), salt=account['salt'].encode('utf-8'),
                        n=16384, r=8, p=1).hex()
        return secrets.compare_digest(hashed, account['password_hash'])
    return {
        'INPUT_MATCHES_CURRENT_ACCOUNT': matches(entered),
        'INPUT_MATCHES_INSTALL_PASSWORD': secrets.compare_digest(entered.encode('utf-8'), installed.encode('utf-8')),
        'INSTALL_PASSWORD_MATCHES_CURRENT_ACCOUNT': matches(installed),
    }


def ordinary(path):
    for part in (path, *path.parents):
        info = part.lstat()
        if info.st_file_attributes & 0x400:
            raise ValueError('linked path')
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError('not an ordinary file')


def main():
    if sys.platform != 'win32' or not ctypes.windll.shell32.IsUserAnAdmin():
        print('RESULT: ADMINISTRATOR_REQUIRED')
        return 3
    record = ROOT / 'install.json'
    ordinary(record)
    cfg = json.loads(record.read_text(encoding='utf-8-sig'))
    if (cfg.get('address'), cfg.get('mode'), cfg.get('schema')) != (
            '192.168.1.10', 'production', 'function-agents-lan-real/1'):
        raise ValueError('installation identity mismatch')
    account_path = ROOT / 'data/identity/account.json'
    protected_path = ROOT / 'secrets/password.dpapi'
    ordinary(account_path)
    ordinary(protected_path)
    source = ROOT / 'release/projects/PRJ-202609-002/integration'
    ordinary(source / 'deploy/host.py')
    sys.path.insert(0, str(source / 'deploy'))
    # Existing installed reader performs only DPAPI decryption; do not create Auth.
    from host import unprotect
    installed = unprotect(protected_path)
    account = json.loads(account_path.read_text(encoding='utf-8'))
    print('Read-only check for https://192.168.1.10:8443, username: admin.')
    print('Enter the password you tried in the browser. Input is hidden, then press Enter.')
    # Refuse getpass's echoing fallback when there is no interactive console.
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        entered = getpass.getpass('Password (hidden): ')
    results = compare_passwords(account, installed, entered)
    entered = installed = account = None
    print('RESULT: READ_ONLY_COMPARISON_COMPLETE')
    for name, matched in results.items():
        print(name + ': ' + ('YES' if matched else 'NO'))
    print('No login attempted. No files, accounts or services changed.')
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (KeyboardInterrupt, EOFError):
        print('RESULT: CANCELLED_NO_CHANGES')
        raise SystemExit(2)
    except Exception:
        print('RESULT: CHECK_UNAVAILABLE_NO_CHANGES')
        print('Preserve this result. Do not delete data or send passwords.')
        raise SystemExit(1)
