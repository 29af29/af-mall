#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
阿飞商城 · 下单并发压测脚本（防超卖验证）

场景：N 个不同用户，在同一毫秒并发抢购同一个 SKU（库存 = 1 件）
预期：只有 1 单成功，其余返回"商品库存不足"，库存归 0，订单只增 1

为什么必须用"不同用户"：
    createOrder 有 Redis 幂等键 order:idem:{userId}:{skuId}x{num}，
    同一用户 + 同一商品会被幂等键拦截，测到的是幂等而非超卖。

用法：
    python loadtest_order.py              # 默认 100 并发
    python loadtest_order.py 50           # 50 并发
"""
import io
import json
import sys
import threading
import time
import statistics
import urllib.request
import urllib.error
from datetime import datetime

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

BASE = 'http://localhost:8000'
SKU_ID = 6
SKU_PRICE = 1049900          # 分（服务端会重算，这里只是过 @NotNull 校验）
STOCK_TARGET = 1             # 压测起始库存
PWD = '123456'
PREFIX = 'lt'

CONCURRENCY = int(sys.argv[1]) if len(sys.argv) > 1 else 100

ORDER_BODY = {
    "orderItems": [{"skuId": SKU_ID, "num": 1}],
    "receiverName": "压测用户",
    "receiverPhone": "13800138000",
    "receiverAddress": "压测地址-勿发",
    "totalAmount": SKU_PRICE,
    "payAmount": SKU_PRICE,
    "remark": "loadtest"
}


def http(method, path, body=None, token=None, timeout=60):
    url = BASE + path
    data = json.dumps(body).encode('utf-8') if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header('Content-Type', 'application/json')
    if token:
        req.add_header('Authorization', 'Bearer ' + token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read().decode('utf-8'))
        except Exception:
            payload = {'code': e.code, 'message': 'HTTP %s' % e.code}
        return e.code, payload
    except Exception as e:
        return -1, {'code': -1, 'message': '%s: %s' % (type(e).__name__, str(e)[:120])}


def db():
    import pymysql
    return pymysql.connect(host='localhost', user='root', password='1234',
                           charset='utf8mb4', autocommit=True)


def set_stock(stock):
    conn = db()
    with conn.cursor() as cur:
        cur.execute("UPDATE afei_product.sku SET stock=%s WHERE id=%s", (stock, SKU_ID))
    conn.close()


def read_stock():
    conn = db()
    with conn.cursor() as cur:
        cur.execute("SELECT stock FROM afei_product.sku WHERE id=%s", (SKU_ID,))
        v = cur.fetchone()[0]
    conn.close()
    return v


def count_orders():
    conn = db()
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM afei_order.order_info")
        v = cur.fetchone()[0]
    conn.close()
    return v


def prepare_token(i):
    username = '%s%04d' % (PREFIX, i)
    code, d = http('POST', '/api/auth/register', {
        'username': username,
        'password': PWD,
        'phone': '139%08d' % i,
        'email': '%s@test.com' % username,
        'nickname': username
    })
    # 已存在（uk_username 冲突）也继续登录
    code, d = http('POST', '/api/auth/login', {'username': username, 'password': PWD})
    if d.get('code') == 200 and d.get('data'):
        return d['data'].get('token')
    return None


def main():
    print('=' * 62)
    print(' 阿飞商城 · 下单并发压测（防超卖验证）')
    print('=' * 62)
    print(' 并发数     : %d' % CONCURRENCY)
    print(' 目标 SKU   : %d' % SKU_ID)
    print(' 起始库存   : %d' % STOCK_TARGET)
    print(' 网关       : %s' % BASE)
    print()

    base_orders = count_orders()
    print('[1/4] 基线：订单总数 = %d' % base_orders)

    set_stock(STOCK_TARGET)
    print('      重置 SKU %d 库存 = %d' % (SKU_ID, read_stock()))
    print()

    print('[2/4] 准备 %d 个测试用户（注册 / 登录，分批 20）...' % CONCURRENCY)
    tokens = [None] * CONCURRENCY
    prep_lock = threading.Lock()
    prep_done = [0]

    def prep(i):
        t = prepare_token(i + 1)
        tokens[i] = t
        with prep_lock:
            prep_done[0] += 1
            if prep_done[0] % 50 == 0:
                print('      已完成 %d / %d' % (prep_done[0], CONCURRENCY))

    BATCH = 20
    for start in range(0, CONCURRENCY, BATCH):
        batch = list(range(start, min(start + BATCH, CONCURRENCY)))
        ts = [threading.Thread(target=prep, args=(i,)) for i in batch]
        for t in ts:
            t.start()
        for t in ts:
            t.join()

    valid = sum(1 for t in tokens if t)
    print('      可用 token: %d / %d' % (valid, CONCURRENCY))
    if valid == 0:
        print('  [!] 没有可用 token，终止')
        return
    print()

    print('[3/4] 并发下单（Barrier 对齐起跑）...')
    barrier = threading.Barrier(valid)
    results = []
    res_lock = threading.Lock()
    started = datetime.now()

    def worker(idx, token):
        try:
            barrier.wait(timeout=30)
        except Exception:
            return
        t0 = time.time()
        code, d = http('POST', '/api/order', ORDER_BODY, token)
        cost = (time.time() - t0) * 1000
        with res_lock:
            results.append({
                'http': code,
                'code': d.get('code'),
                'message': d.get('message') or '',
                'ms': cost
            })

    workers = [threading.Thread(target=worker, args=(i, t)) for i, t in enumerate(tokens) if t]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    elapsed = (time.time() - started.timestamp()) if False else (datetime.now() - started).total_seconds()

    ok = [r for r in results if r['code'] == 200]
    out_of_stock = [r for r in results if '库存不足' in r['message']]
    idem = [r for r in results if '重复提交' in r['message']]
    busy = [r for r in results if '系统繁忙' in r['message']]
    other = [r for r in results if r['code'] != 200
             and '库存不足' not in r['message']
             and '重复提交' not in r['message']
             and '系统繁忙' not in r['message']]

    costs = sorted(r['ms'] for r in results)
    def pct(p):
        if not costs:
            return 0
        k = min(len(costs) - 1, int(len(costs) * p / 100))
        return costs[k]

    print()
    print('=' * 62)
    print(' 压测结果')
    print('=' * 62)
    print(' 总请求        : %d' % len(results))
    print(' 成功下单      : %d' % len(ok))
    print(' 库存不足      : %d' % len(out_of_stock))
    print(' 系统繁忙(锁超时): %d' % len(busy))
    print(' 幂等拦截      : %d' % len(idem))
    print(' 其他错误      : %d' % len(other))
    if other:
        print(' 其他错误样本  :')
        for r in other[:5]:
            print('   - code=%s msg=%s' % (r['code'], r['message'][:70]))
    print(' 总耗时        : %.2f s' % elapsed)
    print(' 平均响应      : %.0f ms' % (statistics.mean(costs) if costs else 0))
    print(' P95          : %.0f ms' % pct(95))
    print(' 最大响应      : %.0f ms' % (max(costs) if costs else 0))
    print()

    now_stock = read_stock()
    now_orders = count_orders()
    delta = now_orders - base_orders

    print('[4/4] 数据校验')
    print(' SKU %d 库存   : %d → %d' % (SKU_ID, STOCK_TARGET, now_stock))
    print(' 订单总数      : %d → %d (增量 %d)' % (base_orders, now_orders, delta))
    print()

    print('=' * 62)
    ok_all = True
    if len(ok) == 1:
        print(' [PASS] 防超卖生效：%d 并发抢 1 件，仅 1 单成功' % valid)
    else:
        print(' [FAIL] 成功单数 = %d（预期 1）' % len(ok)); ok_all = False

    if now_stock == 0:
        print(' [PASS] 库存归零，无超卖')
    elif now_stock < 0:
        print(' [FAIL] 库存为负：%d（发生超卖！）' % now_stock); ok_all = False
    else:
        print(' [WARN] 库存剩余 %d（预期 0）' % now_stock)

    if delta == len(ok):
        print(' [PASS] 订单增量与成功数一致')
    else:
        print(' [FAIL] 订单增量 %d != 成功数 %d' % (delta, len(ok))); ok_all = False

    if now_stock < 0 or len(ok) > 1 or delta != len(ok):
        print()
        print(' [!] 存在异常，请检查服务日志')
    print('=' * 62)


if __name__ == '__main__':
    main()
