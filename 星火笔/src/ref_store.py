# -*- coding: utf-8 -*-
"""全局事件范例库（v1.139）：跨项目共享，存 data/ref_library.json。

为什么单独一份：范例是「写作手艺」而不是项目设定——用户不想每开一本书就重新导入。
项目级 story_ref_samples / story_ref_raw 仍然保留，用于只属于某本书的素材；
写章时「全局 + 本项目」一起参与匹配，互不覆盖。
"""
import json
import os
import threading

import config

_lock = threading.Lock()
_cache = None
_cache_path = None


def _path():
    # 动态取 DATA_DIR：安卓端会在启动时改 config.DATA_DIR（App 私有目录），
    # 模块级常量会在改之前就定死路径。
    return os.path.join(config.DATA_DIR, "ref_library.json")


def _empty():
    return {"samples": [], "raw": [], "rules": ""}


def _clean(d):
    if not isinstance(d, dict):
        return _empty()
    samples = [dict(x) for x in (d.get("samples") or []) if isinstance(x, dict)]
    raw = [dict(x) for x in (d.get("raw") or []) if isinstance(x, dict)]
    return {"samples": samples, "raw": raw, "rules": str(d.get("rules") or "")}


def load():
    """读取全局库（深拷贝，调用方随便改不会影响缓存）。"""
    global _cache, _cache_path
    p = _path()
    with _lock:
        if _cache is not None and _cache_path == p:
            return json.loads(json.dumps(_cache))
        data = _empty()
        try:
            if os.path.exists(p):
                with open(p, "r", encoding="utf-8") as f:
                    data = _clean(json.load(f))
        except Exception:
            data = _empty()
        _cache = data
        _cache_path = p
        return json.loads(json.dumps(_cache))


def save(samples=None, raw=None, rules=None):
    """只更新传入的部分（None=不动）；原子写入。"""
    global _cache, _cache_path
    p = _path()
    with _lock:
        data = (json.loads(json.dumps(_cache))
                if _cache is not None and _cache_path == p else _empty())
        if samples is not None:
            data["samples"] = [dict(x) for x in samples if isinstance(x, dict)]
        if raw is not None:
            data["raw"] = [dict(x) for x in raw if isinstance(x, dict)]
        if rules is not None:
            data["rules"] = str(rules)
        _cache = data
        _cache_path = p
        try:
            os.makedirs(config.DATA_DIR, exist_ok=True)
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, p)
        except Exception:
            pass
    return json.loads(json.dumps(data))


def reset():
    global _cache, _cache_path
    with _lock:
        _cache = _empty()
        _cache_path = None
