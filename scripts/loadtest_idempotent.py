#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
阿飞商城 · 下单幂等压测

场景：同一个用户（同一 token），同一批商品，N 个线程同一毫秒并发提交
预期：只有 1 单成功，其余返回"订单提交中，请勿重复提交"

验证的是 OrderServiceImpl 里的 Redis SETNX 幂等键：
    order:idem:{userId}:{skuId}x{num}
"""
import io
import json
import sys
import threading
import time
import urllib.request
import urllib.error
from datetime import datetime

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

BASE = 'http://localhost:8000'
USER = 'afei2'
PWD = '123456'
SKU_ID = 4              # 库存充足的商品
SKU_PRICE = 459900
CONCURRENCY = int(sys.argv[1]) if len(sys.argv) > 1 else 20

BODY = {
    "orderItems": [{"skuId": SKU_ID, "num": 1}],
    "receiverName": "幂等测试",
    "receiverPhone": "13800138000",
    "receiverAddress": "幂等测试地址",
    "totalAmount": SKU_PRICE,
    "payAmount": SKU_PRICE,
    "remark": "idemtest"
}


def http(method, path, body=None, token=None, timeout=60):
    req = urllib.request.Request(BASE + path,
                                 data=json.dumps(body).encode('utf-8') if body else None,
                                 method=method)
    req.add_header('Content-Type', 'application/json')
    if token:
        req.add_header('Authorization', 'Bearer ' + token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode('utf-8'))
        except Exception:
            return e.code, {'code': e.code, 'message': 'HTTP %s' % e.code}
    except Exception as e:
        return -1, {'code': -1, 'message': '%s: %s' % (type(e).__name__, str(e)[:120])}


def count_orders():
    import pymysql
    conn = pymysql.connect(host='localhost', user='root', password='1234',
                           charset='utf8mb4', autocommit=True)
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM afei_order.order_info")
        v = cur.fetchone()[0]
    conn.close()
    return v


def main():
    print('=' * 62)
    print(' 阿飞商城 · 下单幂等压测')
    print('=' * 62)
    print(' 用户      : %s' % USER)
    print(' 商品      : SKU %d x 1' % SKU_ID)
    print(' 并发数    : %d' % CONCURRENCY)
    print()

    code, d = http('POST', '/api/auth/login', {'username': USER, 'password': PWD})
    if d.get('code') != 200:
        print('[!] 登录失败:', d)
        return
    token = d['data']['token']
    print('[1/3] 登录成功，userId = %s' % d['data'].get('userId'))

    base = count_orders()
    print('      基线订单数 = %d' % base)
    print()

    print('[2/3] %d 个线程并发提交（同一 token、同一商品）...' % CONCURRENCY)
    barrier = threading.Barrier(CONCURRENCY)
    results = []
    lock = threading.Lock()

    def worker():
        try:
            barrier.wait(timeout=20)
        except Exception:
            return
        t0 = time.time()
        c, r = http('POST', '/api/order', BODY, token)
        with lock:
            results.append({
                'code': r.get('code'),
                'message': r.get('message') or '',
                'ms': (time.time() - t0) * 1000
            })

    ts = [threading.Thread(target=worker) for _ in range(CONCURRENCY)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()

    ok = [r for r in results if r['code'] == 200]
    idem = [r for r in results if '重复提交' in r['message']]
    other = [r for r in results if r['code'] != 200 and '重复提交' not in r['message']]
    costs = sorted(r['ms'] for r in results)

    print()
    print('=' * 62)
    print(' 压测结果')
    print('=' * 62)
    print(' 总请求      : %d' % len(results))
    print(' 成功下单    : %d' % len(ok))
    print(' 幂等拦截    : %d' % len(idem))
    print(' 其他错误    : %d' % len(other))
    if other:
        for r in other[:5]:
            print('   - code=%s msg=%s' % (r['code'], r['message'][:70]))
    print(' 平均响应    : %.0f ms' % (sum(costs) / len(costs) if costs else 0))
    print(' 最大响应    : %.0f ms' % (max(costs) if costs else 0))
    print()

    now = count_orders()
    delta = now - base
    print('[3/3] 数据校验')
    print(' 订单数      : %d → %d (增量 %d)' % (base, now, delta))
    print()
    print('=' * 62)
    if len(ok) == 1 and delta == 1:
        print(' [PASS] 幂等生效：%d 并发只创建 1 单' % CONCURRENCY)
    else:
        print(' [FAIL] 成功 %d 单，订单增量 %d（预期都是 1）' % (len(ok), delta))
    print('=' * 62)


if __name__ == '__main__':
    main()
