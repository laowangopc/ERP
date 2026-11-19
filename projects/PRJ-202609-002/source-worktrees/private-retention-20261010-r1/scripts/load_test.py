"""Mixed read/write load test for a running workbench (synthetic data only).

Simulates N concurrent signed-in users. Each user repeatedly reads common
workbench lists and, with probability --write-ratio, creates a synthetic work
item. Optionally one extra user loops the business summary report, which is the
heaviest read and historically caused lock waits for everyone else.

Usage (session cookie of a signed-in synthetic account):
    python scripts/load_test.py --base http://127.0.0.1:18872 \
        --cookie-name function_sso_xxx --cookie-value ... --users 40 --seconds 30 --think 2 --report

--think 0 means no pause between requests (stress); --think 2 approximates a
person acting every 1-3 seconds. Never point this at a workspace with real data:
it writes work items marked synthetic.
"""
import argparse
import asyncio
import random
import time
import uuid

import httpx

READS = [
    '/api/session',
    '/api/erp/office/work-items?q=',
    '/api/erp/office/business-core/profile',
    '/api/erp/office/business-core/documents/requisition?q=&status=&limit=50',
    '/api/erp/objects/supplier?include_deleted=false',
    '/api/erp/overview',
]
REPORT = '/api/erp/office/business-core/summary?date_from={year}-01-01&date_to={today}'


async def main(args):
    latencies, errors, messages = {}, {}, {}

    def record(name, started, status, response=None):
        latencies.setdefault(name, []).append((time.monotonic() - started) * 1000)
        if status != 200:
            errors[(name, status)] = errors.get((name, status), 0) + 1
            if response is not None and (name, status) not in messages:
                try:
                    messages[(name, status)] = str(response.json().get('detail', ''))[:80]
                except ValueError:
                    messages[(name, status)] = response.text[:80]

    async def user(client, csrf, stop):
        while time.monotonic() < stop:
            if args.think:
                await asyncio.sleep(random.uniform(args.think / 2, args.think * 1.5))
            started = time.monotonic()
            if random.random() < args.write_ratio:
                body = {'key': str(uuid.uuid4()), 'title': '压测工作项' + uuid.uuid4().hex[:6], 'domain': 'shared',
                        'priority': 'normal', 'due_date': None, 'source': '压测', 'synthetic': True}
                response = None
                try:
                    response = await client.post('/api/erp/office/work-items', json=body,
                                                 headers={'X-CSRF-Token': csrf, 'Origin': args.base})
                    status = response.status_code
                except httpx.HTTPError as error:
                    status = type(error).__name__
                record('POST /api/erp/office/work-items', started, status, response)
            else:
                path = random.choice(READS)
                response = None
                try:
                    response = await client.get(path)
                    status = response.status_code
                except httpx.HTTPError as error:
                    status = type(error).__name__
                record('GET ' + path.split('?')[0], started, status, response)

    async def reporter(client, stop):
        today = time.strftime('%Y-%m-%d')
        while time.monotonic() < stop:
            started = time.monotonic()
            response = None
            try:
                response = await client.get(REPORT.format(year=today[:4], today=today))
                status = response.status_code
            except httpx.HTTPError as error:
                status = type(error).__name__
            record('GET (report) business summary', started, status, response)

    limits = httpx.Limits(max_connections=args.users + 5, max_keepalive_connections=args.users + 5)
    async with httpx.AsyncClient(base_url=args.base, cookies={args.cookie_name: args.cookie_value},
                                 timeout=60, limits=limits, trust_env=False) as client:
        session = await client.get('/api/session')
        session.raise_for_status()
        csrf = session.json()['csrf']
        stop = time.monotonic() + args.seconds
        began = time.monotonic()
        tasks = [user(client, csrf, stop) for _ in range(args.users)]
        if args.report:
            tasks.append(reporter(client, stop))
        await asyncio.gather(*tasks)
        elapsed = time.monotonic() - began

    total = sum(len(v) for v in latencies.values())
    print(f'users={args.users} think={args.think}s seconds={elapsed:.1f} requests={total} '
          f'rps={total / elapsed:.1f} errors={sum(errors.values())}')
    for name, values in sorted(latencies.items()):
        values.sort()
        pick = lambda q: values[min(len(values) - 1, int(q * len(values)))]
        print(f'  {name:64s} n={len(values):5d} p50={pick(.5):6.0f}ms p95={pick(.95):6.0f}ms max={values[-1]:6.0f}ms')
    for (name, status), count in sorted(errors.items(), key=lambda item: -item[1]):
        print(f'  ERROR {status} {name}: {count}  {messages.get((name, status), "")}')
    return 1 if errors else 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--base', default='http://127.0.0.1:18872')
    parser.add_argument('--cookie-name', required=True)
    parser.add_argument('--cookie-value', required=True)
    parser.add_argument('--users', type=int, default=20)
    parser.add_argument('--seconds', type=float, default=30)
    parser.add_argument('--think', type=float, default=0, help='average seconds between a user\'s requests')
    parser.add_argument('--write-ratio', type=float, default=0.15)
    parser.add_argument('--report', action='store_true', help='also loop the business summary report')
    raise SystemExit(asyncio.run(main(parser.parse_args())))
