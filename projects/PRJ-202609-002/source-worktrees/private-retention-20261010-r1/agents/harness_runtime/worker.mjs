/** Private bounded stdin/stdout bridge. Never a web server or profile loader. */
import {createCaseSession} from './session.mjs';
let input='',session=null,initializing=false,active=null,closing=false,capability='';
const output=value=>{
  const line=JSON.stringify(value);
  if(Buffer.byteLength(line)>1024*1024||capability&&line.includes(capability))
    throw new Error('Private bridge output rejected');
  process.stdout.write(line+'\n');
};
async function close(){if(closing)return;closing=true;await session?.dispose();process.exit(0);}
async function receive(line){
  let body;try{body=JSON.parse(line);}catch{return close();}
  if(!body||typeof body!=='object'||Array.isArray(body))return close();
  try{
    if(body.op==='init'){
      if(session||initializing||closing)return close();initializing=true;capability=body.config?.token??'';
      session=await createCaseSession(body.config);initializing=false;output({type:'ready',id:'init'});return;
    }
    if(body.op==='close')return close();
    if(!session||initializing||closing)return close();
    if(body.op==='cancel'){session.cancel();return;}
    if(body.op!=='ask'||active||typeof body.id!=='string'||body.id.length>128)return close();
    active=body.id;
    try{const result=await session.ask(body.question);output({type:'turn',id:body.id,result});}
    catch{output({type:'turn',id:body.id,result:{status:'error'}});}
    finally{active=null;}
  }catch{try{output({type:'unavailable',id:'init'});}finally{await close();}}
}
process.stdin.setEncoding('utf8');
process.stdin.on('data',chunk=>{
  input+=chunk;if(Buffer.byteLength(input)>1024*1024)return void close();
  let index;while((index=input.indexOf('\n'))>=0){const line=input.slice(0,index);input=input.slice(index+1);void receive(line);}
});
process.stdin.on('end',()=>void close());process.stdin.on('error',()=>void close());
process.on('uncaughtException',()=>void close());process.on('unhandledRejection',()=>void close());
