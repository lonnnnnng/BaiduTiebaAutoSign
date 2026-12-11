# -*- coding:utf-8 -*-
import os
import sys
import requests
import hashlib
import time
import logging
import random
from typing import Dict, List, Optional, Union

# 配置日志（只输出到 stdout/stderr，CI 里直接进 Action 日志，不落本地文件）
# LOG_LEVEL=DEBUG 可看到列表分页、tbs 刷新、重签过程等细节
LOG_LEVEL = os.getenv('LOG_LEVEL', 'INFO').upper()
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[logging.StreamHandler()]
)
logger = logging.getLogger(__name__)

# 第三方库的 DEBUG 只有 HTTP 连接/响应行，会把业务日志淹没，统一压到 WARNING
for _noisy in ('urllib3', 'requests', 'charset_normalizer', 'urllib3.connectionpool'):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

# API 地址
TBS_URL = "http://tieba.baidu.com/dc/common/tbs"
LIKIE_URL = "http://c.tieba.baidu.com/c/f/forum/like"
SIGN_URL = "http://c.tieba.baidu.com/c/c/forum/sign"

# 请求头
HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 6.1; WOW64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/39.0.2171.71 Safari/537.36',
    'Connection': 'keep-alive',
    'Accept-Encoding': 'gzip, deflate',
    'Cache-Control': 'no-cache'
}

# 签到基础数据
SIGN_DATA = {
    '_client_type': '2',
    '_client_version': '9.7.8.0',
    '_phone_imei': '000000000000000',
    'model': 'MI+5',
    "net_type": "1",
}

# 常量
COOKIE = "Cookie"
BDUSS = "BDUSS"
EQUAL = r'='
EMPTY_STR = r''
TBS = 'tbs'
PAGE_NO = 'page_no'
ONE = '1'
TIMESTAMP = "timestamp"
DATA = 'data'
FID = 'fid'
SIGN_KEY = 'tiebaclient!!!'
UTF8 = "utf-8"
SIGN = "sign"
KW = "kw"

# 签到校验与结果输出配置
# SIGN_VERIFY=0 可关掉复检（更快，但无法发现「报成功其实没签上」）
VERIFY_ENABLED = os.getenv('SIGN_VERIFY', '1').lower() not in ('0', 'false', 'no', 'off', '')
VERIFY_DELAY = float(os.getenv('VERIFY_DELAY', '3.0'))  # 复检前基础等待秒数
VERIFY_RETRY = 1                                        # 复检请求失败时的额外重试次数
LIMIT_CODES = {'340011', '340013'}  # 限流/频率限制：复检拿到这些码只能算「无法确认」

# 关注列表分页
PAGE_SIZE = 50          # 单页条数（服务端可能再截断，靠循环翻页兜底）
MAX_PAGES = 20          # 最多翻 20 页，防止异常响应导致死循环
PAGE_RETRY = 1          # 单页请求失败时的重试次数

# tbs 刷新
TBS_REFRESH_EVERY = 30  # 每签这么多贴吧刷新一次 tbs
PROGRESS_EVERY = 50     # 每签这么多贴吧打一条进度，避免日志刷屏
# 340006 实测与 tbs 无关（刷新 tbs 后重签仍是 340006），不再放进这里
TBS_RETRY_CODES = set()
SHIELD_CODES = {'340006'}   # 吧被屏蔽 / 目录未审批：本来就签不了，不算脚本失败
RETRY_CODES = {'300004'}    # 服务端临时错误（加载数据失败）：重签一次大概率能成

# 单个贴吧的签到状态
STATUS_SUCCESS = 'success'          # 首次返回 0 且复检返回 160002，确认已计入
STATUS_ALREADY = 'already'          # 首次即返回 160002（今日已签到）
STATUS_FAILED = 'failed'            # 接口明确返回失败，或请求异常
STATUS_FAKE = 'fake_success'        # 首次报成功，但复检证明服务端没记录
STATUS_UNVERIFIED = 'unverified'    # 首次报成功，但复检拿不到结论
STATUS_SHIELDED = 'shielded'        # 吧被屏蔽 / 目录异常，本来无法签到

