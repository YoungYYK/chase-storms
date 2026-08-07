# -*- coding: utf-8 -*-
"""
雷达图抓取模块 - 从中央气象台抓取成都单站雷达图
定时抓取雷达页 HTML，解析最新雷达图 URL 并下载保存到本地
"""
import os
import re
import time
import threading
import requests
from datetime import datetime, timedelta
import config

_last_update = None       # 雷达图产品时间（文件名中的 UTC 时间戳）
_last_fetch_time = None   # 最后抓取成功的时间（time.time()）
_lock = threading.Lock()


def _parse_product_time(url):
    """从雷达图 URL 中提取产品时间（文件名中的 17 位 UTC 时间戳），转为北京时间字符串"""
    m = re.search(r'(\d{17})\.PNG', url, re.IGNORECASE)
    if not m:
        return None, None
    raw = m.group(1)
    try:
        dt_utc = datetime.strptime(raw[:14], "%Y%m%d%H%M%S")
        dt_beijing = dt_utc + timedelta(hours=8)
        return raw, dt_beijing.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return raw, None


def fetch_latest_radar():
    """
    抓取雷达页 HTML，提取最新雷达图 URL 并下载到本地
    返回 (是否成功, 产品时间字符串 或 None)
    """
    global _last_update, _last_fetch_time
    headers = {'User-Agent': config.RADAR_USER_AGENT}
    try:
        resp = requests.get(config.RADAR_PAGE_URL, headers=headers, timeout=15)
        if resp.status_code != 200:
            print(f"⚠️ 雷达页获取失败，状态码: {resp.status_code}")
            return False, None

        matches = re.findall(r'data-img="([^"]+)"', resp.text)
        if not matches:
            print("⚠️ 雷达页未找到 data-img 图片地址")
            return False, None

        url = matches[0]  # 第一个为最新一张
        product_time, product_time_str = _parse_product_time(url)

        img_resp = requests.get(url, headers=headers, timeout=20)
        if img_resp.status_code != 200:
            print(f"⚠️ 雷达图下载失败，状态码: {img_resp.status_code}")
            return False, None

        with open(config.RADAR_IMAGE_PATH, 'wb') as f:
            f.write(img_resp.content)

        with _lock:
            _last_update = product_time
            _last_fetch_time = time.time()
        print(f"✅ 雷达图更新成功（{os.path.basename(url)}）")
        return True, product_time_str
    except Exception as e:
        print(f"⚠️ 雷达图抓取异常: {e}")
        return False, None


def radar_background_loop():
    """后台循环：定时抓取雷达图"""
    while True:
        try:
            fetch_latest_radar()
        except Exception as e:
            print(f"⚠️ 雷达图后台抓取异常: {e}")
        time.sleep(config.RADAR_FETCH_INTERVAL)


def start_radar_fetching():
    """启动雷达图后台抓取线程（先立即抓取一次，再定时抓取）"""
    thread = threading.Thread(target=radar_background_loop, daemon=True)
    thread.start()
    try:
        fetch_latest_radar()
    except Exception as e:
        print(f"⚠️ 雷达图首次抓取异常: {e}")


def get_radar_info():
    """获取雷达图信息（供前端显示更新时间）"""
    with _lock:
        product_time = _last_update
        fetch_time = _last_fetch_time
    available = os.path.isfile(config.RADAR_IMAGE_PATH)

    product_time_str = None
    if product_time:
        try:
            dt_utc = datetime.strptime(product_time[:14], "%Y%m%d%H%M%S")
            product_time_str = (dt_utc + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M")
        except Exception:
            product_time_str = None

    last_fetch_time_str = None
    if fetch_time:
        try:
            last_fetch_time_str = datetime.fromtimestamp(fetch_time).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            last_fetch_time_str = None

    return {
        "available": available,
        "product_time": product_time,
        "product_time_str": product_time_str,
        "last_fetch_time_str": last_fetch_time_str
    }
