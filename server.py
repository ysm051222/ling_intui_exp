#!/usr/bin/env python3
"""Local pilot collector, Python 3.10+. No external dependencies."""
import argparse
import hmac
import json
import os
import re
import secrets
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

VERSION = 'ko-embedded-scalars-pilot-1.0.0'
UI = 'plain-record-1'
ROOT = Path(__file__).resolve().parent
LOCK = threading.Lock()
MAX_BODY = 128 * 1024
NAMES = ['건우', '강래', '윤서', '예준', '세진']
LEX = ['alpha', 'beta']
CTX = ['c0', 'c1']
WORLDS = ['W0', 'WL', 'W+', 'W-']
WORD = {'alpha': '일부를', 'beta': '몇 개를'}
CONTEXT = {'c0': '이번에는 문제를 풀었는지만 확인하는 중입니다.', 'c1': '이번에는 문제를 다 풀었는지도 확인하는 중입니다.'}
PROFILES = {'W0': [6, 0, 0], 'WL': [3, 6, 0], 'W+': [3, 0, 0], 'W-': [3, 3, 0]}
SUBJECTS = ['수학', '과학', '영어', '사회']
ANSWERS = ['yes', 'no', 'unsure']
ID_RE = re.compile(r'^[A-Za-z0-9_-]{10,80}$')

def valid_date(v):
    if not isinstance(v, str) or len(v) > 35:
        return False
    try:
        return datetime.fromisoformat(v.replace('Z', '+00:00')).tzinfo is not None
    except ValueError:
        return False

def target_text(block, lex, anchor, name):
    if block == 'main':
        return f'자기에게 주어진 문제 중 {WORD[lex]} 푼 학생은 딱 한 명이다.'
    if block == 'calibration':
        josa = '은' if (ord(name[-1]) - 0xAC00) % 28 else '는'
        return f'{name}{josa} 자기에게 주어진 문제 중 {WORD[lex]} 풀었다.'
    return ('자기에게 주어진 문제를 한 문제 이상 푼 학생은 딱 한 명이다.' if anchor == 'lower'
            else '자기에게 주어진 문제를 한 문제 이상 풀었지만 전부 풀지는 못한 학생은 딱 한 명이다.')

