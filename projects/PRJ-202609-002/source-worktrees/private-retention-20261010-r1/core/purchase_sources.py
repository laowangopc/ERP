"""Read-only typed references to local legal records and native confirmed receipts.

No documents are copied and no caller-selected filesystem path is accepted.
Snapshots describe the version read, not a distributed financial commit.
"""
from contextlib import contextmanager
import base64
from decimal import Decimal,InvalidOperation
from datetime import date, datetime, timezone
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import sqlite3
from core.store import is_postgres_store, open_readonly
import unicodedata
from uuid import UUID
from finance_receipts.domain.schemas import ReceiptFields
from core.store import Conflict, Missing, encoded
from core.record_evidence import RecordEvidence


MAX_RECEIPT_CORRECTIONS = 100
MAX_CORRECTION_ORIGINAL_BYTES = 64 * 1024 * 1024
MAX_RECEIPT_FIELDS_CHARS = 100000
MAX_CORRECTION_REVIEW_BYTES = 8 * 1024 * 1024


def same_receipt_identity(left,right):
    if left['id']==right['id']:return True
    def normalized(value):
        if not isinstance(value,str) or not value.strip():raise Conflict('票号或开票方依据不完整，请保留原记录并重新核对。')
        return ''.join(unicodedata.normalize('NFKC',value).split()).casefold()
    return normalized(left['label'])==normalized(right['label']) and normalized(left['party'])==normalized(right['party'])


def require_same_receipt_basis(current,saved):
    """Matching invoice identities cannot gain capacity from conflicting totals."""
    try:
        totals=[Decimal(str(value['total'])) for value in (current,saved)]
        if any(value.get('currency')!='CNY' for value in (current,saved)) or any(
            not total.is_finite() or not 0<total<=Decimal('999999999999.99') or total!=total.quantize(Decimal('.01')) for total in totals):
            raise ValueError()
    except (KeyError,TypeError,ValueError,InvalidOperation):
        raise Conflict('同一发票的原金额依据不完整，请保留原记录并重新核对。') from None
    if totals[0]!=totals[1]:raise Conflict('同一发票已有不同总额，请先核对原票与原占用，不能按较大金额重复分配。')