STATUS_LABELS = {
    STATUS_SUCCESS: '成功',
    STATUS_ALREADY: '已签',
    STATUS_FAILED: '失败',
    STATUS_FAKE: '假成功',
    STATUS_UNVERIFIED: '未确认',
    STATUS_SHIELDED: '被屏蔽',
}

# 全局会话
s = requests.Session()

def validate_bduss(bduss: str) -> bool:
    """验证BDUSS有效性"""
    return len(bduss) > 20 and '=' not in bduss

def safe_request(
    url: str, 
    method: str = 'get', 
    headers: Optional[Dict] = None, 
    data: Optional[Dict] = None, 
    retry: int = 3,
    delay_base: float = 1.5
) -> requests.Response:
    """
    安全的网络请求封装
    :param url: 请求URL
    :param method: 请求方法(get/post)
    :param headers: 请求头
    :param data: 请求数据
    :param retry: 重试次数
    :param delay_base: 基础延迟时间
    :return: Response对象
    """
    for i in range(retry):
        try:
            if method.lower() == 'get':
                response = s.get(url, headers=headers, timeout=10)
            else:
                response = s.post(url, headers=headers, data=data, timeout=10)
            
            response.raise_for_status()
            
            if not response.text.strip():
                raise ValueError("空响应内容")
                
            return response
        
        except Exception as e:
            logger.warning(f"请求失败(尝试 {i+1}/{retry}): {str(e)}")
            if i < retry - 1:
                wait_time = delay_base * (2 ** i) + random.uniform(0, 1)
                time.sleep(wait_time)
            continue
    
    raise Exception(f"请求失败，已达最大重试次数 {retry}")

def get_json_response(
    url: str, 
    method: str = 'get', 
    headers: Optional[Dict] = None, 
    data: Optional[Dict] = None,
    retry: int = 3
) -> Dict:
    """
    获取JSON格式响应
    :return: 解析后的JSON字典
    """
    response = safe_request(url, method, headers, data, retry=retry)
    try:
        return response.json()
    except ValueError as e:
        logger.error(f"JSON解析失败: {e}\n原始响应: {response.text[:200]}")
        raise

def encodeData(data: Dict) -> Dict:
    """
    生成签名参数
    :param data: 原始数据
    :return: 带签名的数据
    """
    s = EMPTY_STR
    for key in sorted(data.keys()):
        s += f"{key}={data[key]}"
    sign = hashlib.md5((s + SIGN_KEY).encode(UTF8)).hexdigest().upper()
    data.update({SIGN: sign})
    return data

def get_tbs(bduss: str) -> str:
    """
    获取tbs令牌
    :param bduss: 用户BDUSS
    :return: tbs字符串
    """
    logger.debug("开始获取tbs")
    headers = HEADERS.copy()
    headers.update({COOKIE: f"{BDUSS}={bduss}"})
    
    try:
        result = get_json_response(TBS_URL, headers=headers)
        if str(result.get('is_login', '')) != '1' or TBS not in result:
            raise ValueError(f"BDUSS 可能已失效（is_login={result.get('is_login')}）请重新获取")
        tbs = result[TBS]
        logger.debug("tbs获取成功")
        return tbs
    except Exception as e:
        logger.error(f"获取tbs失败: {e}")
        raise

