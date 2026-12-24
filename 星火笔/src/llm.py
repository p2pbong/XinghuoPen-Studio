# -*- coding: utf-8 -*-
"""LLM 客户端：OpenAI 兼容接口，无状态单次调用（每次请求携带完整上下文，不保留任何历史），
支持 JSON 结构化输出与容错解析。"""
import json
import re
import threading
import time

import requests

import config

MAX_JSON_CHARS = 200000

# 429（限流）最小等待（秒）默认值：实际等待取 max(rate_limit_min_wait, retry_interval)，
# 且次数计入 retry_times（用户设置的「重试次数/间隔」对限流同样生效）。可在设置页调整。
RATE_LIMIT_MIN_WAIT = 5


class LLMError(Exception):
    pass


class StopRequested(LLMError):
    """用户主动停止任务：LLM 调用被立即中断（v0.55）。

    与普通 LLMError 的区别：不参与自动重试/自动续跑，调用方应清理未完成内容并正常收尾。
    """


class _StreamRetryable(LLMError):
    """v1.128 流式响应中途网关返回的可重试错误（限流/服务端 5xx）——
    之前直接 raise 普通 LLMError 跳过用户设置的重试次数/间隔（商汤流中 429 即此形态），
    必须走统一重试循环（按 retry_times/retry_interval 自动退避重试）。
    """

    def __init__(self, status, text):
        self.status = int(status or 0)
        self.text = str(text or "")
        super().__init__("网关流式返回错误%s：%s"
                         % (("（HTTP %d）" % self.status) if self.status else "",
                            self.text[:160]))


def _stream_error_status(em):
    """v1.128 判断流中 error chunk 是否属于可重试错误（限流 429 / 服务端 5xx）。

    返回可重试的 HTTP 状态码（429/500/502/503/504），不可重试返回 None。
    商汤等网关限流时在流中途回 {"error": ... "message": "...429...tpm/rpm..."}——
    之前不识别直接报错，用户设置的重试一次都用不上（表现"直接被掐断"）。
    """
    # 关键词给全量错误对象（message + code + type 都算）——77625 的
    # rate_limit_exceeded 在 code/type、message 却是纯中文「上游限流…」，只查 message 会漏
    text = (_err_text(em) + " " + str(em)).lower()
    st = 0
    if isinstance(em, dict):
        raw = em.get("code") or em.get("status") or em.get("type") or ""
        try:
            st = int(str(raw).strip().lstrip("h"))
        except (TypeError, ValueError):
            st = 0
    if not st:
        m = re.search(r"(429|5\d\d)", text)
        if m:
            st = int(m.group(1))
    if st in (429, 500, 502, 503, 504):
        return st
    # 无显式状态码但明确限流语义（tpm/rpm/rate limit/quota）→ 视为 429
    if any(k in text for k in ("tpm", "rpm", "rate limit", "rate_limit",
                               "too many requests", "insufficient_quota",
                               "limit exceeded", "exhausted", "quota",
                               "上游限流", "限流")):
        return 429
    # 明确的 5xx 服务端错误字样
    if any(k in text for k in ("internal server error", "server error",
                               "service unavailable", "bad gateway",
                               "upstream", "502", "503", "504",
                               "请稍后重试", "请求超时")):
        return 503
    return None


def _err_text(em):
    """把网关错误对象转成可读文本（OpenAI 风格 error 为 dict 或字符串）。"""
    if isinstance(em, dict):
        return str(em.get("message") or em.get("error") or em)[:200]
    return str(em)[:200]


# 任务级停止事件（线程局部）：任务线程开始/结束时用 set_abort 绑定/解绑，
# LLM 调用在流式读取过程中检测到事件置位会立即断开连接并抛 StopRequested——
# 「点停止立即生效，不等本次请求写完」（用户指正：停止太墨迹）。
_abort_local = threading.local()

# 当前活跃的 LLM 请求响应集合（v1.59 立即停止用）：点停止时 abort_active_resps()
# close 所有在途连接，阻塞在流式读取等待数据的线程立刻抛异常 → 转 StopRequested，
# 不再等当前节点（请求）自然结束。
# v1.113 按任务隔离：记录 resp → 所属停止事件（注册时绑定当前线程的 abort 事件），
# abort_active_resps(event) 只关该任务的连接——此前全局关闭导致「挂着文风校对时在
# AI 对话点停止，文风校对也一起停了」（用户实测）。
_active_resp_lock = threading.Lock()
_active_resps = {}   # resp -> threading.Event or None


def _register_resp(resp):
    with _active_resp_lock:
        _active_resps[resp] = getattr(_abort_local, "event", None)


def _unregister_resp(resp):
    with _active_resp_lock:
        _active_resps.pop(resp, None)


def abort_active_resps(event=None):
    """立即关闭活跃 LLM 请求连接（供 UI 点停止调用）：
    阻塞的流式读取马上抛异常，配合停止事件转 StopRequested。

    v1.113 event 给定时**只关闭该任务**（注册时绑定同一停止事件）的在途连接，
    别的页面正在跑的请求不受影响；event=None 关闭全部（测试/兼容旧行为）。
    """
    with _active_resp_lock:
        items = list(_active_resps.items())
    for r, ev in items:
        if event is not None and ev is not event:
            continue
        try:
            r.close()
        except Exception:
            pass


def set_abort(event):
    """绑定当前线程的停止事件（传 None 解绑）。"""
    _abort_local.event = event


# v1.114 调用过程日志钩子：重试/预算翻倍/参数降级不再静默——
# 用户实测"每次调用要等一万年、没有任何提示"（本地 API 也一样，因为时间是
# 花在 llm 内部的等待重试/翻倍重生成上，界面完全看不到）。GUI 启动时 set_log_hook(安全回调)，
# 收到 (kind, msg) 逐条打印进运行日志；不设置时无任何行为。
_log_hook = None
_log_hook_lock = threading.Lock()


def set_log_hook(fn):
    """注册 LLM 调用过程日志回调 fn(kind, msg)；传 None 解除。线程安全。"""
    global _log_hook
    with _log_hook_lock:
        _log_hook = fn


def _log(kind, msg):
    hook = _log_hook
    if hook is None:
        return
    try:
        hook(kind, msg)
    except Exception:
        pass


def current_abort():
    """返回当前线程绑定的停止事件（无则 None）。

    v0.79.1 供并行子线程继承绑定：ThreadPoolExecutor 的子线程有自己的线程局部，
    主 worker 绑定的停止事件不会自动传给子线程——子线程的 LLM 调用（429 重试风暴等）
    因此不响应点停止。子线程开头用 set_abort(current_abort()) 继承即可。
    """
    return getattr(_abort_local, "event", None)


def _abort_check():
    ev = getattr(_abort_local, "event", None)
    return bool(ev and ev.is_set())


