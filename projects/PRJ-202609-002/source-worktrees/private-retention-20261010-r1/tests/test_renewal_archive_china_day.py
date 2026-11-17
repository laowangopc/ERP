"""Offline renewal stop dates use the same China business day as native actions."""
from datetime import datetime

import pytest


@pytest.mark.parametrize('recorded_at,allowed', [
    ('2026-09-13T15:59:59+00:00',False),
    ('2026-09-13T16:00:00+00:00',True),
    ('2026-09-13T23:59:59+00:00',True),
    ('2026-09-14T00:00:00+00:00',True),
    ('2026-09-14T15:59:59+00:00',True),
    ('2026-09-14T00:00:00+08:00',True),
    ('2026-09-13T23:59:59+08:00',False),
    ('2026-09-14T01:00:00+09:00',True),
    ('2026-09-14T07:00:00+14:00',True),
    ('2026-09-14T00:00:00+14:00',False),
])
def test_stop_archive_compares_recorded_instant_in_china_business_day(client,tmp_path,monkeypatch,recorded_at,allowed):
    from people_domain import renewals
    from tests.test_renewal_linked_workflow import completed,BASE
    from core.renewal_archive_verify import verify
    # Native APIs still check stopped_on against the explicit test business day.
    # Committed sequence proves chronology even when events share an instant.
    datetime.fromisoformat(recorded_at)
    original_stamp=renewals.stamp
    def fixed_stamp(*args,**values):
        event=original_stamp(*args,**values);event['at']=recorded_at;return event
    monkeypatch.setattr(renewals,'stamp',fixed_stamp)
    native,flow=completed(client,branch='stop')
    assert native['data']['status']=='stopped' and native['data']['periods'][0]['renewal']['result']['stopped_on']=='2026-09-14'
    response=client.get(BASE+'/cases/'+flow['id']+'/archive');assert response.status_code==200,response.text
    path=tmp_path/'synthetic-stop-cycle.zip';path.write_bytes(response.content)
    if allowed:
        assert verify(path)['result']=='PASS'
    else:
        with pytest.raises(ValueError,match='Stop or account closure is not recorded'):
            verify(path)