def get_favorite(bduss: str) -> List[Dict]:
    """
    获取用户关注的贴吧列表：翻完所有页，按 fid 去重
    :param bduss: 用户BDUSS
    :return: [{'id': fid, 'name': 吧名}, ...]
    """
    logger.debug("开始获取关注的贴吧")
    forums = []
    seen = set()
    page_no = 1

    while page_no <= MAX_PAGES:
        data = {
            'BDUSS': bduss,
            '_client_type': '2',
            '_client_id': 'wappc_1534235498291_488',
            '_client_version': '9.7.8.0',
            '_phone_imei': '000000000000000',
            'from': '1008621y',
            'page_no': str(page_no),
            'page_size': str(PAGE_SIZE),
            'model': 'MI+5',
            'net_type': '1',
            'timestamp': str(int(time.time())),
            'vcode_tag': '11',
        }
        data = encodeData(data)

        res = None
        for attempt in range(PAGE_RETRY + 1):
            try:
                res = get_json_response(LIKIE_URL, 'post', HEADERS, data)
                break
            except Exception as e:
                logger.warning(f"获取第{page_no}页贴吧列表失败(尝试 {attempt+1}/{PAGE_RETRY+1}): {e}")
                if attempt < PAGE_RETRY:
                    time.sleep(2 + random.uniform(0, 1))

        if res is None:
            logger.error(f"获取第{page_no}页失败，列表可能不完整（已拿到 {len(forums)} 个吧，请人工核对）")
            break

        added = 0
        forum_list = res.get('forum_list') if isinstance(res.get('forum_list'), dict) else {}
        for forum_type in ('non-gconforum', 'gconforum'):
            items = forum_list.get(forum_type)
            if isinstance(items, dict):
                items = [items]
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                fid = str(item.get('id') or item.get('forum_id') or '').strip()
                name = str(item.get('name') or item.get('forum_name') or '').strip()
                if not fid or not name or fid in seen:
                    continue
                seen.add(fid)
                forums.append({'id': fid, 'name': name})
                added += 1

        has_more = str(res.get('has_more', '0'))
        logger.debug(f"第{page_no}页：新增 {added} 个吧，累计 {len(forums)} 个，has_more={has_more}")
        if has_more != '1':
            break
        page_no += 1
        time.sleep(random.uniform(1, 2))

    if page_no > MAX_PAGES:
        logger.warning(f"已翻到最大页数 {MAX_PAGES}，关注列表可能被截断")
    if not forums:
        logger.warning("没有拿到任何关注的贴吧，请检查 BDUSS 是否有效")
    logger.info(f"共获取到 {len(forums)} 个关注的贴吧（{page_no} 页）")
    return forums

def post_sign(
    bduss: str,
    tbs: str,
    fid: str,
    kw: str,
    retry: int = 2
) -> Dict:
    """
    发一次客户端签到请求（不判断结果）
    :param retry: 网络层重试次数，签到请求不宜多试，避免放大风控
    """
    data = SIGN_DATA.copy()
    data.update({
        BDUSS: bduss,
        FID: fid,
        KW: kw,
        TBS: tbs,
        TIMESTAMP: str(int(time.time()))
    })
    data = encodeData(data)
    return get_json_response(SIGN_URL, 'post', HEADERS, data, retry=retry)

def slim_resp(resp: Optional[Dict]) -> Dict:
    """
    只保留排查需要的字段，避免把整段响应写进结果文件
    """
    resp = resp or {}
    info = resp.get('user_info') if isinstance(resp.get('user_info'), dict) else {}
    code = resp.get('error_code')
    return {
        'error_code': '' if code is None else str(code),
        'error_msg': resp.get('error_msg') or '',
        'user_sign_rank': info.get('user_sign_rank', ''),
        'is_sign_in': info.get('is_sign_in', ''),
        'cont_sign_num': info.get('cont_sign_num', ''),
        'total_sign_num': info.get(
            'total_sign_num', info.get('cout_total_sing_num', info.get('cont_total_sign_num', ''))
        ),
    }

