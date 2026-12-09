# -*- coding:utf-8 -*-
import os
import sys
import requests
import hashlib
import time
import logging
import random
import json
from typing import Dict, List, Optional, Union

# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler('tieba_sign.log', encoding='utf-8')
    ]
)
logger = logging.getLogger(__name__)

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
VERIFY_DELAY = float(os.getenv('VERIFY_DELAY', '1.2'))  # 复检前基础等待秒数
RESULT_FILE = os.getenv('SIGN_RESULT_FILE', 'sign_result.json')

# 单个贴吧的签到状态
STATUS_SUCCESS = 'success'          # 首次返回 0 且复检返回 160002，确认已计入
STATUS_ALREADY = 'already'          # 首次即返回 160002（今日已签到）
STATUS_FAILED = 'failed'            # 接口明确返回失败，或请求异常
STATUS_FAKE = 'fake_success'        # 首次报成功，但复检证明服务端没记录
STATUS_UNVERIFIED = 'unverified'    # 首次报成功，但复检拿不到结论

STATUS_LABELS = {
    STATUS_SUCCESS: '成功',
    STATUS_ALREADY: '已签',
    STATUS_FAILED: '失败',
    STATUS_FAKE: '假成功',
    STATUS_UNVERIFIED: '未确认',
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
    data: Optional[Dict] = None
) -> Dict:
    """
    获取JSON格式响应
    :return: 解析后的JSON字典
    """
    response = safe_request(url, method, headers, data)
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
    logger.info("开始获取tbs")
    headers = HEADERS.copy()
    headers.update({COOKIE: f"{BDUSS}={bduss}"})
    
    try:
        result = get_json_response(TBS_URL, headers=headers)
        if result.get('is_login') == 0 or TBS not in result:
            raise ValueError("BDUSS 可能已失效，请重新获取")
        tbs = result[TBS]
        logger.info("tbs获取成功")
        return tbs
    except Exception as e:
        logger.error(f"获取tbs失败: {e}")
        raise

def get_favorite(bduss: str) -> List[Dict]:
    """
    获取用户关注的贴吧列表
    :param bduss: 用户BDUSS
    :return: 贴吧列表
    """
    logger.info("开始获取关注的贴吧")
    forums = []
    page_no = 1
    page_size = 200
    
    while True:
        data = {
            'BDUSS': bduss,
            '_client_type': '2',
            '_client_id': 'wappc_1534235498291_488',
            '_client_version': '9.7.8.0',
            '_phone_imei': '000000000000000',
            'from': '1008621y',
            'page_no': str(page_no),
            'page_size': str(page_size),
            'model': 'MI+5',
            'net_type': '1',
            'timestamp': str(int(time.time())),
            'vcode_tag': '11',
        }
        data = encodeData(data)
        
        try:
            res = get_json_response(LIKIE_URL, 'post', HEADERS, data)
            
            # 处理返回数据
            if 'forum_list' in res:
                for forum_type in ['non-gconforum', 'gconforum']:
                    if forum_type in res['forum_list']:
                        items = res['forum_list'][forum_type]
                        if isinstance(items, list):
                            forums.extend(items)
                        elif isinstance(items, dict):
                            forums.append(items)
            
            # 检查是否还有更多
            if res.get('has_more') != '1':
                break
                
            page_no += 1
            time.sleep(random.uniform(1, 2))
            
        except Exception as e:
            logger.error(f"获取贴吧列表出错: {e}")
            break
    
    logger.info(f"共获取到 {len(forums)} 个关注的贴吧")
    return forums