def clean_session(s):
    """Validate full factorial, completed answers, exact stimulus strings; whitelist stored data."""
    if not isinstance(s, dict):
        raise ValueError('Session object required')
    if (s.get('version') != VERSION or s.get('ui_variant') != UI or s.get('language') != 'ko'
            or s.get('complete') is not True or s.get('index') != 28 or s.get('stage') != 'complete'
            or not isinstance(s.get('id'), str) or not ID_RE.fullmatch(s['id'])
            or type(s.get('list')) is not int or not 0 <= s['list'] <= 15
            or type(s.get('list_forced')) is not bool
            or s.get('order') not in ['main-first', 'calibration-first']
            or not valid_date(s.get('consented_at')) or not valid_date(s.get('completed_at'))
            or not isinstance(s.get('trials'), list) or len(s['trials']) != 28):
        raise ValueError('Invalid session metadata')
    blocks = (['main'] * 16 + ['calibration'] * 8 if s['order'] == 'main-first'
              else ['calibration'] * 8 + ['main'] * 16) + ['anchor'] * 4
    seen = set()
    trials = []
    for i, t in enumerate(s['trials']):
        if not isinstance(t, dict) or t.get('trial') != i+1 or t.get('block') != blocks[i]:
            raise ValueError('Invalid trial sequence')
        block, lex, ctx, w, a = (t[k] for k in ['block', 'lex', 'context', 'world', 'anchor'])
        if block == 'main':
            if lex not in LEX or ctx not in CTX or w not in WORLDS or a is not None:
                raise ValueError('Invalid main condition')
            cell = LEX.index(lex)*8 + CTX.index(ctx)*4 + WORLDS.index(w)
            n, expected = 16, PROFILES[w]
        elif block == 'calibration':
            if lex not in LEX or ctx not in CTX or w not in ['full', 'partial'] or a is not None:
                raise ValueError('Invalid calibration condition')
            cell = LEX.index(lex)*4 + CTX.index(ctx)*2 + ['full','partial'].index(w)
            n, expected = 8, [6 if w == 'full' else 3]
        else:
            if lex is not None or ctx is not None or a not in ['lower','upper'] or w not in ['W0','WL']:
                raise ValueError('Invalid anchor condition')
            cell = ['lower','upper'].index(a)*2 + ['W0','WL'].index(w)
            n, expected = 4, PROFILES[w]
        family = (cell+s['list']) % n
        topic = SUBJECTS[(family//4+family%4)%4]+' 연습 문제'
        if (block, cell) in seen or t.get('cell') != cell or t.get('family') != family or t.get('topic') != topic:
            raise ValueError('Invalid factorial cell or list')
        seen.add((block, cell))
        rows = t.get('rows')
        if not isinstance(rows, list) or len(rows) != len(expected):
            raise ValueError('Invalid display')
        clean_rows = []
        for r in rows:
            if (not isinstance(r, dict) or r.get('name') not in NAMES or not isinstance(r.get('slots'), list)
                    or len(r['slots']) != 6 or not all(type(v) is bool for v in r['slots'])):
                raise ValueError('Invalid row')
            clean_rows.append({'name': r['name'], 'slots': r['slots']})
        if len({r['name'] for r in rows}) != len(rows) or sorted(sum(r['slots']) for r in rows) != sorted(expected):
            raise ValueError('Invalid profile')
        text = target_text(block, lex, a, rows[0]['name'])
        context = CONTEXT[ctx] if ctx is not None else ''
        if t.get('target') != text or t.get('context_text') != context:
            raise ValueError('Invalid text')
        r = t.get('response')
        if (not isinstance(r, dict) or r.get('answer') not in ANSWERS or type(r.get('rt_ms')) is not int
                or not 0 <= r['rt_ms'] <= 864000000 or not valid_date(r.get('answered_at'))):
            raise ValueError('Invalid response')
        trials.append({**{k:t[k] for k in ['trial','block','lex','context','world','anchor','cell','family','topic']},
                       'rows':clean_rows, 'context_text':context, 'target':text,
                       'response':{k:r[k] for k in ['answer','rt_ms','answered_at']}})
    practice = s.get('practice_attempts', [])
    if not isinstance(practice, list) or len(practice)>100:
        raise ValueError('Invalid practice')
    clean_practice = []
    for p in practice:
        if not isinstance(p, dict) or p.get('item') not in [1,2] or p.get('answer') not in ANSWERS:
            raise ValueError('Invalid practice response')
        clean_practice.append({'item':p['item'],'answer':p['answer'],'correct':p['answer']==('yes' if p['item']==1 else 'no')})
    return {**{k:s[k] for k in ['version','ui_variant','id','language','list','list_forced','order','consented_at','completed_at']},
            'complete':True,'sent':True,'index':28,'stage':'complete','practice_index':2,
            'practice_attempts':clean_practice,'trials':trials}

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Do not log participant IPs or requests.

    def respond(self, code, payload, content_type='application/json; charset=utf-8'):
        if not isinstance(payload, bytes):
            payload = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in ('/', '/index.html'):
            self.respond(200, (ROOT/'index.html').read_bytes(), 'text/html; charset=utf-8')
        elif path == '/api/status':
            self.respond(200, {'study':VERSION, 'collect':True})
        elif path == '/api/export':
            actual = self.headers.get('Authorization', '')
            if not hmac.compare_digest(actual.encode('utf-8'), ('Bearer '+self.server.admin_token).encode('utf-8')):
                return self.respond(401, {'error':'Unauthorized'})
            with LOCK:
                sessions = []
                for p in sorted(self.server.data_dir.glob('*.json')):
                    try:
                        sessions.append(clean_session(json.loads(p.read_text(encoding='utf-8'))))
                    except (OSError, ValueError, TypeError, KeyError, AttributeError):
                        continue
            self.respond(200, {'version':VERSION, 'sessions':sessions})
        elif path == '/favicon.ico':
            self.respond(204, b'', 'image/x-icon')
        else:
            self.respond(404, {'error':'Not found'})

    def do_POST(self):
        if urlsplit(self.path).path != '/api/submit':
            return self.respond(404, {'error':'Not found'})
        if self.headers.get_content_type() != 'application/json':
            return self.respond(415, {'error':'JSON required'})
        try:
            n = int(self.headers.get('Content-Length','0'))
        except ValueError:
            return self.respond(400, {'error':'Invalid content length'})
        if not 1 <= n <= MAX_BODY:
            return self.respond(413, {'error':'Invalid payload size'})
        try:
            s = clean_session(json.loads(self.rfile.read(n)))
        except (ValueError, TypeError, KeyError, AttributeError, UnicodeError):
            return self.respond(400, {'error':'Invalid completed session'})
        target = self.server.data_dir/(s['id']+'.json')
        with LOCK:
            try:
                if target.exists():
                    if json.loads(target.read_text(encoding='utf-8')) != s:
                        return self.respond(409, {'error':'Session ID already exists'})
                else:
                    tmp = target.with_suffix('.tmp')
                    tmp.write_text(json.dumps(s,ensure_ascii=False,indent=2),encoding='utf-8')
                    try:
                        tmp.chmod(0o600)
                    except OSError:
                        pass
                    os.replace(tmp,target)
            except OSError:
                return self.respond(500, {'error':'Could not store response'})
        self.respond(200, {'received':True,'session_id':s['id']})

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--host',default='127.0.0.1')
    p.add_argument('--port',default=8000,type=int)
    p.add_argument('--data-dir',type=Path,default=ROOT/'responses')
    args=p.parse_args()
    token=os.environ.get('STUDY_ADMIN_TOKEN') or secrets.token_urlsafe(32)
    if len(token)<16:
        p.error('STUDY_ADMIN_TOKEN must have at least 16 characters')
    directory=args.data_dir.resolve()
    directory.mkdir(parents=True,exist_ok=True,mode=0o700)
    server=ThreadingHTTPServer((args.host,args.port),Handler)
    server.admin_token, server.data_dir = token,directory
    print(f'Experiment: http://{args.host}:{server.server_port}/',flush=True)
    print(f'Research:   http://{args.host}:{server.server_port}/?research=1',flush=True)
    print(f'Admin token: {token}',flush=True)
    print('Local pilot collector. Do not expose directly to the public internet.',flush=True)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()

if __name__=='__main__': main()
