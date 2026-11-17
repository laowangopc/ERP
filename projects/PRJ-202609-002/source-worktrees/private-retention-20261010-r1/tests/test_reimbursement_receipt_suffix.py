"""Opaque native evidence must remain openable when exported, without renaming originals."""
from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile

import pytest

from core.store import Conflict


@pytest.mark.parametrize('mime,suffix', [('application/pdf','.pdf'),('image/png','.png'),('image/jpeg','.jpg')])
def test_archive_suffix_uses_validated_receipt_media_not_storage_filename(mime,suffix):
    from finance_operations import reimbursements
    assert reimbursements._receipt_suffix(mime)==suffix


@pytest.mark.parametrize('mime', [None,'','text/html','application/octet-stream','APPLICATION/PDF','image/tiff','../../payload.pdf'])
def test_unknown_or_malformed_receipt_media_cannot_choose_archive_extension(mime):
    from finance_operations import reimbursements
    with pytest.raises(Conflict):
        reimbursements._receipt_suffix(mime)


def test_native_opaque_pdf_archive_retains_bytes_and_pdf_extension(client,setup):
    from sqlalchemy.orm import Session
    from finance_receipts.persistence.models import Receipt
    from tests.test_purchase_references import receipt_fixture
    from tests import test_reimbursements as exp
    engine,identifier,fields,source=receipt_fixture(setup[2],total=10000)
    try:
        # Native ingestion stores evidence by opaque digest; old fixtures had .pdf.
        opaque=source.with_suffix('')
        assert source.is_relative_to(setup[2]/'finance') and not opaque.exists()
        assert not source.is_symlink() and not source.parent.is_symlink()
        original=source.read_bytes();opaque.write_bytes(original)
        with Session(engine) as session:
            row=session.get(Receipt,identifier)
            row.evidence_path=opaque.relative_to(setup[2]/'finance').as_posix()
            session.commit()
        line=exp.facts()['lines'][0]
        line.update(receipt_id=identifier,exception_reason='',merchant='测试供应商甲')
        row=exp.close(client,exp.paid(client,exp.approve(client,exp.submitted(client,lines=[line]))))
        response=client.get(exp.BASE+'/'+row['id']+'/archive')
        assert response.status_code==200,response.text
        with ZipFile(BytesIO(response.content)) as archive:
            expected='receipts/'+identifier+'.pdf'
            assert archive.read(expected)==original
            assert 'receipts/'+identifier not in archive.namelist()
            manifest=json.loads(archive.read('manifest.json'))
            assert manifest['files'][expected]=={'size':len(original),'sha256':sha256(original).hexdigest()}
        assert opaque.read_bytes()==original and source.read_bytes()==original
        assert exp.detail(client,row)['closed_current']
        with Session(engine) as session:
            assert session.get(Receipt,identifier).evidence_path==opaque.relative_to(setup[2]/'finance').as_posix()
    finally:
        engine.dispose()
