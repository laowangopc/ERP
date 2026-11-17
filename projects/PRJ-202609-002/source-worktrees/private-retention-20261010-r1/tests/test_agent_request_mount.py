"""Actual mount with connection-aware selector ports; browser remains the DOM gate."""
from pathlib import Path
import os
import json
import subprocess

ROOT=Path(__file__).resolve().parents[1]
MOUNT_SCRIPT=r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8');
const start=source.indexOf('  function mount(options){'),end=source.indexOf('\n  function answer(',start);
assert.ok(start>0&&end>start);
class Element {
 constructor(tag,id=''){this.tagName=tag.toUpperCase();this.id=id;this.children=[];this.parentNode=null;this.open=false;}
 get isConnected(){return this===root||!!this.parentNode?.isConnected;}
 detach(){if(this.parentNode){const a=this.parentNode.children;a.splice(a.indexOf(this),1);this.parentNode=null;}}
 append(...nodes){for(const n of nodes){n.detach();n.parentNode=this;this.children.push(n);}}
 prepend(...nodes){for(const n of [...nodes].reverse()){n.detach();n.parentNode=this;this.children.unshift(n);}}
 before(node){assert.ok(this.parentNode);node.detach();const p=this.parentNode;node.parentNode=p;p.children.splice(p.children.indexOf(this),0,node);}
 setAttribute(name,value){this[name]=value;}
 closest(selector){assert.equal(selector,'section.panel');let n=this;while(n&&n!==panel)n=n.parentNode;return n;}
 querySelector(selector){for(const n of this.children){if(selector[0]==='#'?n.id===selector.slice(1):n.tagName===selector.toUpperCase())return n;const found=n.querySelector(selector);if(found)return found;}return null;}
}
const root=new Element('body'),main=new Element('div'),legacy=new Element('section'),panel=new Element('section');
const form=new Element('form','agent-form'),workflow=new Element('form','agent-workflow-form');
const matching=new Element('form','agent-workflow-suggest-form'),status=new Element('p','agent-workflow-suggest-status'),result=new Element('div','agent-workflow-suggest-result');
root.append(main,legacy,panel);legacy.append(form,new Element('div','agent-intent-result'),new Element('div','agent-result'));
panel.append(new Element('h2'),matching,status,result,workflow);
const ctx={epoch:0,scope:'',working:false,preparedCommand:null,created:null,seeded:'',owner:null,refs:[],main,legacy,
 state:{csrf:'synthetic-csrf',navigationGeneration:1},readRefs:()=>[],current:()=>({domain:'people',case_id:''}),
 q:selector=>root.querySelector(selector),document:{createElement:tag=>new Element(tag)}};
ctx.onContext=()=>ctx.owner.host.append(ctx.owner.flow);
vm.runInNewContext(source.slice(start,end)+'\nmount({main,legacyPanel:legacy,legacyDetails:{hidden:false}});',ctx);
const refine=root.querySelector('#agent-request-refine');
assert.ok(refine,'detaching the panel must not make the refinement form undiscoverable');
assert.equal(refine.open,false);assert.equal(matching.parentNode,refine);assert.equal(status.parentNode,refine);assert.equal(result.parentNode,refine);
assert.ok(refine.isConnected&&workflow.isConnected);
process.stdout.write(JSON.stringify({state:'PASS',scope:'actual-production-mount-with-connected-selector-ports'}));
'''

def test_actual_mount_captures_refinement_before_detaching_its_panel():
    node=Path(os.environ['PRJ002_TEST_NODE_EXECUTABLE'])
    result=subprocess.run([str(node),'-e',MOUNT_SCRIPT,str(ROOT/'web/agent_request.js')],
        capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)==dict(state='PASS',scope='actual-production-mount-with-connected-selector-ports')