def _abort_sleep(seconds):
    """可被停止打断的等待（重试间隔/限流等待期间用户点停止能立即响应）。

    未绑定停止事件（set_abort 未调用/已解绑）时与普通 time.sleep 完全一致（一次睡完）；
    绑定后才按 0.2s 分段，保证点停止能打断限流/重试等待立即生效。
    """
    seconds = max(0.0, seconds)
    if seconds <= 0:
        return
    if not _abort_check():
        time.sleep(seconds)
        return
    end = time.time() + seconds
    while time.time() < end:
        if _abort_check():
            raise StopRequested("已请求停止")
        time.sleep(0.2)


# 连接复用：每次新建 TCP/TLS 连接（requests.post 直连）在跨网场景下每个请求
# 都要白付一次握手延迟，一章几十个请求累计非常可观（qwen code / dsh 均复用连接池）。
# 用每线程一个 Session 复用连接：线程安全（并发推理各线程独立），连接池自动管理。
_thread_local = threading.local()


def _endpoint(base_url, path):
    """OpenAI 兼容端点智能拼接（v0.56 修复 vibecoding 配置粘过来导致的 404）：

    ① base_url 填「网关根」（如 https://token.sensenova.cn/v1）→ 自动拼 /chat/completions；
    ② base_url 直接填了完整端点（vibecoding/第三方工具的习惯，
       如 https://token.sensenova.cn/v1/chat/completions）→ 不再重复拼——
       否则会拼出 /chat/completions/chat/completions → HTTP 404。
    """
    base = (base_url or "").strip().rstrip("/")
    if not base:
        return ""
    if base.endswith(path):
        return base
    return base + path


def _session():
    s = getattr(_thread_local, "sess", None)
    if s is None:
        s = requests.Session()
        s.verify = False
        _thread_local.sess = s
    return s


def profile_by_name(name):
    """按配置名取 API 配置（拆书/导入单独指定 API 用）。不存在返回 None。"""
    if not (name or "").strip():
        return None
    cfg = config.load_config()
    for p in cfg.get("api_profiles", []) or []:
        if p.get("name") == name:
            return p
    return None


def _parse_model_list(data):
    """从 /models 响应里解析模型列表，尽量提取每模型上下文长度。

    兼容 data.data / data.models / 顶层列表 / 嵌套 dict（如 {"data": {"list": [...]}}）等
    多种结构；模型条目可能是字符串或 dict（id/model 键），dict 键即模型 id 也支持，
    单模型对象（{"id": ...} 无外层列表）按单个处理。
    返回 (ids, contexts)：ids=[model_id,...]，contexts={model_id: context_int}。
    """
    if isinstance(data, list):
        raw = data
    elif isinstance(data, dict):
        raw = data.get("data")
        if isinstance(raw, dict):
            for k in ("list", "models", "items", "data", "result"):
                v = raw.get(k)
                if isinstance(v, list):
                    raw = v
                    break
            else:
                if raw.get("id") or raw.get("model"):
                    raw = [raw]             # 单个模型对象
                else:
                    raw = list(raw.keys())  # dict 键即模型 id（部分网关）
        elif raw is None:
            raw = data.get("models")
            if isinstance(raw, dict):
                for k in ("list", "models", "items"):
                    v = raw.get(k)
                    if isinstance(v, list):
                        raw = v
                        break
        if not isinstance(raw, list):
            raw = []
    else:
        raw = []
    ids, contexts = [], {}
    for m in raw:
        if isinstance(m, str):
            mid = m.strip()
            if mid:
                ids.append(mid)
            continue
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or m.get("model") or "").strip()
        if not mid:
            continue
        ids.append(mid)
        for key in ("context_window", "context_length", "max_context_length",
                    "max_model_len", "context_size", "context_tokens"):
            v = m.get(key)
            if v is not None:
                try:
                    contexts[mid] = int(v)
                except (TypeError, ValueError):
                    pass
                break
    return ids, contexts


def fetch_models_detailed(base_url, api_key, timeout=None):
    """拉取模型列表并尝试解析各模型上下文长度。

    返回 {"models": [model_id,...] 排序去重, "contexts": {model_id: context}}。
    网关不提供上下文信息时 contexts 为空；失败抛 LLMError。
    base_url 已含 /v1 时只试 /models，否则依次试 /models 与 /v1/models。
    timeout 默认跟随设置页「请求超时」（v0.76：不再用 15 秒硬编码——慢网关/冷启动
    拉取列表 15 秒内没响应就失败，纯属自缚手脚）。
    """
    if timeout is None:
        timeout = float(config.load_config().get("request_timeout", 300) or 300)
    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise LLMError("未填写 API 地址（base_url）。")
    if not (api_key or "").strip():
        raise LLMError("未填写 API Key。")
    # v1.139 修复「好几个 API 拉模型 404」：有些配置把完整聊天端点直接填进 base_url
    # （.../v1/chat/completions）。聊天请求有 _endpoint 兼容，但拉模型若直接在后面接
    # /models 会变成 .../v1/chat/completions/models → 404。这里先把聊天路径剥掉。
    base = re.sub(r"/chat/completions/?$", "", base, flags=re.IGNORECASE)
    base = re.sub(r"/completions/?$", "", base, flags=re.IGNORECASE)
    # 火山方舟订阅地址 /api/plan/v3 的 /models 不返回列表；同账号若允许，标准目录
    # 接口 /api/v3/models 可拉模型 ID——plan 地址自动优先尝试这个标准目录地址。
    plan_base = bool(re.match(r"^https?://[^/]+/api/plan/v\d+$", base, flags=re.IGNORECASE))
    # 兼容完整端点填法（vibecoding 习惯）：base_url 已含 /models 则直接用
    if base.endswith("/models"):
        candidates = [base]
    else:
        candidates = []
        if plan_base:
            _host = re.match(r"^(https?://[^/]+)", base, flags=re.IGNORECASE).group(1)
            candidates.append(_host + "/api/v3/models")
        candidates.append(base + "/models")
        if not plan_base:
            v1 = base + "/v1/models"
            if v1 not in candidates:
                candidates.append(v1)
    last_err = "无可用响应"
    plan_auth = False
    for url in candidates:
        try:
            r = _session().get(
                url, headers={"Authorization": "Bearer %s" % api_key.strip()},
                timeout=timeout)
            if r.status_code in (401, 403):
                body = (r.text or "").lower()
                if plan_base or "query context" in body:
                    plan_auth = True
                    last_err = "%s 返回 HTTP %s" % (url, r.status_code)
                    continue
                raise LLMError("拉取模型失败：%s 返回 HTTP %s（Key 无效或无权访问）"
                               % (url, r.status_code))
            if r.status_code != 200:
                last_err = "%s 返回 HTTP %s" % (url, r.status_code)
                continue
            ids, contexts = _parse_model_list(r.json())
            if ids:
                return {"models": sorted(set(ids)), "contexts": contexts}
            last_err = "%s 响应中无模型列表" % url
        except LLMError:
            raise   # 授权失败等已明确的原因直接抛出，不再试后续候选
        except Exception as e:
            last_err = "%s：%s" % (url, e)
    if plan_auth:
        raise LLMError(
            "该地址是火山方舟订阅（plan）接口，只提供聊天调用，不提供模型列表查询。"
            "请在「模型」栏直接手动填写模型名（如 glm-5-3-flash），不影响聊天使用。")
    raise LLMError("拉取模型失败：%s" % last_err)


