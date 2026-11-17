"""Loopback-only, synthetic OIDC/Core fixture, never an identity platform.

The browser explicitly chooses a fictional role. This deliberately offers no
real authentication, published application policy or production permission.
Actual business Authlib PKCE/nonce/JWKS validation remains unchanged.
"""
import base64
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import re
import secrets
from threading import RLock
import time
from urllib.parse import urlencode

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

MARKER = 'prj002-office-synthetic-demo/1\n'
ACCOUNTS = {
    'admin': {'displayName': '虚构管理员', 'roles': ['ADMIN']},
    'employee': {'displayName': '测试经办人甲（虚构）', 'roles': ['BUSINESS_USER']},
    'employee2': {'displayName': '测试经办人乙（虚构）', 'roles': ['BUSINESS_USER']},
    'reviewer': {'displayName': '虚构审批人', 'roles': ['REVIEWER']},
    'finance': {'displayName': '虚构财务登记人', 'roles': ['OPERATOR']},
}


def b64(value):return base64.urlsafe_b64encode(value).decode().rstrip('=')


def regular(path, max_bytes):
    if (not path.is_file() or path.is_symlink() or path.stat().st_nlink!=1 or
            getattr(path.stat(), 'st_file_attributes', 0)&0x400 or path.stat().st_size>max_bytes):
        raise ValueError('Synthetic fixture file must be small and ordinary')