class PurchaseSources:
    def __init__(self, legal, finance_root):
        self.legal, self.finance_root = legal, Path(finance_root).absolute()

    @staticmethod
    def ordinary(path):
        if is_postgres_store(path):
            return
        for parent in (path, *path.parents):
            info=parent.lstat()
            if parent.is_symlink() or getattr(info,'st_file_attributes',0)&0x400:
                raise Conflict('关联资料位置发生变化，请检查本机部署后重试。')
        if not path.is_file() or path.stat().st_nlink!=1:
            raise Conflict('关联资料不是可读取的普通文件，请核对原件。')

    @contextmanager
    def finance(self):
        path=self.finance_root/'finance_receipts.sqlite3'
        db=None
        try:
            self.ordinary(path)
            db=open_readonly(path,timeout=3)
            db.row_factory=sqlite3.Row;db.execute('PRAGMA query_only=ON');db.execute('BEGIN')
            yield db
        except (OSError,sqlite3.Error) as exc:
            raise Conflict('财务票据暂不可读取，请先检查财务工作台和本机资料位置。') from exc
        finally:
            if db is not None:db.close()

    @staticmethod
    def seal(kind,identifier,version,label,party,total,identity):
        try:value=Decimal(str(total))
        except InvalidOperation as exc:raise Conflict('来源金额格式有误，请先核对原记录。') from exc
        if not value.is_finite() or value<=0 or value>Decimal('999999999999.99') or value!=value.quantize(Decimal('.01')):
            raise Conflict('来源金额不能用于采购关联，请先核对原记录。')
        result={'kind':kind,'id':identifier,'version':version,'label':label,'party':party,'currency':'CNY','total':format(value,'.2f')}
        result['fingerprint']=sha256(encoded([result,identity]).encode('utf-8')).hexdigest()
        return result

    def contract(self,identifier,*,db=None):
        # A supplied legal transaction is reused, not reopened. Store.connect()
        # reserves a writer, so nested connections to this database would block.
        if db is None:
            with self.legal.connect() as connection:
                return self.contract(identifier,db=connection)
        row=self.legal.get(identifier,db);d=row['data'];f=d.get('fields')
        if row['kind']!='contract' or d.get('status') not in {'active','completed','archived'}:
            raise Conflict('只能关联已人工确认且未被新版替代的合同，请先到合同页核对。')
        if not isinstance(f,dict) or any(not isinstance(f.get(k),str) or not f[k].strip() for k in ('title','party','amount')):
            raise Conflict('合同关键信息不完整，请先到合同页核对名称、对方和金额。')
        if not isinstance(d.get('source'),str) or sha256(d['source'].encode('utf-8')).hexdigest()!=d.get('source_sha256'):
            raise Conflict('合同原文完整性检查未通过，请先核对合同。')
        agreement=self.contract_agreement(row,db)
        result=self.seal('contract',identifier,row['version'],f['title'],f['party'],f['amount'],agreement)
        # Version is still the observed record revision, for navigation/audit.
        # It is NOT the agreement revision: reminders, uploads, completion and
        # archival all advance it without changing what was agreed. Old v1
        # fingerprints deliberately fail closed until explicitly re-reviewed.
        identity={k:v for k,v in result.items() if k not in {'version','fingerprint'}}
        result['fingerprint']=sha256(encoded([identity,agreement]).encode('utf-8')).hexdigest()
        return result

    def contract_agreement(self,row,db):
        """Validated agreed facts, not mutable workflow/settlement progress."""
        d=row['data'];review=d.get('review')
        if not isinstance(review,dict) or review.get('method')!='human-confirmed' or review.get('source_sha256')!=d['source_sha256']:
            raise Conflict('合同确认依据与原文不一致，请先到合同页重新核对。')
        document=None
        if d.get('source_document') is not None:
            try:
                doc=d['source_document'];raw=base64.b64decode(doc['content_base64'],validate=True)
                if not raw or len(raw)!=doc['size'] or sha256(raw).hexdigest()!=doc['sha256'] or doc['text_sha256']!=d['source_sha256']:
                    raise ValueError()
                document={k:doc[k] for k in ('sha256','size','text_sha256')}
            except (KeyError,TypeError,ValueError):
                raise Conflict('合同原件完整性检查未通过，请先到合同页核对原件。') from None
        items=[];files=RecordEvidence(self.legal,'contract',None);checked_proofs={};proof_bytes=0
        try:
            plan=d.get('obligations',[])
            if not isinstance(plan,list) or len(plan)>100:raise ValueError()
            seen=set()
            for item in plan:
                if not isinstance(item['id'],str) or not item['id'] or item['id'] in seen or not isinstance(item['terms'],dict):
                    raise ValueError()
                seen.add(item['id']);changes=[];last_result=None
                for event in item['history']:
                    action=event['action']
                    # Waiving an obligation changes the agreement; undoing that
                    # waiver also requires review. Completing a delivery does not.
                    if action in {'confirmed','added','amended','waive'} or (action=='reopen' and last_result=='waive'):
                        proof=[]
                        if action in {'added','amended','waive'}:
                            refs=event['evidence']
                            if not isinstance(refs,list) or not refs or len(set(refs))!=len(refs):raise ValueError()
                            for value in refs:
                                ref=str(value)
                                if ref not in checked_proofs:
                                    meta,_=files.read(row['id'],ref,db)
                                    proof_bytes+=meta['size']
                                    if len(checked_proofs)>=160 or proof_bytes>128*1024*1024:raise ValueError()
                                    checked_proofs[ref]={k:meta[k] for k in ('id','sha256','size')}
                                proof.append(dict(checked_proofs[ref]))
                        changes.append({'event':event,'originals':proof})
                    if action in {'complete','waive','reopen'}:last_result=action
                items.append({'id':item['id'],'terms':item['terms'],'agreement_changes':changes})
        except (KeyError,TypeError,ValueError,Missing) as exc:
            raise Conflict('合同约定或变更依据无法核对，请先检查履约清单与变更原件。') from exc
        return {'schema':'contract-agreement/2','source_sha256':d['source_sha256'],
            'document':document,'fields':d['fields'],'review':review,'previous_id':d.get('previous_id'),
            'has_plan':'obligations' in d,'items':items}

    def original(self,row):
        raw=row['evidence_path'];relative=PurePosixPath(raw)
        if not raw or relative.is_absolute() or ':' in raw or '\\' in raw or any(p in {'','.', '..'} for p in raw.split('/')):
            raise Conflict('票据原件位置不符合要求，请在财务工作台核对。')
        path=self.finance_root.joinpath(*relative.parts)
        try:
            self.ordinary(path);before=path.stat()
            if not 0<row['byte_size']<=32*1024*1024 or before.st_size!=row['byte_size']:
                raise Conflict('票据原件大小不符或超出关联检查范围，请先核对。')
            digest=sha256();read_size=0
            with path.open('rb') as stream:
                while chunk:=stream.read(1024*1024):
                    read_size+=len(chunk)
                    if read_size>32*1024*1024:raise Conflict('票据原件在读取时发生变化，请先核对。')
                    digest.update(chunk)
            after=path.stat()
            if before.st_size!=after.st_size or before.st_mtime_ns!=after.st_mtime_ns or digest.hexdigest()!=row['sha256']:
                raise Conflict('票据原件完整性检查未通过，请先核对原件。')
        except OSError as exc:raise Conflict('票据原件无法读取，请先在财务工作台检查。') from exc

    def receipt(self,identifier,*,integrity=True,db=None):
        if db is None:
            with self.finance() as connection:return self.receipt(identifier,integrity=integrity,db=connection)
        row=db.execute('SELECT * FROM receipts WHERE id=?',(identifier,)).fetchone()
        review=db.execute('SELECT * FROM review_versions WHERE receipt_id=? ORDER BY revision DESC LIMIT 1',(identifier,)).fetchone()
        if row is None:raise Missing('未找到这张财务票据，请重新选择。')
        if row['state']!='CONFIRMED' or review is None or review['decision']!='CONFIRMED':
            raise Conflict('票据尚未确认或正在重新核对，请到财务工作台完成确认。')
        try:
            if len(review['fields_json'])>100000:raise ValueError()
            f=json.loads(review['fields_json']);total=f['total_fen'];subtotal=f['subtotal_fen'];tax=f['tax_fen']
            if f.get('schema_version')!='receipt-fields/v1' or f['currency']!='CNY' or f['document_kind'] not in {'ordinary_invoice','special_invoice_candidate'}:
                raise ValueError()
            if any(type(v) is not int or v<0 for v in (total,subtotal,tax)) or subtotal+tax!=total:
                raise ValueError()
            if any(not isinstance(f.get(k),str) or not f[k].strip() for k in ('issuer_name','invoice_number','issue_date')):
                raise ValueError()
            date.fromisoformat(f['issue_date'])
        except (ValueError,KeyError,TypeError) as exc:
            raise Conflict('当前只关联已确认、金额一致的人民币发票，请先在财务工作台核对类型和必填信息。') from exc
        if integrity:self.original(row)
        corrections = self.receipt_corrections(identifier, db, integrity=integrity)
        identity = [row['sha256'],row['byte_size'],row['evidence_path'],review['id'],review['revision'],f]
        # Preserve every existing no-correction identity byte. A new reviewed
        # relation changes only the basis fingerprint, never the invoice amount.
        if corrections is not None:
            identity.append(corrections)
        return self.seal('receipt',identifier,row['row_version'],f['invoice_number'],f['issuer_name'],Decimal(total)/100,identity)

    @staticmethod
    def _correction_uuid(value):
        if not isinstance(value, str) or len(value) != 36 or str(UUID(value)) != value:
            raise ValueError('noncanonical correction identifier')
        return value

    @staticmethod
    def _correction_text(value, limit):
        if (not isinstance(value, str) or not value or value != value.strip() or len(value) > limit
                or any(ord(character) < 32 or ord(character) == 127 for character in value)):
            raise ValueError('invalid correction text')
        return value

    @staticmethod
    def _correction_time(value):
        if (not isinstance(value, str) or len(value) > 32
                or datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc)
                   .isoformat(timespec='microseconds').replace('+00:00', 'Z') != value):
            raise ValueError('invalid correction timestamp')
        return value

    @staticmethod
    def _correction_fields(value):
        if not isinstance(value, str) or len(value) > MAX_RECEIPT_FIELDS_CHARS:
            raise ValueError('invalid correction fields')
        fields = ReceiptFields.model_validate_json(value, strict=True).model_dump(mode='json')
        if (fields['document_kind'] not in {'ordinary_invoice', 'special_invoice_candidate'}
                or any(type(fields[k]) is not int or not 0 <= fields[k] <= 99999999999999
                       for k in ('total_fen', 'subtotal_fen', 'tax_fen'))
                or fields['subtotal_fen'] + fields['tax_fen'] != fields['total_fen']
                or any(not isinstance(fields[k], str) or not fields[k].strip()
                       for k in ('issuer_name', 'invoice_number', 'issue_date'))):
            raise ValueError('unconfirmed correction facts')
        return fields

    def receipt_corrections(self, identifier, db, *, integrity=True):
        """Validate a bounded correction graph within the caller's read snapshot.

        ``integrity=False`` remains only a search-preview optimization for a
        receipt without corrections. Every related original is always checked.
        Missing tables, invalid facts and stale relations are unknown, not empty.
        """
        try:
            identifier = self._correction_uuid(identifier)
            pending, visited, relations = [identifier], set(), {}
            while pending:
                current = pending.pop()
                if current in visited:
                    continue
                visited.add(current)
                if len(visited) > MAX_RECEIPT_CORRECTIONS + 1:
                    raise ValueError('correction graph too large')
                # Return NULL rather than materializing arbitrarily large bad
                # snapshots. Validate the complete selected relations, not count.
                rows = db.execute('''SELECT CASE WHEN length(id)<=36 THEN id END AS id,
                    CASE WHEN length(original_receipt_id)<=36 THEN original_receipt_id END AS original_receipt_id,
                    CASE WHEN length(adjustment_receipt_id)<=36 THEN adjustment_receipt_id END AS adjustment_receipt_id,
                    CASE WHEN length(relation_type)<=16 THEN relation_type END AS relation_type,
                    CASE WHEN length(reason)<=500 THEN reason END AS reason,
                    CASE WHEN length(effective_on)<=10 THEN effective_on END AS effective_on,
                    original_revision, adjustment_revision,
                    CASE WHEN length(original_fields_json)<=? THEN original_fields_json END AS original_fields_json,
                    CASE WHEN length(adjustment_fields_json)<=? THEN adjustment_fields_json END AS adjustment_fields_json,
                    CASE WHEN length(created_at)<=32 THEN created_at END AS created_at,
                    CASE WHEN length(actor_id)<=64 THEN actor_id END AS actor_id,
                    CASE WHEN length(correlation_id)<=36 THEN correlation_id END AS correlation_id
                    FROM receipt_adjustments
                    WHERE original_receipt_id=? OR adjustment_receipt_id=? ORDER BY id LIMIT ?''',
                    (MAX_RECEIPT_FIELDS_CHARS, MAX_RECEIPT_FIELDS_CHARS, current, current,
                     MAX_RECEIPT_CORRECTIONS + 1)).fetchall()
                for row in rows:
                    ref = self._correction_uuid(row['id'])
                    if ref in relations:
                        continue
                    if len(relations) >= MAX_RECEIPT_CORRECTIONS:
                        raise ValueError('too many correction relations')
                    source = self._correction_uuid(row['original_receipt_id'])
                    target = self._correction_uuid(row['adjustment_receipt_id'])
                    if source == target or row['relation_type'] not in {'RED_LETTER', 'VOID'}:
                        raise ValueError('invalid correction edge')
                    for field in ('original_revision', 'adjustment_revision'):
                        if type(row[field]) is not int or row[field] < 1:
                            raise ValueError('invalid correction revision')
                    effective = row['effective_on']
                    if not isinstance(effective, str) or date.fromisoformat(effective).isoformat() != effective:
                        raise ValueError('invalid correction date')
                    relation = {k: row[k] for k in ('id', 'original_receipt_id', 'adjustment_receipt_id',
                        'relation_type', 'effective_on', 'original_revision', 'adjustment_revision')}
                    relation.update(reason=self._correction_text(row['reason'], 500),
                        created_at=self._correction_time(row['created_at']),
                        actor_id=self._correction_text(row['actor_id'], 64),
                        correlation_id=self._correction_uuid(row['correlation_id']),
                        original_fields=self._correction_fields(row['original_fields_json']),
                        adjustment_fields=self._correction_fields(row['adjustment_fields_json']))
                    relations[ref] = relation
                    pending.extend((source, target))
            if not relations:
                return None
            nodes, total_bytes, edges, pairs = {}, 0, {}, set()
            for ref in sorted(visited):
                row = db.execute('''SELECT id,state,row_version,sha256,byte_size,
                    CASE WHEN length(evidence_path)<=180 THEN evidence_path END AS evidence_path
                    FROM receipts WHERE id=?''', (ref,)).fetchone()
                review = db.execute('''SELECT id,revision,decision,reviewed_at,reviewer_id,
                    CASE WHEN length(fields_json)<=? THEN fields_json END AS fields_json
                    FROM review_versions WHERE receipt_id=? ORDER BY revision DESC LIMIT 1''',
                    (MAX_RECEIPT_FIELDS_CHARS, ref)).fetchone()
                if row is None or review is None or row['state'] != 'CONFIRMED' or review['decision'] != 'CONFIRMED':
                    raise ValueError('correction invoice not confirmed')
                if (type(row['row_version']) is not int or row['row_version'] < 1
                        or type(review['revision']) is not int or review['revision'] < 1
                        or type(row['byte_size']) is not int or not 0 < row['byte_size'] <= 32*1024*1024
                        or not isinstance(row['sha256'], str) or len(row['sha256']) != 64
                        or any(character not in '0123456789abcdef' for character in row['sha256'])):
                    raise ValueError('invalid correction original metadata')
                total_bytes += row['byte_size']
                if total_bytes > MAX_CORRECTION_ORIGINAL_BYTES:
                    raise ValueError('correction original budget exceeded')
                self.original(row)
                nodes[ref] = {k: row[k] for k in ('id', 'row_version', 'sha256', 'byte_size', 'evidence_path')}
                nodes[ref].update(review_id=self._correction_uuid(review['id']),
                    review_revision=review['revision'], reviewed_at=self._correction_time(review['reviewed_at']),
                    reviewer_id=self._correction_text(review['reviewer_id'], 64),
                    fields=self._correction_fields(review['fields_json']))
            review_bytes = 0
            for relation in relations.values():
                source, target = relation['original_receipt_id'], relation['adjustment_receipt_id']
                pair = (source, target, relation['relation_type'])
                if pair in pairs:
                    raise ValueError('duplicate correction relationship')
                pairs.add(pair)
                if nodes[source]['fields']['issuer_name'].strip().casefold() != nodes[target]['fields']['issuer_name'].strip().casefold():
                    raise ValueError('correction issuer mismatch')
                for label, ref in (('original', source), ('adjustment', target)):
                    initial = db.execute('SELECT decision,CASE WHEN length(fields_json)<=? THEN fields_json END AS fields_json '
                        'FROM review_versions WHERE receipt_id=? AND revision=?',
                        (MAX_RECEIPT_FIELDS_CHARS, ref, relation[label+'_revision'])).fetchone()
                    if (initial is None or initial['decision'] != 'CONFIRMED'
                            or self._correction_fields(initial['fields_json']) != relation[label+'_fields']):
                        raise ValueError('correction initial snapshot has no native confirmation basis')
                current = all(nodes[ref]['review_revision'] == relation[label+'_revision']
                    and nodes[ref]['fields'] == relation[label+'_fields']
                    for label, ref in (('original', source), ('adjustment', target)))
                basis = {'schema': 'receipt-correction-review-basis/1',
                         'relation': dict(relation), 'receipts': [nodes[ref] for ref in sorted((source, target))]}
                history = self._correction_history(db, relation['id'], basis,
                    MAX_CORRECTION_REVIEW_BYTES - review_bytes)
                review_bytes += len(encoded(history).encode('utf-8'))
                if history:
                    if history[-1]['snapshot'] != basis:
                        raise ValueError('correction re-review is no longer current')
                elif not current:
                    raise ValueError('correction relationship needs re-review')
                relation['review_history'] = history
                edges.setdefault(source, set()).add(target)
            active, complete = set(), set()
            def visit(ref):
                if ref in active:
                    raise ValueError('correction graph cycle')
                if ref in complete:
                    return
                active.add(ref)
                for target in edges.get(ref, ()):
                    visit(target)
                active.remove(ref)
                complete.add(ref)
            for ref in visited:
                visit(ref)
            return {'schema': 'receipt-corrections/1',
                    'relations': [relations[ref] for ref in sorted(relations)],
                    'receipts': [nodes[ref] for ref in sorted(nodes)]}
        except (sqlite3.Error, ValueError, KeyError, TypeError, OSError) as error:
            raise Conflict('发票更正资料暂不可核对，请打开票据工作台检查原票、更正票及重核依据后重试。') from error

    def _correction_history(self, db, relation_id, basis, remaining_bytes):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipt_adjustment_reviews'").fetchone() is None:
            return []
        size = db.execute('SELECT COALESCE(sum(length(snapshot_json)),0) FROM receipt_adjustment_reviews WHERE relation_id=?',
            (relation_id,)).fetchone()[0]
        if type(size) is not int or size > remaining_bytes:
            raise ValueError('correction review budget exceeded')
        rows = db.execute('''SELECT id,sequence,previous_id,request_id,request_sha256,
            basis_fingerprint, CASE WHEN length(snapshot_json)<=500000 THEN snapshot_json END AS snapshot_json,
            created_at, actor_id, note FROM receipt_adjustment_reviews WHERE relation_id=?
            ORDER BY sequence LIMIT 101''', (relation_id,)).fetchall()
        if len(rows) > 100:
            raise ValueError('too many correction reviews')
        result, previous, requests = [], None, set()
        for sequence, row in enumerate(rows, 1):
            if row['sequence'] != sequence or row['previous_id'] != previous:
                raise ValueError('correction review chain broken')
            request_id = self._correction_uuid(row['request_id'])
            if request_id in requests:
                raise ValueError('duplicate correction review request')
            requests.add(request_id)
            if not isinstance(row['snapshot_json'], str):
                raise ValueError('correction review snapshot missing')
            snapshot = json.loads(row['snapshot_json'])
            if (not isinstance(snapshot, dict) or set(snapshot) != {'schema', 'relation', 'receipts'}
                    or snapshot['schema'] != 'receipt-correction-review-basis/1'
                    or snapshot['relation'] != basis['relation']
                    or not isinstance(snapshot['receipts'], list) or len(snapshot['receipts']) != 2
                    or [node['id'] for node in snapshot['receipts']] != [node['id'] for node in basis['receipts']]):
                raise ValueError('correction review refers to another relationship')
            for node in snapshot['receipts']:
                if set(node) != set(basis['receipts'][0]) or self._correction_fields(encoded(node['fields'])) != node['fields']:
                    raise ValueError('correction review fields malformed')
                current = next(item for item in basis['receipts'] if item['id'] == node['id'])
                if (type(node['row_version']) is not int or not 0 < node['row_version'] <= current['row_version']
                        or type(node['review_revision']) is not int or node['review_revision'] < 1
                        or any(node[k] != current[k] for k in ('sha256','byte_size','evidence_path'))):
                    raise ValueError('correction historical original basis invalid')
                self._correction_uuid(node['review_id'])
                self._correction_time(node['reviewed_at'])
                self._correction_text(node['reviewer_id'], 64)
                native = db.execute('SELECT receipt_id,revision,decision,CASE WHEN length(fields_json)<=? '
                    'THEN fields_json END AS fields_json,reviewed_at,reviewer_id FROM review_versions WHERE id=?',
                    (MAX_RECEIPT_FIELDS_CHARS, node['review_id'])).fetchone()
                if (native is None or native['receipt_id'] != node['id'] or native['revision'] != node['review_revision']
                        or native['decision'] != 'CONFIRMED' or self._correction_fields(native['fields_json']) != node['fields']
                        or native['reviewed_at'] != node['reviewed_at'] or native['reviewer_id'] != node['reviewer_id']):
                    raise ValueError('correction review has no native confirmation basis')
            actor, note = self._correction_text(row['actor_id'], 64), self._correction_text(row['note'], 1000)
            if len(note) < 8:
                raise ValueError('correction review note incomplete')
            request = {'relation_id': relation_id, 'request_id': request_id, 'expected_sequence': sequence-1,
                'basis_fingerprint': row['basis_fingerprint'], 'actor_id': actor, 'note': note}
            if (sha256(encoded(snapshot).encode('utf-8')).hexdigest() != row['basis_fingerprint']
                    or sha256(encoded(request).encode('utf-8')).hexdigest() != row['request_sha256']):
                raise ValueError('correction review digest mismatch')
            record = {'id': self._correction_uuid(row['id']), 'sequence': sequence, 'previous_id': previous,
                'request_id': request_id, 'request_sha256': row['request_sha256'],
                'basis_fingerprint': row['basis_fingerprint'], 'snapshot': snapshot,
                'created_at': self._correction_time(row['created_at']), 'actor_id': actor, 'note': note}
            result.append(record)
            previous = record['id']
        if len(encoded(result).encode('utf-8')) > remaining_bytes:
            raise ValueError('correction review byte budget exceeded')
        return result

    def read(self,kind,identifier):
        if kind=='contract':return self.contract(identifier)
        if kind=='receipt':return self.receipt(identifier)
        raise ValueError('请选择合同或财务发票。')

    def options(self,kind,query=''):
        items=[];notice=''
        if kind=='contract':
            rows=self.legal.list('contract')
            for row in rows:
                try:value=self.contract(row['id'])
                except (Conflict,Missing):continue
                if query.lower() in (value['label']+' '+value['party']+' '+value['id']).lower():items.append(value)
                if len(items)>=50:notice='最多显示 50 项，请填写名称或编号缩小范围。';break
        elif kind=='receipt':
            try:
                with self.finance() as db:
                    ids=db.execute("""SELECT r.id FROM receipts r JOIN review_versions v ON v.receipt_id=r.id
                      WHERE r.state='CONFIRMED' AND v.decision='CONFIRMED'
                      AND v.revision=(SELECT max(revision) FROM review_versions WHERE receipt_id=r.id)
                      AND (instr(lower(r.id),lower(?))>0 OR instr(lower(v.fields_json),lower(?))>0)
                      ORDER BY r.id LIMIT 51""",(query,query)).fetchall()
                    for row in ids[:50]:
                        try:items.append(self.receipt(row['id'],integrity=False,db=db))
                        except (Conflict,Missing):continue
                    if len(ids)>50:notice='最多显示 50 项，请填写开票方或发票号缩小范围。'
            except Conflict as exc:notice=str(exc)
        else:raise ValueError('请选择合同或财务发票。')
        return {'items':items,'notice':notice}