def verify_sign(
    bduss: str,
    tbs: str,
    fid: str,
    kw: str
) -> Dict:
    """
    复检：用同样的参数再签一次。
    服务端对「今日已签到」一律返回 160002，所以第二次拿到 160002
    就说明第一次的签到确实被记录；第二次仍返回 0，说明第一次是假成功。

    :return: {'ok': True(已计入) / False(未生效) / None(无法判断), 'code','msg','raw','error'}
    """
    time.sleep(max(0.0, VERIFY_DELAY) + random.uniform(0, 0.8))

    last_error = ''
    for attempt in range(VERIFY_RETRY + 1):
        try:
            resp = post_sign(bduss, tbs, fid, kw)
            code, msg = str(resp.get('error_code', '')), (resp.get('error_msg') or '')
            return {'ok': code == '160002', 'code': code, 'msg': msg, 'raw': resp, 'error': ''}
        except Exception as e:
            last_error = str(e)
            if attempt < VERIFY_RETRY:
                logger.warning(f"复检请求失败(尝试 {attempt+1}/{VERIFY_RETRY+1}): {e}，稍后重试")
                time.sleep(1.5 + random.uniform(0, 1))

    raise RuntimeError(last_error)

def client_sign(
    bduss: str, 
    tbs: str, 
    fid: str, 
    kw: str, 
    idx: int, 
    count: int
) -> Dict:
    """
    执行签到 + 校验，返回结构化记录
    :param bduss: 用户BDUSS
    :param tbs: tbs令牌
    :param fid: 贴吧fid
    :param kw: 贴吧名称
    :param idx: 当前索引
    :param count: 总贴吧数
    :return: {'kw','fid','status','reason','rank','first','verify','time'}
    """
    log_prefix = f"【{kw}】吧({idx+1}/{count})"

    record = {
        'kw': kw,
        'fid': fid,
        'status': STATUS_FAILED,
        'reason': '',
        'rank': '',
        'first': {},
        'verify': {},
        'time': time.strftime('%Y-%m-%d %H:%M:%S'),
    }

    # ---- 第一层：发签到请求 ----
    try:
        first = post_sign(bduss, tbs, fid, kw)
    except Exception as e:
        record['reason'] = f"签到请求异常: {e}"
        logger.error(f"{log_prefix} 签到异常: {e}")
        return record

    record['first'] = slim_resp(first)
    code = str(first.get('error_code', ''))
    error_msg = first.get('error_msg') or ''

    if code == '160002':
        record.update(status=STATUS_ALREADY, reason=error_msg or '今日已签到')
        return record

    if code in SHIELD_CODES:
        # 340006「贴吧目录出问题啦」= 吧被屏蔽/目录未审批，刷新 tbs 也没用
        record.update(
            status=STATUS_SHIELDED,
            reason=f"error_code={code} {error_msg or ''}（贴吧被屏蔽或目录异常，无法签到）".strip()
        )
        return record

    if code != '0':
        record.update(status=STATUS_FAILED, reason=f"error_code={code or '空'} error_msg={error_msg or '无'}")
        return record

    # ---- 第二层：返回 0，先看响应自带的签到信息 ----
    # 判定顺序：is_sign_in（官方布尔位）> user_sign_rank > 复检
    user_info = first.get('user_info') if isinstance(first.get('user_info'), dict) else None
    rank = str(user_info.get('user_sign_rank', '')).strip() if user_info else ''
    is_sign_in = str(user_info.get('is_sign_in', '')).strip() if user_info else ''
    record['rank'] = rank

    if is_sign_in not in ('', '0'):
        record.update(
            status=STATUS_SUCCESS,
            reason=f"is_sign_in={is_sign_in}，签到成功，rank={rank or '-'}"
        )
        return record

    if user_info is not None and is_sign_in == '' and rank not in ('', '0'):
        # 老版本响应没有 is_sign_in 字段时，退回用当天签到排名判断
        record.update(
            status=STATUS_SUCCESS,
            reason=f"响应未返回 is_sign_in，按 user_sign_rank={rank} 判定签到成功"
        )
        return record

    # 走到这里说明响应自检没通过，只有这种情况才复检
    suspect_reason = (
        "error_code=0 但响应里没有 user_info"
        if user_info is None
        else f"error_code=0 但 is_sign_in={is_sign_in or '缺失'}、user_sign_rank={rank or '空'}"
    )

    if not VERIFY_ENABLED:
        record.update(
            status=STATUS_UNVERIFIED,
            reason=f"{suspect_reason}，且未启用复检（SIGN_VERIFY=0），无法确认"
        )
        return record

    # ---- 第三层：复检 ----
    try:
        second = verify_sign(bduss, tbs, fid, kw)
    except Exception as e:
        second = {'ok': None, 'code': '', 'msg': '', 'raw': None, 'error': str(e)}

    record['verify'] = slim_resp(second.get('raw'))
    if second.get('error'):
        record['verify']['error'] = second['error']

    if second.get('ok') is True:
        record.update(
            status=STATUS_SUCCESS,
            reason=f"{suspect_reason}；复检返回 160002，确认已签到"
        )
    elif second.get('ok') is False:
        code2, msg2 = str(second.get('code', '')), second.get('msg') or ''
        if code2 in LIMIT_CODES or code2 in TBS_RETRY_CODES:
            # 被限流 / tbs 失效：只说明复检没做成，不能证明签到失败
            record.update(
                status=STATUS_UNVERIFIED,
                reason=(
                    f"{suspect_reason}；复检返回 error_code={code2} "
                    f"error_msg={msg2 or '无'}（限流或 tbs 失效），无法确认是否签到成功"
                )
            )
        else:
            record.update(
                status=STATUS_FAKE,
                reason=(
                    f"{suspect_reason}；复检仍返回 error_code={code2 or '空'} "
                    f"error_msg={msg2 or '无'}，服务端未记录签到"
                )
            )
    else:
        record.update(
            status=STATUS_UNVERIFIED,
            reason=f"{suspect_reason}；复检请求失败无法确认: {second.get('error') or '未知原因'}"
        )

    return record

