# -*- coding: utf-8 -*-
"""
雷达图抓取模块 - 从中央气象台抓取成都单站雷达图
定时抓取雷达页 HTML，解析最新雷达图 URL 并下载保存到本地
"""

import os
import re
import time
import threading
import sqlite3
from io import BytesIO
from pathlib import Path
from urllib.parse import urljoin
from PIL import Image
import requests
from datetime import datetime, timedelta
import config

_last_update = None  # 雷达图产品时间（文件名中的 UTC 时间戳）
_last_fetch_time = None  # 最后抓取成功的时间（time.time()）
_lock = threading.Lock()


def _parse_product_time(url):
    """从雷达图 URL 中提取产品时间（文件名中的 17 位 UTC 时间戳），转为北京时间字符串"""
    m = re.search(r"(\d{17})\.PNG", url, re.IGNORECASE)
    if not m:
        return None, None
    raw = m.group(1)
    try:
        dt_utc = datetime.strptime(raw[:14], "%Y%m%d%H%M%S")
        dt_beijing = dt_utc + timedelta(hours=8)
        return raw, dt_beijing.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return raw, None


_fetch_lock = threading.Lock()


def frames():
    return sorted(p for p in Path(config.RADAR_DIR).glob("*.png") if re.fullmatch(r"\d{17}", p.stem))


def echo_radius(img):
    """成都底图图例中 >=30 dBZ 色块的近端距离；过滤零散像素。"""
    if img.size != (924, 734):
        return None
    x, y = config.RADAR_POINT
    palette = {img.getpixel((807, j)) for j in range(235, 440, 27)}
    palette = {c for c in palette if max(c) - min(c) > 100}
    crop = img.crop((x - 120, y - 120, x + 120, y + 120))
    pixels = crop.get_flattened_data() if hasattr(crop, "get_flattened_data") else crop.getdata()
    distances = sorted(
        (i % 240 - 120) ** 2 + (i // 240 - 120) ** 2 for i, color in enumerate(pixels) if color in palette
    )
    return distances[19] ** 0.5 if len(distances) >= 20 else 120


def save_frame(raw, content):
    folder = Path(config.RADAR_DIR)
    folder.mkdir(exist_ok=True, parents=True)
    path = folder / (raw + ".png")
    with Image.open(BytesIO(content), formats=["PNG"]) as img:
        img.verify()
    with Image.open(BytesIO(content)) as img:
        radius = echo_radius(img.convert("RGB"))
    history = frames()
    if history and history[-1].stem > raw:
        raise ValueError("产品时间早于已有缓存")
    observed = datetime.strptime(raw[:14], "%Y%m%d%H%M%S") + timedelta(hours=8)
    approaching = None
    if history and history[-1] != path and radius is not None:
        previous = history[-1]
        then = datetime.strptime(previous.stem[:14], "%Y%m%d%H%M%S") + timedelta(hours=8)
        if observed - then <= timedelta(minutes=15):
            with Image.open(previous) as img:
                old = echo_radius(img.convert("RGB"))
            if old is not None:
                approaching = int(radius <= 70 and old - radius >= 5)
    for target in (path, Path(config.RADAR_IMAGE_PATH)):
        tmp = target.with_suffix(".tmp")
        tmp.write_bytes(content)
        tmp.replace(target)
    if approaching is not None:
        from contextlib import closing

        with closing(sqlite3.connect(config.DB_NAME, timeout=20)) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO radar_signals VALUES (?,?,?)",
                (str(datetime.now().replace(microsecond=0)), str(observed), approaching),
            )
    for old_frame in frames()[: -config.RADAR_KEEP]:
        old_frame.unlink()


def fetch_latest_radar():
    with _fetch_lock:
        return _fetch()


def _fetch():
    """
    抓取雷达页 HTML，提取最新雷达图 URL 并下载到本地
    返回 (是否成功, 产品时间字符串 或 None)
    """
    global _last_update, _last_fetch_time
    headers = {"User-Agent": config.RADAR_USER_AGENT}
    try:
        resp = requests.get(config.RADAR_PAGE_URL, headers=headers, timeout=15)
        if resp.status_code != 200:
            print(f"⚠️ 雷达页获取失败，状态码: {resp.status_code}")
            return False, None

        matches = re.findall(r'data-img="([^"]+)"', resp.text)
        if not matches:
            print("⚠️ 雷达页未找到 data-img 图片地址")
            return False, None

        products = {}
        for link in matches:
            raw, label = _parse_product_time(link)
            if label:
                products[raw] = urljoin(config.RADAR_PAGE_URL, link)
        if not products:
            return False, None
        product_time = max(products)
        url = products[product_time]
        product_time_str = _parse_product_time(url)[1]
        history = frames()
        if history and history[-1].stem > product_time:
            return False, None
        # 初次启动补齐站点提供的回放帧；不将过去的回波伪装为当时收到的信号。
        if not history:
            folder = Path(config.RADAR_DIR)
            folder.mkdir(exist_ok=True, parents=True)
            for raw in sorted(products)[-config.RADAR_KEEP : -1]:
                try:
                    response = requests.get(products[raw], headers=headers, timeout=5)
                    response.raise_for_status()
                    with Image.open(BytesIO(response.content), formats=["PNG"]) as img:
                        img.verify()
                    tmp = folder / (raw + ".tmp")
                    tmp.write_bytes(response.content)
                    tmp.replace(folder / (raw + ".png"))
                except (requests.RequestException, OSError, SyntaxError):
                    continue
        if not history or history[-1].stem != product_time or not os.path.isfile(config.RADAR_IMAGE_PATH):
            img_resp = requests.get(url, headers=headers, timeout=20)
            img_resp.raise_for_status()
            save_frame(product_time, img_resp.content)

        with _lock:
            _last_update = product_time
            _last_fetch_time = time.time()
        print(f"✅ 雷达图更新成功（{os.path.basename(url)}）")
        return True, product_time_str
    except Exception as e:
        print(f"⚠️ 雷达图抓取异常: {e}")
        return False, None


def get_radar_info():
    """获取雷达图信息（供前端显示更新时间）"""
    with _lock:
        product_time = _last_update
        fetch_time = _last_fetch_time
    history = frames()
    if history:
        product_time = history[-1].stem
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
        "frames": [dict(id=p.stem, time=_parse_product_time(p.name)[1]) for p in history],
        "point": config.RADAR_POINT,
        "product_time": product_time,
        "product_time_str": product_time_str,
        "last_fetch_time_str": last_fetch_time_str,
    }
