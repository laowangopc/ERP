"""Explicit, read-only wiring to the separately governed company retriever.

Never starts that service, builds an index, changes source permissions, sends a
model request or reads credentials. Disabled legacy installations stay disabled.
"""
import argparse
import ctypes
import json
import os
from pathlib import Path
import sys

BASE=Path(__file__).absolute().parents[1]
if str(BASE) not in sys.path:sys.path.insert(0,str(BASE))
from agents.knowledge import KnowledgeGateway,_loopback_origin
from fastapi import HTTPException

SETTINGS=frozenset({'knowledge_enabled','knowledge_origin','knowledge_source_root'})


def _source(value):
    if not isinstance(value,str) or not value or not Path(value).is_absolute():
        raise ValueError('Explicit absolute company source root required.')
    path=Path(os.path.abspath(value))
    if os.name=='nt':
        if path.drive.startswith('\\\\'):raise ValueError('Use the ordinary local company directory on the center.')
        get_drive=ctypes.windll.kernel32.GetDriveTypeW
        get_drive.argtypes=[ctypes.c_wchar_p];get_drive.restype=ctypes.c_uint
        if get_drive(str(path.anchor))!=3:raise ValueError('Use an ordinary local center drive for the governed source root.')
    if path==path.parent or not path.is_dir():raise ValueError('Company source root is unavailable.')
    for part in (path,*path.parents):
        info=part.lstat()
        if getattr(info,'st_file_attributes',0)&0x400 or part.is_symlink():
            raise ValueError('Linked company source path refused.')
    # A service account must not depend on an interactive mapped drive or UNC
    # connection. On the center, configure its ordinary local company directory.
    return path


def validate(root,config):
    if type(config) is not dict:raise ValueError('Knowledge configuration must be an object.')
    if any(not isinstance(key,str) for key in config):raise ValueError('Knowledge configuration keys must be strings.')
    supplied={key for key in config if key.startswith('knowledge_')}
    if supplied-SETTINGS:raise ValueError('Unknown or private knowledge configuration field.')
    enabled=config.get('knowledge_enabled',False)
    if type(enabled) is not bool:raise ValueError('Knowledge enablement must be explicitly boolean.')
    if not enabled:
        if supplied-{'knowledge_enabled'}:raise ValueError('Knowledge options require explicit enablement.')
        return dict(knowledge_enabled=False)
    if config.get('mode')!='production':raise ValueError('Governed company knowledge requires explicit production mode.')
    origin=config.get('knowledge_origin')
    if not isinstance(origin,str):raise ValueError('Explicit knowledge origin required.')
    _loopback_origin(origin)
    port=int(origin.rsplit(':',1)[1])
    if port in {config.get(k) for k in ('portal_port','finance_port','portal_backend','finance_backend')}:
        raise ValueError('Knowledge service cannot point at an application or ingress port.')
    source=_source(config.get('knowledge_source_root'))
    install=Path(os.path.abspath(root))
    if source==install or source.is_relative_to(install):
        raise ValueError('Governed company knowledge must remain separate from installation and business data.')
    try:KnowledgeGateway(origin,source)._catalog()
    except (HTTPException,OSError,ValueError,UnicodeError):
        raise ValueError('Current company knowledge registration cannot be verified; no source was changed.') from None
    return dict(knowledge_enabled=True,knowledge_origin=origin,knowledge_source_root=str(source))


def arguments(root,config):
    value=validate(root,config)
    if not value['knowledge_enabled']:return []
    return ['--knowledge-url',value['knowledge_origin'],'--knowledge-root',value['knowledge_source_root']]


def main():
    parser=argparse.ArgumentParser(description='Read-only company knowledge configuration check; no model or retriever request.')
    parser.add_argument('--root',required=True)
    parser.add_argument('--origin',required=True)
    parser.add_argument('--source-root',required=True)
    for name in ('portal-port','finance-port','portal-backend','finance-backend'):
        parser.add_argument('--'+name,type=int,required=True)
    args=parser.parse_args()
    try:
        config=dict(mode='production',knowledge_enabled=True,knowledge_origin=args.origin,knowledge_source_root=args.source_root,
            **{name:getattr(args,name) for name in ('portal_port','finance_port','portal_backend','finance_backend')})
        value=validate(args.root,config)
        # ASCII JSON survives Windows PowerShell 5.1 native-pipeline code pages;
        # ConvertFrom-Json restores the exact Unicode source path.
        print(json.dumps(value,ensure_ascii=True,sort_keys=True));return 0
    except (ValueError,OSError,UnicodeError):
        print(json.dumps(dict(status='refused',message='Knowledge configuration was not accepted. Preserve the current installation and verify the governed local sources.')))
        return 2


if __name__=='__main__':raise SystemExit(main())