def fetch_models(base_url, api_key, timeout=None):
    """从 OpenAI 兼容网关拉取可用模型列表（GET /models）。

    返回 [model_id, ...] 排序去重；失败抛 LLMError。base_url 已含 /v1 时只试
    /models，否则依次试 /models 与 /v1/models（部分网关两种路径均可）。
    timeout 默认跟随设置页「请求超时」。
    """
    return fetch_models_detailed(base_url, api_key, timeout)["models"]


# v1.139 模型上下文长度探测（事件范例「划分素材」按上下文一半切块用）。
# 网关 /models 里带 context_length / max_model_len 等字段时取之；不带就返回 None，
# 由调用方回退固定块大小。结果按 (base_url, model) 缓存，避免每次划分都请求列表。
_CTX_CACHE = {}
# 1 token ≈ 1.5 个汉字（中文为主的小说文本保守估算，宁可切小不撑爆上下文）
_CHARS_PER_TOKEN = 1.5

# v1.144 网关对 reasoning_effort 的「受支持上限」记忆（LM Studio 认 none/low/medium/high，
# 不认 max；有些中转站只认到 low）。
# 键 = (base_url, model, key)；值 = 该网关能接受的最高档（"" = 完全不认，不带参数）。
# 第一次 400 时把被拒的档降一档重试，并把这个上限存进该 API 配置，之后请求
# 如果设了更高档会被自动压到上限——受支持的档位（关/低/中/高）照常发送，不误伤。
_EFFORT_TIERS = ["none", "low", "medium", "high", "max"]
_EFFORT_CAP = {}

# v1.156 输出预算记忆：同一网关/模型在某个预算档撞过 length（思考吃满/截断）后，
# 记住它实际需要的 max_tokens；下一次同环节请求直接从该值起步，不必每章都先撞墙再翻倍。
# 键 = (base_url, model, 调用方传入的预算)；只记本次会话，不写用户配置——云端网关按
# max_tokens 占用 TPM 配额，别的环节仍按各自的保守预算发送。
_MT_HINT = {}

# v1.155 章节级“阶段续跑”缓存：一次 generate_draft 内已成功的 LLM 结果暂存；
# auto_run 因 429/超时重试整章时，前面的决断/推理/校验/初稿直接复用，只重发失败那一步，
# 不再整章重来（3500 字实测里商汤 TPM 一次失败要白跑十几分钟）。
_STAGE_CACHE = None


def begin_stage_cache(ctx):
    """开始/沿用某一章生成阶段的响应缓存（同一 ctx 不清空，供重试续跑）。"""
    global _STAGE_CACHE
    if _STAGE_CACHE is None or _STAGE_CACHE.get("ctx") != ctx:
        _STAGE_CACHE = {"ctx": ctx, "data": {}}


def end_stage_cache():
    global _STAGE_CACHE
    _STAGE_CACHE = None


def _effort_idx(v):
    try:
        return _EFFORT_TIERS.index(str(v or "").strip().lower())
    except (ValueError, AttributeError):
        return None


def context_chars(profile=None, timeout=None):
    """该配置所连模型的上下文长度，换算成「中文字符数」；拉不到返回 None。

    profile：配置名（str）或配置 dict；None = 当前通用配置。
    timeout：默认跟随设置页「请求超时」，不再写死 8 秒（用户明确要求所有超时
    都必须吃设置；探测失败只是回退 102400 字块，不该因此绕开用户配置）。
    """
    prof = None
    if isinstance(profile, dict):
        prof = profile
    elif isinstance(profile, str) and profile.strip():
        prof = profile_by_name(profile)
    if not prof:
        prof = config.pick_profile("all")
    if not prof:
        return None
    base = (prof.get("base_url") or "").strip()
    key = (prof.get("api_key") or "").strip()
    model = (prof.get("model") or "").strip()
    if not base or not key:
        return None
    ck = (base, model)
    if ck in _CTX_CACHE:
        return _CTX_CACHE[ck]
    ctx_tokens = None
    try:
        info = fetch_models_detailed(base, key, timeout=timeout)
        contexts = info.get("contexts") or {}
        if model in contexts:
            ctx_tokens = contexts[model]
        else:
            # 网关可能给完整 id（org/model）或别名：做包含匹配
            for mid, c in contexts.items():
                if model and (model in mid or mid in model):
                    ctx_tokens = c
                    break
    except Exception:
        ctx_tokens = None
    chars = None
    try:
        if ctx_tokens and int(ctx_tokens) > 0:
            chars = int(int(ctx_tokens) * _CHARS_PER_TOKEN)
    except (TypeError, ValueError):
        chars = None
    _CTX_CACHE[ck] = chars
    return chars


