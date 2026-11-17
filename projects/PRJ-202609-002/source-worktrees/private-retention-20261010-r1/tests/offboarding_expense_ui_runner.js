/* Run the real module and real workbench notice function, without a formatter shim. */
const fs=require('fs'),path=require('path'),vm=require('vm'),assert=require('assert');
const scenario=process.argv[2];
assert(['formatter-and-error','error-then-success'].includes(scenario));
const web=path.resolve(__dirname,'../web');
const main=fs.readFileSync(path.join(web,'app.js'),'utf8');
const begin=main.indexOf('function notice(message, error=false){');
const end=main.indexOf('\nasync function api(',begin);
assert(begin>=0&&end>begin);
let listener,html='',fail=false;
const nodes={'#notice':{textContent:'',className:''},'#detail':{open:true,scrollTop:12},
             '#dialog-error':{textContent:''}};
const check={items:[{id:'test-expense',title:'测试费用',code:'TEST-EXP',status_label:'待办结',
    ready:false,requested:'100.00',approved:'100.00',net:'0.00',remaining:'100.00',
    problems:['请先核对付款']}],notice:'工资、补偿、借款仍需另行核对'};
const context=vm.createContext({api:async()=>{if(fail)throw Error('private internals');return check},
    esc:String,summary:rows=>rows.map(row=>row.join(':')).join(';'),$:selector=>nodes[selector],
    openDialog:(_,body)=>{html=body;nodes['#dialog-error'].textContent='';nodes['#detail'].open=true},
    document:{addEventListener:(_,callback)=>{listener=callback}},
    state:{},refresh:async()=>{},showDetail:()=>{}});
vm.runInContext(main.slice(begin,end),context);
vm.runInContext(fs.readFileSync(path.join(web,'offboarding_expenses.js'),'utf8'),context);
const button={dataset:{expenseCheck:'test-employee'},isConnected:true,disabled:false};
const click=()=>listener({target:{closest:()=>button}});
(async()=>{
    if(scenario==='formatter-and-error'){
        await click();
        assert(html.includes('100.00 元')&&html.includes('0.00 元'));
        assert(html.includes('还有 1 笔报销')&&html.includes('打开原报销单'));
    }
    fail=true;await click();
    assert(nodes['#notice'].textContent.includes('重试'));
    assert(!nodes['#notice'].textContent.includes('private'));
    assert(nodes['#dialog-error'].textContent.includes('重试'));
    assert(!button.disabled);
    if(scenario==='error-then-success'){
        fail=false;await click();
        assert(html.includes('还有 1 笔报销'));
        assert.equal(nodes['#dialog-error'].textContent,'');
        assert.equal(nodes['#notice'].textContent,'','Successful expense retry retained the old page error');
        assert.notEqual(nodes['#notice'].className,'error');
        assert(!button.disabled);
    }
    console.log(JSON.stringify({state:'PASS',scenario,actual_module:true,actual_notice_function:true}));
})().catch(error=>{console.error(error.stack);process.exitCode=1});