def create_fixture(root, issuer, workbench):
    root = Path(root)
    regular(root/'OFFICE_SYNTHETIC_DEMO', 128)
    if (root/'OFFICE_SYNTHETIC_DEMO').read_text(encoding='utf-8')!=MARKER or (
            root/'REAL_DATA').exists() or (root/'data/REAL_DATA').exists():
        raise ValueError('This fixture cannot use real data')
    if not re.fullmatch(r'http://127\.0\.0\.1:[1-9][0-9]{3,4}', issuer) or not re.fullmatch(
            r'http://127\.0\.0\.1:[1-9][0-9]{3,4}', workbench):
        raise ValueError('Explicit loopback-only fixture origins required')
    account_path = root/'state/demo-identities.json'
    key_path = root/'secrets/demo-oidc-key.pem'
    account_path.parent.mkdir(parents=True, exist_ok=True); key_path.parent.mkdir(parents=True, exist_ok=True)
    if not account_path.exists():
        with account_path.open('x', encoding='utf-8') as file:
            json.dump({'schema': 'synthetic-directory/1', 'accounts': {key: value|{'enabled': True} for key, value in ACCOUNTS.items()}}, file, ensure_ascii=False, indent=2)
    if not key_path.exists():
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        with key_path.open('xb') as file:file.write(key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    regular(key_path, 8192)
    key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    numbers = key.public_key().public_numbers()
    kid = sha256(key.public_key().public_bytes(serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest()[:16]
    jwk = {'kty': 'RSA', 'use': 'sig', 'alg': 'RS256', 'kid': kid,
        'n': b64(numbers.n.to_bytes((numbers.n.bit_length()+7)//8, 'big')),
        'e': b64(numbers.e.to_bytes((numbers.e.bit_length()+7)//8, 'big'))}
    client_id = 'prj002-local-synthetic-demo'; tenant_id = 'prj002-synthetic-demo'
    callback = workbench+'/api/identity/callback'
    tickets, codes, tokens, lock = {}, {}, {}, RLock()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1', 'localhost'])

    def accounts():
        regular(account_path, 16384)
        data = json.loads(account_path.read_text(encoding='utf-8'))
        if data.get('schema')!='synthetic-directory/1' or set(data.get('accounts', {}))!=set(ACCOUNTS):
            raise ValueError('Synthetic identity fixture changed shape')
        for value in data['accounts'].values():
            if (not isinstance(value,dict) or type(value.get('enabled')) is not bool or
                    not isinstance(value.get('displayName'),str) or not 1<=len(value['displayName'])<=160 or
                    not isinstance(value.get('roles'),list) or not value['roles'] or
                    not all(isinstance(role,str) for role in value['roles']) or len(value['roles'])!=len(set(value['roles'])) or
                    not set(value['roles'])<={'ADMIN','OPERATOR','REVIEWER','BUSINESS_USER','BUILDER','READER'}):
                raise ValueError('Invalid synthetic account controls')
        return data['accounts']

    def prune():
        now = time.time()
        for mapping in (tickets, codes, tokens):
            for token in list(mapping):
                if mapping[token]['expires']<now:del mapping[token]
        if sum(map(len, (tickets,codes,tokens)))>1000:
            raise HTTPException(429, '演示登录请求过多，请稍后重试。')

    async def form(request):
        raw = await request.body()
        if len(raw)>8192:raise HTTPException(413, '演示请求过大。')
        from urllib.parse import parse_qsl
        try:pairs = parse_qsl(raw.decode('ascii'), strict_parsing=True, keep_blank_values=True, max_num_fields=20)
        except (UnicodeError,ValueError):raise HTTPException(400, '演示表单格式不正确。') from None
        if len({key for key,value in pairs})!=len(pairs):raise HTTPException(400, '重复字段。')
        return dict(pairs)

    def jwt(claims):
        message = (b64(json.dumps({'alg':'RS256','typ':'JWT','kid':kid}, separators=(',',':')).encode())+'.'+
            b64(json.dumps(claims, separators=(',',':')).encode())).encode()
        return message.decode()+'.'+b64(key.sign(message, padding.PKCS1v15(), hashes.SHA256()))

    @app.middleware('http')
    async def private_headers(request, call_next):
        response = await call_next(request)
        # A no-referrer navigation form POST serializes Origin as "null" in
        # browsers. Keep only the origin as referrer (no path/query), while
        # preserving the strict exact-Origin check on the one-use login form.
        response.headers.update({'Cache-Control':'no-store', 'Referrer-Policy':'strict-origin',
            'X-Content-Type-Options':'nosniff', 'Content-Security-Policy':"default-src 'none'; form-action 'self' "+workbench+"; frame-ancestors 'none'"})
        return response

    @app.get('/health')
    def health():return {'schema':'synthetic-identity-fixture/1', 'mode':'synthetic-only', 'real_authentication':False}

    @app.get('/.well-known/openid-configuration')
    def metadata():
        return {'issuer':issuer, 'authorization_endpoint':issuer+'/authorize', 'token_endpoint':issuer+'/token',
            'jwks_uri':issuer+'/jwks', 'response_types_supported':['code'], 'grant_types_supported':['authorization_code'],
            'subject_types_supported':['public'], 'id_token_signing_alg_values_supported':['RS256'],
            'token_endpoint_auth_methods_supported':['none'], 'code_challenge_methods_supported':['S256'],
            'scopes_supported':['openid','profile','email']}

    @app.get('/jwks')
    def jwks():return {'keys':[jwk]}

    @app.get('/authorize', response_class=HTMLResponse)
    def authorize(request:Request):
        values = dict(request.query_params)
        if (len(values)!=len(request.query_params.multi_items()) or values.get('client_id')!=client_id or
                values.get('redirect_uri')!=callback or values.get('response_type')!='code' or
                values.get('code_challenge_method')!='S256' or not re.fullmatch(r'[A-Za-z0-9_-]{43}',values.get('code_challenge','')) or
                not 8<=len(values.get('state',''))<=1024 or not 8<=len(values.get('nonce',''))<=1024 or
                'openid' not in values.get('scope','').split()):
            raise HTTPException(400, '仅接受本机工作台的授权码/PKCE 演示请求。')
        ticket = secrets.token_urlsafe(32)
        with lock:prune(); tickets[ticket] = {'expires':time.time()+120, 'request':values}
        options = ''.join('<option value="'+name+'">'+escape(value['displayName'])+'</option>' for name,value in accounts().items() if value['enabled'])
        return '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>仅虚构身份演示</title><h1>选择虚构角色</h1><p>这是本地测试替身，没有真实账号认证，也不代表公司平台或生产权限。只能使用虚构资料。</p><form method="post" action="/authorize"><input type="hidden" name="ticket" value="'+escape(ticket)+'"><label>演示身份<select name="account">'+options+'</select></label><button>以此虚构身份进入工作台</button></form></html>'

    @app.post('/authorize')
    async def choose(request:Request):
        if request.headers.get('origin')!=issuer:raise HTTPException(403, '请在本机演示登录页操作。')
        data = await form(request)
        with lock:
            prune(); ticket = tickets.pop(data.get('ticket'), None)
            if not ticket:raise HTTPException(400, '演示登录已过期，请重新从工作台进入。')
            account = accounts().get(data.get('account'))
            if not account or not account['enabled']:raise HTTPException(403, '演示身份已停用。')
            code = secrets.token_urlsafe(32)
            codes[code] = {'expires':time.time()+60, 'request':ticket['request'], 'account':data['account']}
        return RedirectResponse(callback+'?'+urlencode({'code':code,'state':ticket['request']['state'],'iss':issuer}), status_code=303)

    @app.post('/token')
    async def exchange(request:Request):
        data = await form(request)
        with lock:
            prune(); saved = codes.pop(data.get('code'), None)
            if (not saved or data.get('grant_type')!='authorization_code' or data.get('client_id')!=client_id or
                    data.get('redirect_uri')!=callback or not re.fullmatch(r'[A-Za-z0-9._~-]{43,128}',data.get('code_verifier','')) or
                    not secrets.compare_digest(b64(sha256(data['code_verifier'].encode()).digest()),saved['request']['code_challenge'])):
                return JSONResponse({'error':'invalid_grant'},status_code=400)
            if not accounts()[saved['account']]['enabled']:return JSONResponse({'error':'invalid_grant'},status_code=400)
            access = secrets.token_urlsafe(32); now = int(time.time())
            tokens[access] = {'expires':now+3600,'account':saved['account']}
            claims = {'iss':issuer,'sub':'synthetic-subject:'+saved['account'],'aud':client_id,'iat':now,'exp':now+3600,
                'auth_time':now,'nonce':saved['request']['nonce'], 'at_hash':b64(sha256(access.encode()).digest()[:16])}
            return {'access_token':access,'token_type':'Bearer','expires_in':3600,'scope':'openid profile email','id_token':jwt(claims)}

    @app.get('/api/me')
    def me(request:Request):
        authorization = request.headers.get('authorization','')
        if not authorization.startswith('Bearer '):raise HTTPException(401, 'Synthetic bearer required')
        with lock:
            prune(); token = tokens.get(authorization[7:])
            if not token:raise HTTPException(401, 'Synthetic token expired')
            profile = accounts()[token['account']]
            if not profile['enabled']:raise HTTPException(403, 'Synthetic identity disabled')
            return {'issuer':issuer,'tenantId':tenant_id,'subject':'synthetic:'+token['account'],
                'externalSubject':'synthetic-subject:'+token['account'],'enabled':True,
                'displayName':profile['displayName'],'roles':profile['roles']}
    return app