def smart_delay(last_time: float, base_delay: float = 1.0) -> float:
    """
    智能延迟控制
    :param last_time: 上次请求时间戳
    :param base_delay: 基础延迟时间(秒)
    :return: 新的时间戳
    """
    elapsed = time.time() - last_time
    delay = max(0, base_delay + random.uniform(0.5, 1.5) - elapsed)
    time.sleep(delay)
    return time.time()

def empty_stats() -> Dict:
    """六种签到状态的计数容器"""
    return {k: 0 for k in (
        STATUS_SUCCESS, STATUS_ALREADY, STATUS_FAILED,
        STATUS_FAKE, STATUS_UNVERIFIED, STATUS_SHIELDED,
    )}

def describe_issue(rec: Dict, with_stats: bool = False) -> str:
    """
    把一条签到记录压成一行
    例：[失败] 某吧 (fid=123) | 首次 code=300004 加载数据失败 | 原因: ...
    :param with_stats: 是否附带 rank / is_sign_in / 连签 / 累计（DEBUG 逐吧明细用）
    """
    first = rec.get('first') or {}
    verify = rec.get('verify') or {}
    label = STATUS_LABELS.get(rec['status'], rec['status'])

    parts = [f"[{label}] {rec['kw']} (fid={rec['fid']})"]

    # DEBUG 逐吧明细时补上签到统计，方便核对签到是否真的生效
    if with_stats:
        def _v(key: str) -> str:
            value = first.get(key, '')
            return '-' if value is None or value == '' else str(value)
        parts.append(
            f"rank={_v('user_sign_rank')} is_sign_in={_v('is_sign_in')} "
            f"连签={_v('cont_sign_num')} 累计={_v('total_sign_num')}"
        )

    first_desc = f"首次 code={first.get('error_code') or '空'}"
    if first.get('error_msg'):
        first_desc += f" {first['error_msg']}"
    parts.append(first_desc)

    if verify.get('error_code') or verify.get('error_msg') or verify.get('error'):
        verify_desc = f"复检 code={verify.get('error_code') or '无'}"
        if verify.get('error_msg'):
            verify_desc += f" {verify['error_msg']}"
        if verify.get('error'):
            verify_desc += f" {verify['error']}"
        parts.append(verify_desc)

    # 失败且首次已带错误码时不再重复原因；假成功/未确认/异常需要额外说明
    if rec['status'] != STATUS_FAILED or not first.get('error_code'):
        parts.append(f"原因: {rec['reason']}")

    return ' | '.join(parts)