def chat(messages, temperature=None, max_tokens=None, json_mode=False,
         timeout=None, retries=None, role="all", profile=None, on_chunk=None,
         think_role=None, on_think=None, no_cache=False):
    """发起一次完全独立的对话请求。messages 必须由调用方携带完整上下文。

    role: all | decide | main_char | reason | main_plot | review | main_note | write | ...
          按用途从多 API 配置中挑一个 profile（主AI子分工未单独指定时回退 decide）。
    profile: 显式指定要用的 API 配置名（v0.56 拆书可单独选 API，绕过用途分工）。
             None = 按 role 走 pick_profile。
    on_chunk: v0.88 AI 对话页流式回调——每个 SSE content 分片到达时调用 on_chunk(片段)，
             实现「打字机式」实时显示；默认 None（既有调用方完全不受影响）。
    on_think: v1.43 AI 对话页思考气泡回调——模型先输出的推理思考
             （reasoning_content）分片逐段回调（可折叠思考气泡实时展示）；
             模型没有思考时永远不回调；默认 None（既有调用方完全不受影响）。
    think_role: v0.94 思考强度按功能——优先查 config role_thinking[think_role]，
               否则 role_thinking[role]，为空跟随全局 reasoning_effort。
               （拆书/导入/文风/对话/Agent 等用 profile 显式名时 role 恒为 all，
               需传 think_role 指定功能键才能命中各自的思考强度行。）
    """
    cfg = config.load_config()
    if profile is not None:
        prof = None
        for p in cfg.get("api_profiles", []) or []:
            if p.get("name") == profile:
                prof = p
                break
        if prof is None:
            prof = cfg.get("break_profile_obj") if isinstance(cfg.get("break_profile_obj"), dict) else None
        if not prof:
            raise LLMError("拆书指定的 API 配置「%s」不存在，请到设置页检查。" % profile)
    else:
        prof = config.pick_profile(role)
    if not prof or not (prof.get("api_key") or "").strip():
        raise LLMError("未设置 API Key，请先在「设置·API 配置」中填写并启用。")
    base_url = (prof.get("base_url") or "").strip().rstrip("/")
    api_key = (prof.get("api_key") or "").strip()
    if not base_url:
        raise LLMError("配置「%s」未设置 API 地址（base_url）。" % prof.get("name", "?"))

    url = _endpoint(base_url, "/chat/completions")
    if not url:
        raise LLMError("配置「%s」未设置 API 地址（base_url）。" % prof.get("name", "?"))
    # 用户设置优先：只要设置里填了 max_tokens，就用用户设置值（不再被各环节传入的
    # 小预算收敛/压小）；调用方不传且用户未设置时不带该参数，由网关/模型自己决定。
    if cfg.get("max_tokens"):
        mt = int(cfg.get("max_tokens"))
    elif max_tokens is not None:
        mt = max_tokens
    else:
        mt = None
    # v1.156 该模型在同等环节撞过预算墙 → 直接用上次翻倍后的值起步（仍不越过用户上限）
    _mt_base = int(mt) if mt else 0
    if _mt_base:
        _hint = _MT_HINT.get((base_url, prof.get("model") or "", _mt_base))
        if _hint and _hint > _mt_base:
            _user_max = int(cfg.get("max_tokens") or 0)
            mt = min(_hint, _user_max) if _user_max > 0 else _hint
    payload = {
        "model": prof.get("model") or "deepseek-chat",
        "messages": messages,
        "temperature": float(temperature if temperature is not None else cfg.get("temperature", 1.0)),
        # 用流式请求：部分网关（如商汤 token.sensenova.cn）对非流式返回空内容或 429，
        # 流式（SSE）是兼容度最高的调用方式（Qwen Code 等工具均走流式）。
        "stream": True,
    }
    if mt:
        payload["max_tokens"] = int(mt)
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    # 推理思考强度（参考 dsh 的 reasoning_effort）：None/空 = 不传、跟随 API 默认。
    # 推理模型不控制思考时每个请求先想很久（慢 + 消耗配额）；JSON 环节设 low/off 可显著提速。
    # v0.94 按功能覆盖：role_thinking[think_role or role] 非空时优先，否则全局。
    _rt = cfg.get("role_thinking") or {}
    _think_key = think_role or role
    _effort = _rt.get(_think_key) or ""
    # 主AI子分工未单独设思考强度时跟随主AI决断，保持拆分前后行为一致。
    if not _effort and _think_key in config.MAIN_AI_SUB_ROLES:
        _effort = _rt.get("decide") or ""
    if not _effort:
        _effort = cfg.get("reasoning_effort")
    _ekey = (base_url, prof.get("model") or "", api_key)
    # 网关上限记忆：第一次 400 后这里自动把设置过高的档压下来；受支持的档位照常发送
    _cap = _EFFORT_CAP.get(_ekey)
    if _cap is None:
        if prof.get("reasoning_effort_cap") is not None:
            _cap = prof.get("reasoning_effort_cap")
        elif prof.get("no_reasoning_effort"):
            # v1.143 老标记（当时一刀切"再不传"）作废：被拒档位由新逻辑按 400 重新学，
            # 否则 LM Studio 这类支持到 high 的网关会被永久误禁掉思考强度。
            _cap = None
    if _effort and _cap is not None:
        if _cap == "":
            _effort = ""
        else:
            _ei, _ci = _effort_idx(_effort), _effort_idx(_cap)
            if _ei is not None and _ci is not None and _ei > _ci:
                _effort = _EFFORT_TIERS[_ci]
    if _effort:
        payload["reasoning_effort"] = _effort

    # v1.155 阶段续跑缓存：命中则直接复用本章已成功的同一请求，
    # 不再重发（重试整章时只补失败阶段）。带 UI 流式回调的对话页不参与缓存。
    _cache_key = None
    if (_STAGE_CACHE is not None and not no_cache
            and on_chunk is None and on_think is None):
        try:
            import hashlib as _hl
            _blob = repr((payload, role, profile, think_role))
            _cache_key = _hl.md5(_blob.encode("utf-8", "ignore")).hexdigest()
            if _cache_key in _STAGE_CACHE["data"]:
                return _STAGE_CACHE["data"][_cache_key]
        except Exception:
            _cache_key = None

    headers = {
        "Authorization": "Bearer " + api_key,
        "Content-Type": "application/json",
    }

    def _do_post():
        """发起请求并读取响应正文。优先解析 SSE 流；非 SSE（完整 JSON）兜底。

        返回 (status, text, finish_reason, saw_reasoning)。
        finish_reason 为 "length" 表示输出被 max_tokens 截断；
        saw_reasoning 表示模型先输出了 thinking（reasoning_content）——推理模型的
        思考会消耗输出预算，正文可能因此为空，调用方按"预算截断"翻倍上限重试。
        """
        # v1.114 连接超时与读取超时分离：单值 timeout 会按用户设置的读取超时
        # （如 60000s）等连接建立——目标地址不可达/端口未开时"连预填充都没开始"
        # 却在干耗十几分钟。连接最多等 15 秒（本机/网关级），读取仍按用户设置。
        resp = _session().post(url, json=payload, headers=headers,
                               timeout=(min(15.0, float(timeout_s) or 15.0), timeout_s),
                               stream=True)
        if resp.status_code != 200:
            # 用 bytes 强制 UTF-8 解码：resp.text 会按 requests 猜的编码（可能
            # 无 charset 头时猜成 latin-1）解码，中文错误信息会乱码。
            return resp.status_code, resp.content.decode("utf-8", errors="replace"), None, False
        # v1.59 立即停止：注册活跃响应；外部 abort_active_resps() close 连接
        # 会让阻塞的流式读取抛 ConnectionError → 下方转 StopRequested。
        _register_resp(resp)
        try:
            parts = []
            raw_lines = []   # v1.131 非 SSE 兜底：iter_lines 已消耗流，不能再读 resp.content
            finish_reason = None
            current = ""
            saw_sse = False
            saw_reasoning = False
            # decode_unicode=False 拿原始 bytes，再强制 UTF-8 解码：
            # requests 的 iter_lines(decode_unicode=True) 依赖猜编码（无 charset 头时
            # 常误判 latin-1），中文正文会被解成乱码（UTF-8 字节按单字节码页解读）。
            for raw in resp.iter_lines(decode_unicode=False):
                # v0.55 果断停止：用户点停止 → 立即断开当前请求连接，丢弃半成品
                if _abort_check():
                    resp.close()
                    raise StopRequested("已请求停止")
                line = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
                raw_lines.append(line)
                # v1.131 SSE 注释/心跳行（": ping"）：不是数据，直接跳过。
                # 之前会落进 current 拼进 data，或（整段只有心跳时）被当成正文返回。
                if line.startswith(":"):
                    continue
                if not line:
                    if current:
                        saw_sse = True
                        data = current
                        current = ""
                        if data == "[DONE]":
                            break
                        try:
                            obj = json.loads(data)
                        except Exception:
                            # v1.150 77625 实测：限流错误被塞进 `data: : ping {error...}`——
                            # 以 `:` 开头，json.loads 必失败，若直接并入正文会把错误当章节吐出来。
                            # 剥掉冒号注释前缀再解析：是 error 走统一重试 / 报错，是心跳就跳过。
                            if data.lstrip().startswith(":"):
                                _m = data.find("{")
                                _core = data[_m:] if _m >= 0 else ""
                                try:
                                    _o = json.loads(_core)
                                except Exception:
                                    continue        # 纯心跳，跳过不并入正文
                                if isinstance(_o, dict) and _o.get("error"):
                                    _st_s = _stream_error_status(_o["error"])
                                    if _st_s:
                                        raise _StreamRetryable(
                                            _st_s, _err_text(_o["error"]))
                                    raise LLMError("网关流式返回错误：%s"
                                                   % _err_text(_o["error"]))
                                continue
                            # 单块解析失败：容忍多行 data / 内容含未转义换行等异常，
                            # 将该行原文并入（防止丢块导致 JSON 残缺），由 extract_json 兜底
                            parts.append(data)
                            continue
                        if isinstance(obj, dict) and obj.get("error"):
                            # v1.128 流中错误：限流/5xx 走统一重试（按用户设置
                            # retry_times/retry_interval 退避），其余立即报错
                            _st_st = _stream_error_status(obj["error"])
                            if _st_st:
                                raise _StreamRetryable(_st_st, _err_text(obj["error"]))
                            raise LLMError("网关流式返回错误：%s" % _err_text(obj["error"]))
                        choices = obj.get("choices") or []
                        if choices:
                            delta = choices[0].get("delta") or {}
                            # v0.74 推理模型：记录 thinking（reasoning_content）出现；正文在
                            # 思考后由 content 输出。不中断本次请求——llama.cpp 类网关每次请求
                            # 都从思考开始（首个 chunk 毫秒级到达、完整输出却要几十秒），
                            # 见了就中断等于把完整生成掐断、浪费已经在跑的计算。
                            # 预算不足（思考把 max_tokens 吃光）时由调用方在完整响应后翻倍重来。
                            if delta.get("reasoning_content") is not None:
                                saw_reasoning = True
                                if on_think:
                                    on_think(delta["reasoning_content"])
                            piece = delta.get("content")
                            if piece:
                                parts.append(piece)
                                if on_chunk:
                                    on_chunk(piece)
                            fr = choices[0].get("finish_reason")
                            if fr:
                                finish_reason = fr
                    continue
                if line.startswith("data:"):
                    chunk = line[5:].strip()
                    if current:
                        # 一个事件跨多行（异常但容忍）：续接到当前 data
                        current += chunk
                    else:
                        current = chunk
                elif current:
                    # data 事件内的非 data 行（被真实换行拆开）：续接
                    current += line
            if current:
                saw_sse = True
                data = current
                if data != "[DONE]":
                    try:
                        obj = json.loads(data)
                    except Exception:
                        # v1.150 心跳伪装错误行（data: : ping {error...}）同样剥离处理
                        if data.lstrip().startswith(":"):
                            _m = data.find("{")
                            _core = data[_m:] if _m >= 0 else ""
                            try:
                                _o = json.loads(_core)
                            except Exception:
                                obj = None        # 纯心跳：不并入正文
                            else:
                                if isinstance(_o, dict) and _o.get("error"):
                                    _st_s2 = _stream_error_status(_o["error"])
                                    if _st_s2:
                                        raise _StreamRetryable(
                                            _st_s2, _err_text(_o["error"]))
                                    raise LLMError("网关流式返回错误：%s"
                                                   % _err_text(_o["error"]))
                                obj = None
                        else:
                            parts.append(data)
                            obj = None
                    if isinstance(obj, dict) and obj.get("error"):
                        # v1.128 流中错误：限流/5xx 走统一重试，其余立即报错
                        _st_st2 = _stream_error_status(obj["error"])
                        if _st_st2:
                            raise _StreamRetryable(_st_st2, _err_text(obj["error"]))
                        raise LLMError("网关流式返回错误：%s" % _err_text(obj["error"]))
                    choices = (obj or {}).get("choices") or []
                    if choices:
                        delta = choices[0].get("delta") or {}
                        if delta.get("reasoning_content") is not None:
                            saw_reasoning = True
                        piece = delta.get("content")
                        if piece:
                            parts.append(piece)
                            if on_chunk:
                                on_chunk(piece)
                        if choices[0].get("finish_reason"):
                            finish_reason = choices[0]["finish_reason"]
            if saw_sse:
                return 200, "".join(parts), finish_reason, saw_reasoning
            # 非 SSE：网关直接返回完整 JSON（此处响应流已被上面的 iter_lines 读完，
            # 必须用收集到的原始行重建 body；v1.131 修：此前读 resp.content 会抛
            # RuntimeError "content already consumed"，把网关错误误报成"请求异常"）
            body = "\n".join(raw_lines).strip()
            # 只收到心跳/注释、没有任何数据：当作网关瞬时异常走统一重试，
            # 绝不把 ": ping" 之类的串当成正文返回（v1.131 实测抓到）。
            _body_lines = [ln for ln in body.splitlines() if ln.strip()]
            if not _body_lines or all(ln.lstrip().startswith(":") for ln in _body_lines):
                raise _StreamRetryable(503, "网关只返回心跳未返回内容（%s）"
                                       % (body[:80] or "空响应"))
            try:
                obj = json.loads(body)
            except Exception:
                return 200, body, None, False
            if isinstance(obj, dict) and obj.get("error"):
                # 网关用 200 + JSON error 报错：限流/5xx 同样走统一重试（v1.131）
                _st3 = _stream_error_status(obj["error"])
                if _st3:
                    raise _StreamRetryable(_st3, _err_text(obj["error"]))
                raise LLMError("网关返回错误：%s" % _err_text(obj["error"]))
            try:
                msg = obj["choices"][0]["message"]
                content = msg.get("content") or ""
                if msg.get("reasoning_content") is not None:
                    saw_reasoning = True
                    if on_think:
                        on_think(str(msg.get("reasoning_content") or ""))
                if on_chunk and content:
                    on_chunk(content)
                return 200, content, None, saw_reasoning
            except Exception:
                return 200, body, None, False
        except StopRequested:
            raise
        except requests.exceptions.ChunkedEncodingError:
            # 连接被 abort 主动 close（点停止）→ 立即转停止，不当作网络失败重试
            if _abort_check():
                raise StopRequested("已请求停止")
            raise
        except requests.exceptions.ConnectionError:
            if _abort_check():
                raise StopRequested("已请求停止")
            raise
        except Exception:
            # v1.103 兜底：连接被 close 时不同网关/requests 版本可能抛其它异常
            # （如 AttributeError: 'NoneType' object has no attribute 'read'）——
            # 只要停止事件已置位，一律视为「用户点停止」，干净转 StopRequested，
            # 不让用户看到"请求异常"这类吓人报错。
            if _abort_check():
                raise StopRequested("已请求停止")
            raise
        finally:
            _unregister_resp(resp)

    tries = int(retries if retries is not None else cfg.get("retry_times", 3))
    timeout_s = float(timeout if timeout is not None else cfg.get("request_timeout", 300))
    retry_interval = max(0.5, float(cfg.get("retry_interval", 3) or 3))   # 重试间隔（秒）
    rate_min_wait = max(0.5, float(cfg.get("rate_limit_min_wait", RATE_LIMIT_MIN_WAIT) or RATE_LIMIT_MIN_WAIT))
    # 统一重试：429/5xx/超时/网络错误全部按 tries 次尝试、固定间隔重试——
    # 用户设置的「重试次数」「重试间隔」对限流同样生效（429 额外保证最小等待
    # rate_min_wait，因为限流窗口按分钟计，等太短没意义；可在设置页调整）。
    last_err = None
    max_mt = int(payload.get("max_tokens") or 0)
    # 当服务端通过 400 错误告知 max_tokens 上限时记录，之后翻倍/降档都以它为准
    server_mt_max = None
    _mt_fallback = 0
    max_mt_cap = max_mt * 8 if max_mt else 0
    # v1.38 兼容：reasoning_effort 参数被网关拒绝（400）时去掉该参数重试一次。
    # 本地网关（LM Studio/llama.cpp）大多不认 OpenAI 的 reasoning_effort，
    # 用户一旦在设置页设了思考强度（全局或某功能行），请求就带该参数 → 400 报错。
    _effort_dropped = False
    for attempt in range(max(1, tries)):
        if _abort_check():
            raise StopRequested("已请求停止")
        try:
            # 预算升级内层循环（v0.74）：推理模型 thinking 中断 / 输出被截断 → 翻倍
            # max_tokens 再试。这是"预算升级"不是"失败重试"，不消耗 tries 次数——
            # 设置页重试次数=1 时推理模型也应正常（翻倍后一次成功）。
            while True:
                status, text, finish, saw_reasoning = _do_post()
                # v1.108 400-effort 降级放进内层 while：去掉非法 reasoning_effort 值
                # （如商汤/DeepSeek 系不认 "off"，合法值 none/minimal/low/…）后立即重试，
                # **不消耗外层重试次数**——此前靠 break 后外层 for 的 continue 再试一次，
                # retries=0/1（设置页"失败即报错"或重试 1 次）时降级后直接抛"请求失败"。
                if (status == 400 and not _effort_dropped
                        and payload.get("reasoning_effort")):
                    _old = str(payload.get("reasoning_effort") or "")
                    _idx = _effort_idx(_old)
                    if _idx is not None and _idx > 0:
                        _new = _EFFORT_TIERS[_idx - 1]
                        payload["reasoning_effort"] = _new
                    else:
                        payload.pop("reasoning_effort", None)
                        _new = ""
                    _effort_dropped = True
                    _EFFORT_CAP[_ekey] = _new
                    _saved = False
                    try:
                        _pname = prof.get("name") or ""
                        for _p in (cfg.get("api_profiles") or []):
                            if _p.get("name") == _pname:
                                _p["reasoning_effort_cap"] = _new
                                _p.pop("no_reasoning_effort", None)
                                break
                        config.save_config(cfg)
                        config._cache = None
                        _saved = True
                    except Exception:
                        pass
                    # v1.156 只说真话：配置没写成功就不能声称“已写入”（测试/只读环境会失败）
                    if not _saved:
                        _tail_note = ("本次请求已去掉该参数；配置写入失败，"
                                      "重开软件后可能再试一次。")
                    elif _new:
                        _tail_note = "已写入该 API 配置，之后请求不再超过 %s。" % _new
                    else:
                        _tail_note = "已写入该 API 配置，之后不再发送该参数。"
                    if _new:
                        _log("warn", "⚠ 该网关拒 reasoning_effort=%s（400），降一档到 %s 重试；%s"
                             % (_old, _new, _tail_note))
                    else:
                        _log("warn", "⚠ 该网关不支持 reasoning_effort=%s（400），"
                             "已去掉该参数重试；%s" % (_old, _tail_note))
                    _abort_sleep(0.5)
                    continue
                if status == 400:
                    # 服务端拒绝 max_tokens（如超出模型合法范围 [1, 393216]）：
                    # 从错误消息提取合法上限，降档后继续本次请求（不浪费重试次数）。
                    upper = _parse_mt_upper(text)
                    if (not upper and _mt_fallback < 8
                            and "max_tokens" in (text or "").lower()
                            and payload.get("max_tokens")):
                        cur_mt = int(payload["max_tokens"])
                        if cur_mt > 1024:
                            _mt_fallback += 1
                            upper = cur_mt // 2
                    if upper:
                        server_mt_max = upper
                        if payload.get("max_tokens") and int(payload["max_tokens"]) > upper:
                            payload["max_tokens"] = upper
                            _log("warn", "⚠ 服务端拒绝 max_tokens（上限 %d），降档到 %d 重试…"
                                 % (upper, upper))
                            _abort_sleep(1)
                            continue
                if status != 200:
                    break
                # 推理模型适配：思考（reasoning_content）与正文共享 max_tokens 预算，
                # _do_post 一见到 thinking 就中断本次请求（saw_reasoning + 空正文），
                # 这里立即翻倍 max_tokens 重来（不等它吃完预算白等）；正文在思考后输出。
                # 仍空才显式报错，绝不静默返回空正文（避免空章/空 JSON 假完成）。
                budget_eaten = saw_reasoning and not text
                if (budget_eaten or finish == "length") and max_mt:
                    limit = server_mt_max or max_mt_cap
                    if max_mt < limit:
                        # thinking 中断不用等；普通截断稍等一拍再重试
                        max_mt = min(limit, max_mt * 2)
                        payload["max_tokens"] = max_mt
                        # v1.114 预算翻倍不再静默：用户看到"一次调用等巨久"主要就是
                        # 推理模型思考吃满预算后反复整轮重生成，必须让界面知道在干什么
                        _log("warn", "⚠ 模型输出预算被%s吃满（max_tokens=%d），"
                             "自动把上限翻倍到 %d 整轮重试（该模型本会话记住此预算，"
                             "后续同环节直接用）…"
                             % ("思考" if budget_eaten else "截断", max_mt // 2, max_mt))
                        if not budget_eaten:
                            _abort_sleep(0.6)
                        continue
                if not text:
                    raise LLMError(
                        "模型未返回有效内容（推理模型思考过程占满输出预算，"
                        "已尝试加大 max_tokens 仍无正文）。可在「设置·API 配置」"
                        "为该配置关闭/调低思考强度，或改用非推理模型。")
                if _cache_key:
                    try:
                        _STAGE_CACHE["data"][_cache_key] = text
                    except Exception:
                        pass
                # v1.156 记住该模型实际需要的预算（仅当本次确实撞墙翻倍过）
                if _mt_base and max_mt > _mt_base:
                    _MT_HINT[(base_url, prof.get("model") or "", _mt_base)] = max_mt
                return text
            if status == 429:
                last_err = LLMError(
                    "HTTP 429 限流（服务端 tpm/rpm 超限）：%.120s"
                    "（若此前一直正常，多为同一 API Key 被多个应用/会话共享争抢额度；"
                    "将按设置的重试间隔自动重试，共 %d 次尝试）" % (text, tries))
                if attempt < tries - 1:
                    w = max(rate_min_wait, retry_interval)
                    _log("warn", "⚠ 限流 429（第 %d/%d 次尝试），%.0f 秒后自动重试…"
                         % (attempt + 1, tries, w))
                    _abort_sleep(w)
                    continue
                raise last_err
            if status in (500, 502, 503, 504):
                last_err = LLMError("HTTP %d: %.120s" % (status, text))
                if attempt < tries - 1:
                    _log("warn", "⚠ 服务端 %d 错误（第 %d/%d 次尝试），%.0f 秒后自动重试…"
                         % (status, attempt + 1, tries, retry_interval))
                    _abort_sleep(retry_interval)
                    continue
            if status == 404:
                # v1.139 用户明确要求「重试次数/间隔」必须生效：404 以前被当成
                # 永久配置错误直接抛，重试设置一次都用不上。部分中转站 404 是
                # 上游路由瞬时缺失/模型未就绪，按用户设置重试；次数用尽后仍给
                # 地址/模型名排查提示。400 仍视为请求体错误，不重试。
                last_err = LLMError(
                    "HTTP 404（接口路径或模型不存在）：%.160s" % text)
                if attempt < tries - 1:
                    _log("warn", "⚠ HTTP 404（第 %d/%d 次尝试），%.0f 秒后自动重试。"
                         "若一直 404，多半是 base_url 路径或模型名不对…"
                         % (attempt + 1, tries, retry_interval))
                    _abort_sleep(retry_interval)
                    continue
            if status in (400, 404):
                # 本地网关未加载模型：LM Studio 等对"未加载的模型名"直接 400
                # "No models loaded"（不自动加载、显卡不工作、日志无记录）——
                # 用户实测：文风校对 B 用 glm4.7 时"LM 日志没记录、显卡没开始工作"即此。
                # 给专属提示，而不是通用"检查模型名"排查文案。
                low = text.lower()
                if ("no models loaded" in low or "model not loaded" in low
                        or "not loaded" in low or "unloaded" in low
                        or "load a model" in low):
                    raise LLMError(
                        "HTTP %d: %.160s\n"
                        "⚠️ 本地模型未加载：这台本地网关当前没有加载该模型（星火笔无法替它"
                        "自动加载）。请打开 LM Studio 开发页把目标模型加载进来（加载后显卡"
                        "开始工作、日志有记录），再点设置页「拉取模型」核对模型名后重试。"
                        % (status, text))
                # 404/400 其余最常见原因：base_url 把完整端点（vibecoding 习惯）填进来了，
                # 或模型名/网关路径不对——给明确排查提示而不是一串裸错误
                raise LLMError(
                    "HTTP %d: %.160s\n排查提示：① 若 base_url 填的是完整端点"
                    "（如 .../chat/completions，vibecoding 习惯）已自动兼容，无需改；"
                    "② 检查「设置·API 配置」里该配置的 base_url 与模型名——可在设置页点"
                    "「拉取模型」看可用列表；③ 火山引擎豆包模型名需填端点 ID（ep-xxxx）。"
                    % (status, text))
            raise LLMError("HTTP %d: %.300s" % (status, text))
        except StopRequested:
            raise
        except _StreamRetryable as e:
            # v1.128 流中可重试错误（限流 429 / 服务端 5xx）：和 HTTP 状态码错误
            # 同一套退避重试——商汤等网关流中途 429 时此前直接失败（用户设置的重试
            # 次数/间隔用不上），现在按 retry_times/retry_interval 自动重试直到成功。
            _w = max(rate_min_wait, retry_interval) if e.status == 429 else retry_interval
            last_err = e
            if attempt < tries - 1:
                _log("warn", "⚠ 流式响应中断%s（第 %d/%d 次尝试），%.0f 秒后自动重试…"
                     % (("：限流 429" if e.status == 429 else "：服务端错误"),
                        attempt + 1, tries, _w))
                _abort_sleep(_w)
                continue
        except requests.exceptions.Timeout:
            last_err = LLMError("请求超时（%ds）" % timeout_s)
            if attempt < tries - 1:
                _log("warn", "⚠ 请求超时（%.0fs，第 %d/%d 次尝试），%.0f 秒后自动重试…"
                     % (timeout_s, attempt + 1, tries, retry_interval))
                _abort_sleep(retry_interval)
                continue
        except requests.exceptions.ConnectionError as e:
            last_err = LLMError("网络连接失败：%s" % (e or "无法连接到 API 地址"))
            if attempt < tries - 1:
                _log("warn", "⚠ 网络连接失败（第 %d/%d 次尝试），%.0f 秒后自动重试…"
                     % (attempt + 1, tries, retry_interval))
                _abort_sleep(retry_interval)
                continue
        except LLMError:
            raise
        except Exception as e:
            raise LLMError("请求异常：%s" % e)
    raise last_err or LLMError("请求失败")


def _parse_mt_upper(text):
    """从服务端 400 错误中提取 max_tokens 允许上限（兼容多种报错措辞）。"""
    t = str(text or "")
    pats = (
        r"max_tokens.{0,80}?\[\s*\d+\s*,\s*(\d+)\s*\]",
        r"max_tokens.{0,120}?(?:must be|should be|needs? to be|must not exceed|"
        r"cannot exceed|can't exceed|not exceed)\s*(?:less than or equal to|<=|≤|"
        r"no more than|at most|than)?\s*(\d+)",
        r"max_tokens.{0,160}?(?:supports? at most|at most|maximum[^\d]{0,40}|"
        r"不能超过|不超过|上限(?:为)?|最大(?:值|支持)?)[^\d]{0,20}(\d+)",
    )
    for pat in pats:
        m = re.search(pat, t, re.IGNORECASE)
        if m:
            try:
                u = int(m.group(1))
                if u > 0:
                    return u
            except Exception:
                pass
    return None


def _strip_json_fence(text):
    text = str(text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    return text


def _strip_trailing_commas(s):
    """去掉对象/数组末尾的多余逗号（只处理字符串之外的逗号）。"""
    out = []
    in_str = False
    esc = False
    n = len(s)
    i = 0
    while i < n:
        c = s[i]
        if in_str:
            out.append(c)
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            out.append(c)
            i += 1
            continue
        if c == ",":
            j = i + 1
            while j < n and s[j] in " \t\r\n":
                j += 1
            if j < n and s[j] in "}]":
                i += 1
                continue
        out.append(c)
        i += 1
    return "".join(out)


def _json_loads_lenient(s):
    """宽松解析：允许字符串内裸换行等控制字符、允许尾逗号。"""
    for cand in (s, _strip_trailing_commas(s)):
        try:
            return json.loads(cand, strict=False)
        except Exception:
            continue
    return None


def _json_looks_truncated(text):
    """输出里的 JSON 容器（对象/数组）有未闭合的（多半是被输出上限截断）。"""
    t = _strip_json_fence(text)
    pos = 0
    n = len(t)
    while pos < n:
        ib = t.find("{", pos)
        ia = t.find("[", pos)
        if ib == -1 and ia == -1:
            return False
        if ib == -1:
            start, op, cl = ia, "[", "]"
        elif ia == -1:
            start, op, cl = ib, "{", "}"
        elif ib < ia:
            start, op, cl = ib, "{", "}"
        else:
            start, op, cl = ia, "[", "]"
        depth = 0
        in_str = False
        esc = False
        end_limit = min(n, start + MAX_JSON_CHARS)
        closed = False
        for i in range(start, end_limit):
            c = t[i]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
                continue
            if c == '"':
                in_str = True
            elif c == op:
                depth += 1
            elif c == cl:
                depth -= 1
                if depth == 0:
                    closed = True
                    pos = i + 1
                    break
        if closed:
            continue
        if end_limit < n:
            return False  # 超过扫描上限（超长文本），不当作截断
        return True
    return False


def extract_json(text):
    """从模型输出中稳健地提取 JSON 对象（容忍前文噪声、尾逗号、字符串内换行）。"""
    if not text:
        return None
    text = _strip_json_fence(text)
    data = _json_loads_lenient(text)
    if data is not None:
        return data
    search = 0
    while True:
        start = text.find("{", search)
        if start == -1:
            return None
        depth = 0
        in_str = False
        esc = False
        end = -1
        for i in range(start, min(len(text), start + MAX_JSON_CHARS)):
            c = text[i]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
                continue
            if c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        if end == -1:
            return None
        data = _json_loads_lenient(text[start:end + 1])
        if data is not None:
            return data
        search = end + 1


def chat_json(system, user, temperature=None, max_tokens=None,
              timeout=None, retries=None, tag="json", role="all", profile=None,
              think_role=None, on_chunk=None):
    """请求 JSON 输出：默认不带 response_format（部分网关如商汤返回坏内容或报错），
    靠 extract_json 解析（支持 ```json 代码块）。

    v0.71 内容级重试：模型偶发返回**坏 JSON（解析失败）**属于瞬时错误——重新请求一次
    极大概率输出合格——自动重试（次数与设置页「重试次数」一致，默认 3），而非直接报错
    停下等用户手动重试；网络类错误（429/5xx/超时/网关 error chunk）已在 chat 内部按
    retries 重试，此处不重复处理（保持原样抛错）。仍失败才用 response_format 兜底一轮。

    JSON 环节（决断/推理/校验/战后/压缩/建卡等）输出都很小，未显式传 max_tokens 时
    默认**不限制**（v0.75：不设小预算卡推理模型的思考；网关/模型自己决定输出长度，
    提取到 JSON 即成功，云端也有服务端默认上限不会无限）。
    """
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    _cfg = config.load_config()
    # v1.226：至少 3 次——非 JSON 失败→JSON 模式失败（弱模型/本地网关常见）后还能退回普通请求一次
    attempts = max(3, int(retries if retries is not None
                          else _cfg.get("retry_times", 3) or 3))
    last_text = ""
    # 第一次先不带 response_format（兼容不支持 JSON 模式的网关）；解析失败后改用
    # response_format 重试（不再用同一种请求原样空转）。输出被截断时不原样重发，
    # 而是带上更大的输出上限重试。
    use_json_mode = False
    json_mode_refused = False
    cur_max_tokens = max_tokens
    for _ in range(attempts):
        try:
            text = chat(messages, temperature=temperature, max_tokens=cur_max_tokens,
                        json_mode=use_json_mode, timeout=timeout, retries=retries,
                        role=role, profile=profile, think_role=think_role,
                        on_chunk=on_chunk, no_cache=(_ > 0))
        except StopRequested:
            raise
        except LLMError as e:
            _es = str(e)
            if use_json_mode and ("response_format" in _es
                                  or "BadRequest" in _es
                                  or "json" in _es.lower()
                                  or "解析" in _es):
                use_json_mode = False  # JSON 模式被拒/返回坏 JSON → 退回普通请求
                json_mode_refused = True  # 不再反复尝试强制模式
                continue
            raise
        last_text = text or ""
        data = extract_json(last_text)
        if data is not None:
            return data
        if _json_looks_truncated(last_text):
            if cur_max_tokens:
                cur_max_tokens = int(cur_max_tokens) * 2
            else:
                cur_max_tokens = max(16384, len(last_text) * 2)
        elif not json_mode_refused:
            use_json_mode = True
    _err = LLMError("模型未返回有效 JSON（tag=%s）：%.300s"
                    % (tag, (last_text or "")[:300]))
    _err.last_text = last_text or ""
    raise _err

def chat_text(system, user, temperature=None, max_tokens=None,
              timeout=None, retries=None, role="all", tag="text", profile=None,
              on_chunk=None, think_role=None, no_cache=False):
    """请求纯文本输出。tag 仅用于日志标识，不影响请求。"""
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    return chat(messages, temperature=temperature, max_tokens=max_tokens,
                json_mode=False, timeout=timeout, retries=retries, role=role,
                profile=profile, on_chunk=on_chunk, think_role=think_role,
                no_cache=no_cache).strip()