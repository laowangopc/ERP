"""Standard-library document-history integrity, not signature authentication."""
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
import json
from uuid import UUID, uuid4

SCHEMA = 'contract-document-versions/1'
MAX_HISTORY = 1000


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return sha256(canonical(value).encode('utf-8')).hexdigest()


def empty_ledger():
    return {'schema': SCHEMA, 'finalization': None, 'signed': None, 'history': []}


def _identity(value):
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError('Invalid document identity')


def validate_ledger(value, contract_id, record_version):
    """Reconstruct current pointers from ordered, hash-linked human operations.

    Sequence comes from committed record versions, not wall-clock sorting. A
    recomputed hash is not an authenticity guarantee; semantic links still have
    to be checked independently against the contract, originals and audit proof.
    """
    if (not isinstance(value, dict) or set(value) != {'schema', 'finalization', 'signed', 'history'}
            or value['schema'] != SCHEMA or not isinstance(value['history'], list)
            or len(value['history']) > MAX_HISTORY):
        raise ValueError('Invalid document history')
    final, signed, last_version, previous_hash = None, None, 0, None
    identities = set()
    for entry in value['history']:
        if not isinstance(entry, dict):
            raise ValueError('Invalid document operation')
        _identity(entry.get('id'))
        if entry['id'] in identities:
            raise ValueError('Duplicate document operation')
        identities.add(entry['id'])
        version = entry.get('record_version')
        if type(version) is not int or not last_version < version <= record_version:
            raise ValueError('Invalid document operation order')
        last_version = version
        if (not isinstance(entry.get('actor'), str) or not entry['actor'].strip()
                or not isinstance(entry.get('note'), str) or not 2 <= len(entry['note'].strip()) <= 500
                or not isinstance(entry.get('at'), str)
                or datetime.fromisoformat(entry['at'].replace('Z', '+00:00')).tzinfo is None
                or entry.get('previous_hash') != previous_hash
                or entry.get('entry_hash') != digest({k: v for k, v in entry.items() if k != 'entry_hash'})):
            raise ValueError('Invalid document operation integrity')
        previous_hash = entry['entry_hash']
        action = entry.get('action')
        if action == 'finalize':
            facts = entry.get('facts')
            if (not isinstance(facts, dict) or facts.get('contract_id') != contract_id
                    or entry.get('full_document_checked') is not True
                    or entry.get('fingerprint') != digest(facts)
                    or entry.get('source_sha256') != facts.get('source_sha256')):
                raise ValueError('Invalid finalization fact')
            final = entry
        elif action == 'withdraw_final':
            if not final or entry.get('previous_finalization_id') != final['id']:
                raise ValueError('Invalid finalization withdrawal')
            final = None
        elif action == 'confirm_signed':
            binding = entry.get('binding')
            if (not final or not isinstance(binding, dict) or binding.get('contract_id') != contract_id
                    or entry.get('pages_checked') is not True
                    or entry.get('finalization_id') != final['id']
                    or binding.get('finalization_id') != final['id']
                    or binding.get('finalization_fingerprint') != final['fingerprint']
                    or entry.get('signing_event_id') != binding.get('signing_event_id')
                    or not isinstance(binding.get('originals'), list) or not binding['originals']
                    or entry.get('signed_originals') != [o['id'] for o in binding['originals']]
                    or len(set(entry['signed_originals'])) != len(entry['signed_originals'])
                    or any(o.get('owner_id') != contract_id for o in binding['originals'])
                    or entry.get('fingerprint') != digest(binding)):
                raise ValueError('Invalid signed document correspondence')
            signed = entry
        else:
            raise ValueError('Unknown document operation')
    if value['finalization'] != final or value['signed'] != signed:
        raise ValueError('Document pointers do not match history')
    return deepcopy(value)


def append_event(ledger, row, action, actor, at, note, **facts):
    if len(ledger['history']) >= MAX_HISTORY:
        raise ValueError('Document history capacity reached')
    value = deepcopy(ledger)
    entry = {'id': str(uuid4()), 'action': action, 'actor': actor, 'at': at,
             'note': note, 'record_version': row['version'] + 1,
             'previous_hash': value['history'][-1]['entry_hash'] if value['history'] else None,
             **deepcopy(facts)}
    entry['entry_hash'] = digest(entry)
    value['history'].append(entry)
    if action == 'finalize':
        value['finalization'] = deepcopy(entry)
    elif action == 'withdraw_final':
        value['finalization'] = None
    elif action == 'confirm_signed':
        value['signed'] = deepcopy(entry)
    validate_ledger(value, row['id'], row['version'] + 1)
    return value
