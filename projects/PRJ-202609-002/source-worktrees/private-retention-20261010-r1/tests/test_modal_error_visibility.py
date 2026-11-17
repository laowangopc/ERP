"""Isolated notice logic regression; real clipped-modal proof is tested separately in Chromium."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

APP = Path(__file__).resolve().parents[1] / 'web' / 'app.js'
SCRIPT = r'''
const fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync(process.argv[1],'utf8'),options=JSON.parse(process.argv[2]);
const start=source.indexOf('function notice('),opening=source.indexOf('{',start);
if(start<0||opening<0)throw new Error('Expected the actual shared notice function.');
let count=0,end=-1;
for(let cursor=opening;cursor<source.length;cursor++){
  if(source[cursor]==='{')count++;
  if(source[cursor]==='}'&&--count===0){end=cursor+1;break;}
}
if(end<0)throw new Error('Shared notice function incomplete.');
const nodes={'#notice':{textContent:'before',className:'before'},
  '#detail':{open:options.open,scrollTop:options.scroll},'#dialog-error':{textContent:'old-alert'},
  '#dialog-body':{innerHTML:'untouched-form'},'#retained-note':{value:'typed-note'},
  '#retained-evidence':{value:'typed-evidence'},'#retained-confirmation':{checked:true}};
const context={$:selector=>{if(!(selector in nodes))throw new Error('Unexpected DOM access '+selector);return nodes[selector];}};
vm.createContext(context);vm.runInContext(source.slice(start,end),context);
for(let repeat=0;repeat<options.repeat;repeat++){
  nodes['#detail'].scrollTop=options.scroll;context.notice('test-error-or-notice',options.error);
}
process.stdout.write(JSON.stringify(nodes));
'''


@pytest.mark.parametrize('opened,error,scroll,repeat', [
    (True, True, 629, 1), (True, True, 0, 1), (False, True, 629, 1),
    (True, False, 629, 1), (False, False, 629, 1), (True, True, 629, 2),
], ids=['open-error-scrolled', 'open-error-at-top', 'closed-error',
        'open-success', 'closed-success', 'repeated-open-error'])
def test_shared_notice_preserves_form_and_exposes_only_open_error(opened, error, scroll, repeat):
    node=shutil.which('node')
    assert node, 'The development UI regression requires Node.js, not a production dependency.'
    result=subprocess.run([node, '-e', SCRIPT, str(APP), json.dumps(
        {'open':opened,'error':error,'scroll':scroll,'repeat':repeat})],
        capture_output=True, text=True, encoding='utf-8', timeout=15)
    assert result.returncode==0, result.stderr
    nodes=json.loads(result.stdout)
    assert nodes['#notice']=={'textContent':'test-error-or-notice','className':'error' if error else ''}
    assert nodes['#dialog-error']['textContent']==('test-error-or-notice' if opened and error else 'old-alert')
    assert nodes['#detail']['scrollTop']==(0 if opened and error else scroll)
    assert nodes['#detail']['open'] is opened
    assert nodes['#dialog-body']['innerHTML']=='untouched-form'
    assert nodes['#retained-note']['value']=='typed-note'
    assert nodes['#retained-evidence']['value']=='typed-evidence'
    assert nodes['#retained-confirmation']['checked'] is True
