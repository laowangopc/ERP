"""The cloud model may use only three server-defined selected-case read schemas."""
import json
import re

DOMAINS=frozenset({'finance','legal','people','admin'})
HEX=re.compile(r'^[a-f0-9]{64}$')
CALL_ID=re.compile(r'^[A-Za-z0-9_.:-]{1,128}$')
FOCUSES=('next','missing','blockers','progress')


def unique(pairs):
    result={}
    for key,value in pairs:
        if key in result:raise ValueError('ambiguous object')
        result[key]=value
    return result


def arguments(domain,name,raw):
    if domain not in DOMAINS or name not in {domain+'.case_'+op for op in ('context','guidance','plan')}:
        raise ValueError('unapproved tool')
    if not isinstance(raw,str) or len(raw)>4096:raise ValueError('bounded arguments required')
    args=json.loads(raw,object_pairs_hook=unique)
    operation=name.rsplit('_',1)[1]
    expected=set() if operation=='context' else {'source_token','focus'} if operation=='guidance' else {'source_token'}
    if type(args) is not dict or set(args)!=expected:raise ValueError('unapproved arguments')
    if operation!='context' and (not isinstance(args['source_token'],str) or not HEX.fullmatch(args['source_token'])):
        raise ValueError('source required')
    if operation=='guidance' and args['focus'] not in FOCUSES:raise ValueError('focus required')
    return json.dumps(args,ensure_ascii=False,separators=(',',':'))


def calls(domain,value):
    if type(value) is not list or not 1<=len(value)<=3:raise ValueError('bounded calls required')
    clean=[];ids=set()
    for call in value:
        if (type(call) is not dict or set(call)!={'id','type','function'} or call['type']!='function'
                or not isinstance(call['id'],str) or not CALL_ID.fullmatch(call['id']) or call['id'] in ids
                or type(call['function']) is not dict or set(call['function'])!={'name','arguments'}):
            raise ValueError('unapproved call')
        ids.add(call['id']);func=call['function']
        clean.append({'id':call['id'],'type':'function','function':{
            'name':func['name'],'arguments':arguments(domain,func['name'],func['arguments'])}})
    return clean


def schemas(domain):
    if domain not in DOMAINS:raise ValueError('domain required')
    source={'type':'string','pattern':'^[a-f0-9]{64}$'}
    values={
        'context':{},
        'guidance':{'source_token':source,'focus':{'type':'string','enum':list(FOCUSES)}},
        'plan':{'source_token':source},
    }
    return [{'type':'function','function':{'name':domain+'.case_'+op,
        'description':'Read only the one human-selected case. No originals, approval or business write.',
        'parameters':{'type':'object','properties':fields,'required':list(fields),'additionalProperties':False}}}
        for op,fields in values.items()]


def payload(domain,messages,max_tokens,model):
    if type(max_tokens) is not int or not 1<=max_tokens<=1024 or type(messages) is not list or not 1<=len(messages)<=512:
        raise ValueError('bounded request required')
    cleaned=[];pending=set();used=set()
    for item in messages:
        if type(item) is not dict:raise ValueError('message required')
        role=item.get('role');content=item.get('content')
        if role=='tool':
            if (set(item)!={'role','tool_call_id','content'} or not isinstance(content,str)
                    or not isinstance(item['tool_call_id'],str) or item['tool_call_id'] not in pending):
                raise ValueError('unpaired result')
            pending.remove(item['tool_call_id']);cleaned.append(dict(item));continue
        if pending:raise ValueError('missing tool results')
        if role in {'system','user'}:
            if set(item)!={'role','content'} or not isinstance(content,str) or not content:raise ValueError('text required')
            cleaned.append(dict(item));continue
        if role!='assistant' or not set(item).issubset({'role','content','tool_calls'}):raise ValueError('role refused')
        if content is not None and not isinstance(content,str):raise ValueError('text required')
        tool_calls=calls(domain,item['tool_calls']) if 'tool_calls' in item else []
        if not content and not tool_calls:raise ValueError('empty assistant')
        for call in tool_calls:
            if call['id'] in used:raise ValueError('duplicate call id')
            used.add(call['id']);pending.add(call['id'])
        cleaned.append({'role':'assistant','content':content,**({'tool_calls':tool_calls} if tool_calls else {})})
    if pending:raise ValueError('unresolved tool result')
    return {'model':model,'messages':cleaned,'tools':schemas(domain),'parallel_tool_calls':False,
            'temperature':0,'max_tokens':max_tokens,'stream':False}


def response(domain,value,api_key):
    choices=value['choices']
    if type(choices) is not list or len(choices)!=1:raise ValueError('one result required')
    choice=choices[0];message=choice['message'];finish=choice['finish_reason']
    if type(message) is not dict or message.get('role')!='assistant' or message.get('function_call'):
        raise ValueError('assistant required')
    content=message.get('content')
    if content is not None and (not isinstance(content,str) or len(content)>8000):raise ValueError('bounded answer required')
    tool_calls=calls(domain,message['tool_calls']) if message.get('tool_calls') else []
    if (not content and not tool_calls or finish not in {'stop','tool_calls'}
            or (finish=='tool_calls')!=bool(tool_calls)):
        raise ValueError('complete result required')
    clean={'role':'assistant','content':content,**({'tool_calls':tool_calls} if tool_calls else {})}
    if api_key in json.dumps(clean,ensure_ascii=False):raise ValueError('credential echo refused')
    return clean,finish