def report_issues(user_prefix: str, issues: List[Dict], total: int) -> None:
    """
    末尾统一汇总未签到成功的贴吧：
    - 被屏蔽：只列名单（吧本身签不了，无需处理）
    - 失败 / 假成功 / 未确认：逐条给错误码与原因，供排查
    """
    if not issues:
        logger.info(f"{user_prefix} {total} 个贴吧全部签到成功")
        return

    grouped = {}
    for rec in issues:
        grouped.setdefault(rec['status'], []).append(rec)

    order = [STATUS_FAILED, STATUS_FAKE, STATUS_UNVERIFIED, STATUS_SHIELDED]
    counts = ' / '.join(
        f"{STATUS_LABELS[s]} {len(grouped[s])}" for s in order if grouped.get(s)
    )
    logger.warning(f"{user_prefix} 未成功 {len(issues)}/{total} 个贴吧（{counts}）")

    # 需要排查的逐条列出
    for status in order:
        if status == STATUS_SHIELDED:
            continue
        for rec in grouped.get(status) or []:
            logger.warning(f"{user_prefix}   {describe_issue(rec)}")

    # 被屏蔽的只给名单
    shielded = grouped.get(STATUS_SHIELDED) or []
    if shielded:
        names = '、'.join(r['kw'] for r in shielded)
        logger.warning(
            f"{user_prefix}   被屏蔽 {len(shielded)} 个（无法签到，可忽略）：{names}"
        )


def emit_annotation(level: str, message: str) -> None:
    """GitHub Actions 里输出注解（只提示，不改变退出码），本地运行则跳过"""
    if os.getenv('GITHUB_ACTIONS') == 'true':
        print(f"::{level}::{message}")

