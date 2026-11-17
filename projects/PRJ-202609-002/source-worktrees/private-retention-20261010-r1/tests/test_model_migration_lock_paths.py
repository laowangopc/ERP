"""Lock-link metadata simulation, no link creation or outside path access."""
from pathlib import Path
import stat
from types import SimpleNamespace

import pytest
from tests.test_model_settings_migration import installation,stopped,settings


@pytest.mark.parametrize('route',['preview','apply','standalone'])
def test_dangling_instance_lock_is_refused_before_open(installation,stopped,monkeypatch,route):
    root,_,_,_=installation
    revision=stopped.preview(root,settings())['revision']
    target=root/'state/instance.lock'
    original_lstat=Path.lstat;original_open=Path.open
    def lstat(path,*args,**kwargs):
        if path==target:return SimpleNamespace(st_mode=stat.S_IFLNK,st_file_attributes=0x400)
        return original_lstat(path,*args,**kwargs)
    def guarded_open(path,*args,**kwargs):
        if path==target:pytest.fail('Dangling link must be refused before attempting to open it')
        return original_open(path,*args,**kwargs)
    monkeypatch.setattr(Path,'lstat',lstat)
    monkeypatch.setattr(Path,'open',guarded_open)
    if route=='preview':
        with pytest.raises(ValueError):stopped.preview(root,settings())
    elif route=='apply':
        with pytest.raises(ValueError):stopped.apply(root,settings(),expected_revision=revision,confirm_cloud=True)
    else:
        import run
        original=run.os.path.lexists
        monkeypatch.setattr(run.os.path,'lexists',lambda path:True if Path(path)==target else original(path))
        with pytest.raises(ValueError):
            with run.instance_lock(root/'state'):pytest.fail('Must not acquire a dangling lock')