def post_sign(
    bduss: str,
    tbs: str,
    fid: str,
    kw: str
) -> Dict:
    """
    发一次客户端签到请求（不判断结果）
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
    return get_json_response(SIGN_URL, 'post', HEADERS, data)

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

    resp = post_sign(bduss, tbs, fid, kw)
    code, msg = str(resp.get('error_code', '')), (resp.get('error_msg') or '')
    ok = True if code == '160002' else False
    return {'ok': ok, 'code': code, 'msg': msg, 'raw': resp, 'error': ''}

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
    logger.info(f"{log_prefix} 开始签到")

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
        logger.info(f"{log_prefix} {record['reason']}")
        return record

    if code != '0':
        record.update(status=STATUS_FAILED, reason=f"error_code={code or '空'} error_msg={error_msg or '无'}")
        logger.warning(f"{log_prefix} 签到失败，{record['reason']}")
        return record

    # ---- 第二层：返回 0，先看响应自带的签到信息 ----
    user_info = first.get('user_info') if isinstance(first.get('user_info'), dict) else None
    rank = str(user_info.get('user_sign_rank', '')) if user_info else ''
    record['rank'] = rank

    if user_info is None:
        record.update(
            status=STATUS_FAKE,
            reason="error_code=0 但响应里没有 user_info，服务端未返回签到信息"
        )
        logger.warning(f"{log_prefix} 疑似假成功：{record['reason']}")
        return record

    if rank in ('', '0'):
        record.update(
            status=STATUS_FAKE,
            reason=f"error_code=0 但 user_sign_rank={rank or '空'}，签到未真正计入"
        )
        logger.warning(f"{log_prefix} 疑似假成功：{record['reason']}")
        return record

    if not VERIFY_ENABLED:
        record.update(
            status=STATUS_SUCCESS,
            reason=f"未复检（SIGN_VERIFY=0），仅凭 error_code=0，rank={rank}"
        )
        logger.info(f"{log_prefix} 签到成功，第{rank}个签到（未复检）")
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
            reason=f"复检返回 160002，确认已签到，rank={rank}"
        )
        logger.info(f"{log_prefix} 签到成功，第{rank}个签到（已复检）")
    elif second.get('ok') is False:
        code2, msg2 = second.get('code', ''), second.get('msg') or ''
        record.update(
            status=STATUS_FAKE,
            reason=(
                f"首次返回 error_code=0（rank={rank}），"
                f"复检仍返回 error_code={code2 or '空'} error_msg={msg2 or '无'}，服务端未记录签到"
            )
        )
        logger.warning(f"{log_prefix} 假成功：{record['reason']}")
    else:
        record.update(
            status=STATUS_UNVERIFIED,
            reason=(
                f"首次返回 error_code=0（rank={rank}），复检请求失败无法确认: "
                f"{second.get('error') or '未知原因'}"
            )
        )
        logger.warning(f"{log_prefix} 无法确认：{record['reason']}")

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
    """五种签到状态的计数容器"""
    return {k: 0 for k in (STATUS_SUCCESS, STATUS_ALREADY, STATUS_FAILED, STATUS_FAKE, STATUS_UNVERIFIED)}

def describe_issue(rec: Dict) -> str:
    """
    把一条非成功记录压成一行，便于在日志里直接对账
    """
    first = rec.get('first') or {}
    verify = rec.get('verify') or {}
    return (
        f"[{STATUS_LABELS.get(rec['status'], rec['status'])}] {rec['kw']} (fid={rec['fid']}) | "
        f"首次 error_code={first.get('error_code') or '空'} "
        f"error_msg={first.get('error_msg') or '无'} | "
        f"复检 error_code={verify.get('error_code') or '无'} "
        f"error_msg={verify.get('error_msg') or '无'} | "
        f"{rec.get('time', '')} | 原因: {rec['reason']}"
    )

def write_result_file(results: List[Dict]) -> None:
    """
    把本次签到明细写成 JSON，方便事后排查（CI 里也可作为 artifact 上传）
    """
    try:
        payload = {
            'time': time.strftime('%Y-%m-%d %H:%M:%S'),
            'verify_enabled': VERIFY_ENABLED,
            'verify_delay': VERIFY_DELAY,
            'users': results,
        }
        with open(RESULT_FILE, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        logger.info(f"签到明细已写入 {RESULT_FILE}")
    except Exception as e:
        logger.warning(f"写入结果文件 {RESULT_FILE} 失败: {e}")

def write_step_summary(results: List[Dict]) -> None:
    """
    GitHub Actions 里把结果直接写到运行摘要页；本地运行则跳过
    """
    summary_path = os.getenv('GITHUB_STEP_SUMMARY')
    if not summary_path:
        return

    def esc(text) -> str:
        return str(text).replace('|', r'\|').replace('\n', ' ')

    try:
        lines = ['## 贴吧签到结果', '']
        if not VERIFY_ENABLED:
            lines.append('> 注意：SIGN_VERIFY=0，本次未做复检，「成功」仅代表接口返回 error_code=0。')
            lines.append('')

        for r in results:
            st = r.get('stats') or empty_stats()
            lines.append(
                f"**用户{r['user']}**：共 {r['total']} 个吧 —— "
                f"成功 {st[STATUS_SUCCESS]} / 已签 {st[STATUS_ALREADY]} / "
                f"失败 {st[STATUS_FAILED]} / 假成功 {st[STATUS_FAKE]} / 未确认 {st[STATUS_UNVERIFIED]}"
            )
            if r.get('error'):
                lines.append(f"")
                lines.append(f"处理出错：{esc(r['error'])}")
            lines.append('')

            issues = r.get('issues') or []
            if issues:
                lines.append('| 状态 | 吧名 | fid | 首次返回 | 复检返回 | 原因 |')
                lines.append('| --- | --- | --- | --- | --- | --- |')
                for it in issues:
                    first = it.get('first') or {}
                    verify = it.get('verify') or {}
                    lines.append(
                        f"| {STATUS_LABELS.get(it['status'], it['status'])} | {esc(it['kw'])} | {esc(it['fid'])} | "
                        f"{esc(first.get('error_code') or '-')}:{esc(first.get('error_msg') or '-')} | "
                        f"{esc(verify.get('error_code') or '-')}:{esc(verify.get('error_msg') or '-')} | "
                        f"{esc(it['reason'])} |"
                    )
                lines.append('')

        if not any(r.get('issues') for r in results):
            lines.append('本次所有贴吧均已签到或已签，无异常。')

        with open(summary_path, 'a', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n')
    except Exception as e:
        logger.warning(f"写入 GitHub Step Summary 失败: {e}")

def main():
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
    results = []
    
    for user_idx, bduss in enumerate(bduss_list, 1):
        user_prefix = f"用户{user_idx}/{len(bduss_list)}"
        logger.info(f"{user_prefix} 开始处理")
        
        try:
            # 获取tbs
            tbs = get_tbs(bduss)
            
            # 获取贴吧列表
            forums = get_favorite(bduss)
            if not forums:
                logger.info(f"{user_prefix} 没有获取到关注的贴吧")
                results.append({'user': user_idx, 'total': 0, 'stats': empty_stats(), 'issues': []})
                continue
                
            total_forums = len(forums)
            last_request_time = time.time()
            stats = empty_stats()
            issues = []
            records = []
            
            # 逐个贴吧签到
            for forum_idx, forum in enumerate(forums, 1):
                last_request_time = smart_delay(last_request_time)
                
                # 每10个贴吧增加额外延迟
                if forum_idx % 10 == 0:
                    extra_delay = random.uniform(5, 10)
                    time.sleep(extra_delay)
                
                res = client_sign(
                    bduss=bduss,
                    tbs=tbs,
                    fid=forum['id'],
                    kw=forum['name'],
                    idx=forum_idx-1,
                    count=total_forums
                )
                status = res.get('status') or STATUS_FAILED
                records.append(res)
                stats[status] = stats.get(status, 0) + 1
                if status not in (STATUS_SUCCESS, STATUS_ALREADY):
                    issues.append(res)
                
            logger.info(
                f"{user_prefix} 处理完成: 共 {total_forums} 个贴吧, "
                f"成功 {stats[STATUS_SUCCESS]}, 已签 {stats[STATUS_ALREADY]}, "
                f"失败 {stats[STATUS_FAILED]}, 假成功 {stats[STATUS_FAKE]}, "
                f"未确认 {stats[STATUS_UNVERIFIED]}"
            )
            if issues:
                logger.warning(f"{user_prefix} 有 {len(issues)} 个贴吧未确认签到，逐条明细：")
                for rec in issues:
                    logger.warning(f"{user_prefix} {describe_issue(rec)}")
            else:
                logger.info(f"{user_prefix} 所有贴吧均已确认签到")

            results.append({
                'user': user_idx,
                'total': total_forums,
                'stats': stats,
                'issues': issues,
                'forums': records,
            })
            
        except Exception as e:
            failed_users += 1
            logger.error(f"{user_prefix} 处理过程中出错: {str(e)}")
            results.append({
                'user': user_idx,
                'total': 0,
                'stats': empty_stats(),
                'issues': [],
                'error': str(e),
            })
            continue
    
    write_result_file(results)
    write_step_summary(results)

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