def main():
    global s

    # 从环境变量获取BDUSS
    bduss_env = os.getenv('BDUSS', '')
    if not bduss_env:
        logger.error("未检测到BDUSS环境变量")
        sys.exit(1)

    bduss_list = [b.strip() for b in bduss_env.split('#') if validate_bduss(b.strip())]
    if not bduss_list:
        logger.error("没有有效的BDUSS")
        sys.exit(1)

    logger.info(f"开始处理 {len(bduss_list)} 个用户")
    failed_users = 0

    for user_idx, bduss in enumerate(bduss_list, 1):
        user_prefix = f"用户{user_idx}/{len(bduss_list)}"
        logger.info(f"{user_prefix} 开始处理")

        # 每个账号独立 Session，避免多账号之间 cookie 串号
        s = requests.Session()

        try:
            # 获取tbs
            tbs = get_tbs(bduss)

            # 获取贴吧列表（已翻完所有页并按 fid 去重）
            forums = get_favorite(bduss)
            if not forums:
                logger.info(f"{user_prefix} 没有获取到关注的贴吧")
                continue

            total_forums = len(forums)
            last_request_time = time.time()
            stats = empty_stats()
            issues = []

            # 逐个贴吧签到；成功的不打日志，未成功的收集到 issues 末尾统一汇总
            for forum_idx, forum in enumerate(forums, 1):
                fid = str(forum.get('id') or '').strip()
                kw = str(forum.get('name') or '').strip()

                # 列表里字段缺失时只跳过这一个吧，不能中断整个用户
                if not fid or not kw:
                    record = {
                        'kw': kw or '(未知吧名)',
                        'fid': fid or '-',
                        'status': STATUS_FAILED,
                        'reason': '关注列表里缺少 fid 或吧名，已跳过',
                        'first': {},
                        'verify': {},
                        'time': time.strftime('%Y-%m-%d %H:%M:%S'),
                    }
                    stats[STATUS_FAILED] += 1
                    issues.append(record)
                    continue

                last_request_time = smart_delay(last_request_time)

                # 每10个贴吧增加额外延迟
                if forum_idx % 10 == 0:
                    extra_delay = random.uniform(5, 10)
                    time.sleep(extra_delay)

                # 定期刷新 tbs，避免长跑后过期
                if forum_idx > 1 and (forum_idx - 1) % TBS_REFRESH_EVERY == 0:
                    try:
                        tbs = get_tbs(bduss)
                        logger.debug(f"{user_prefix} 已刷新 tbs（第{forum_idx}个吧开始前）")
                    except Exception as e:
                        logger.warning(f"{user_prefix} 刷新 tbs 失败，继续用旧 tbs: {e}")

                result = client_sign(
                    bduss=bduss,
                    tbs=tbs,
                    fid=fid,
                    kw=kw,
                    idx=forum_idx-1,
                    count=total_forums
                )

                # tbs 失效：刷新后原样重签一次
                first_code = str((result.get('first') or {}).get('error_code') or '')
                if result.get('status') == STATUS_FAILED and first_code in TBS_RETRY_CODES:
                    logger.debug(f"{user_prefix} 【{kw}】返回 {first_code}（tbs 失效），刷新 tbs 后重签一次")
                    try:
                        tbs = get_tbs(bduss)
                        result = client_sign(
                            bduss=bduss,
                            tbs=tbs,
                            fid=fid,
                            kw=kw,
                            idx=forum_idx-1,
                            count=total_forums
                        )
                    except Exception as e:
                        logger.error(f"{user_prefix} 刷新 tbs 失败，【{kw}】保持失败状态: {e}")

                # 服务端临时错误：直接重签一次（不需要刷新 tbs）
                if result.get('status') == STATUS_FAILED and first_code in RETRY_CODES:
                    logger.debug(f"{user_prefix} 【{kw}】返回 {first_code}（服务端临时错误），重签一次")
                    time.sleep(1.5 + random.uniform(0, 1))
                    result = client_sign(
                        bduss=bduss,
                        tbs=tbs,
                        fid=fid,
                        kw=kw,
                        idx=forum_idx-1,
                        count=total_forums
                    )

                status = result.get('status') or STATUS_FAILED
                stats[status] = stats.get(status, 0) + 1
                if status not in (STATUS_SUCCESS, STATUS_ALREADY):
                    issues.append(result)
                else:
                    # 成功/已签默认不打印，DEBUG 时逐吧输出，便于核对是否真生效
                    logger.debug(f"{user_prefix} {describe_issue(result, with_stats=True)}")

                if forum_idx % PROGRESS_EVERY == 0 and forum_idx < total_forums:
                    logger.info(f"{user_prefix} 进度 {forum_idx}/{total_forums}")

            logger.info(
                f"{user_prefix} 处理完成: 共 {total_forums} 个贴吧, "
                f"成功 {stats[STATUS_SUCCESS]}, 已签 {stats[STATUS_ALREADY]}, "
                f"失败 {stats[STATUS_FAILED]}, 被屏蔽 {stats[STATUS_SHIELDED]}, "
                f"假成功 {stats[STATUS_FAKE]}, 未确认 {stats[STATUS_UNVERIFIED]}"
            )

            # 末尾汇总未成功的贴吧（被屏蔽只列名单，其余逐条给原因）
            report_issues(user_prefix, issues, total_forums)

            # 被屏蔽的吧本来就签不了，不算「签到没成功」，不计入警告
            bad = stats[STATUS_FAILED] + stats[STATUS_FAKE] + stats[STATUS_UNVERIFIED]
            if bad:
                emit_annotation('warning', f"{user_prefix} 有 {bad} 个贴吧没有签到成功")

        except Exception as e:
            failed_users += 1
            logger.error(f"{user_prefix} 处理过程中出错: {str(e)}", exc_info=True)
            continue

    logger.info("所有用户处理完成")
    if failed_users == len(bduss_list):
        sys.exit(1)

if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        logger.info("程序被用户中断")
    except Exception as e:
        logger.error(f"程序运行出错: {str(e)}")
