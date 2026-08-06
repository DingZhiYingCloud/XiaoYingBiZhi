import base64
import hashlib
import json
import os
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests
from dotenv import load_dotenv
from lxml import etree
from urllib.parse import quote, urlparse

# 独立运行（python main.py）时加载项目根目录 .env；
# 被 Django 导入时 settings.py 已 load_dotenv，重复加载幂等无副作用
load_dotenv(Path(__file__).resolve().parent.parent.parent / '.env')

# 哲风壁纸基础配置
BASE_URL = "https://haowallpaper.com"

# 91HTTP 动态代理获取接口（由 XiaoYingAPI 项目提供）：
# 哲风对访客 IP 有每日下载配额，下载真实原图时经代理批量尝试可绕过。
# 根域名在 .env 的 PROXY_API_BASE_URL 配置，部署上线时改为线上 API 域名即可
PROXY_API_BASE_URL = os.getenv('PROXY_API_BASE_URL', 'http://127.0.0.1:8000').strip().rstrip('/')
PROXY_API_URL = f'{PROXY_API_BASE_URL}/api/ProxyIp/91http/proxies'

# 分类列表（哲风壁纸自身分类体系）：
# - name：站内展示名（已重新命名，避免与原站一致；语义与原站分类对应）
# - orig_name：原站分类名（详情页解析出的原站分类名按此字段匹配，勿改动）
# - path：站内路由标识（与 Web 层分类路由 /<path>/ 对应）
# - typeId：网站分类筛选参数；手机壁纸是站点独立入口（/mobileView），非 typeId 分类，故置空
CATEGORIES = [
    {'name': '竖屏壁纸', 'orig_name': '手机壁纸', 'path': 'mobile', 'typeId': None},
    {'name': '魅力佳人', 'orig_name': '魅力｜迷人', 'path': 'meili', 'typeId': '35c203f75643ac7803b8f706fa91ef40'},
    {'name': '原创艺术', 'orig_name': '自制｜艺术', 'path': 'zizhi', 'typeId': 'ea0a4b100d440b83f2feec8abbd3d9e1'},
    {'name': '悠闲时光', 'orig_name': '安逸｜自由', 'path': 'anyi', 'typeId': '760943d7b1ac898ff9eb31900cbf5df7'},
    {'name': '太空星云', 'orig_name': '科幻｜星云', 'path': 'kehuan', 'typeId': '55bcd42f60c4631af0a90bacec892958'},
    {'name': '动漫乐园', 'orig_name': '动漫｜二次元', 'path': 'dongman', 'typeId': '553dff627434cc5683a776216c6045d2'},
    {'name': '自然风光', 'orig_name': '自然｜风景', 'path': 'ziran', 'typeId': '0202b9e54c3e843a4e70dc0150399d11'},
    {'name': '游戏世界', 'orig_name': '游戏｜玩具', 'path': 'youxi', 'typeId': '15ea11c65ce0d00c1e4bf042a66dbe15'},
    {'name': '极客代码', 'orig_name': '程序｜代码', 'path': 'chengxu', 'typeId': '25e2d674a895d54b467a9e4820a12e04'},
    {'name': '更多分类', 'orig_name': '未定义', 'path': 'weiding', 'typeId': 'ef9afbc2abbafdb6c414df491842c735'},
]

# 浏览器请求头：哲风为 Nuxt SSR，常规 UA 即可，无需 WAF 对抗
REQUEST_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,"
              "image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Accept-Encoding": "gzip, deflate, br, zstd",
    "Upgrade-Insecure-Requests": "1",
    "Referer": BASE_URL,
}

# 标题统一带「哲风壁纸」后缀，展示时去除
_SUFFIX_RE = re.compile(r'「哲风壁纸」\s*$')
# 壁纸详情 ID 提取：/homeViewLook/<id>（电脑壁纸）或 /mobileViewLook/<id>（手机壁纸）
_DETAIL_ID_RE = re.compile(r'/(?:homeViewLook|mobileViewLook)/(\d+)')

# 全局 Session：复用 Cookie 减少重复握手
_session = None


def _get_session():
    """懒加载全局 Session"""
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers.update(REQUEST_HEADERS)
    return _session


def _gen_ask_id():
    """生成验证码授权用的 askId（模仿前端 ack:_<时间戳><随机数>）

    该值同时用于 Cookie askId 与请求头 token（前者 URL 编码，后者原值）
    """
    return f'ack:_{int(time.time())}{random.randint(10**17, 10**18 - 1)}'


def _solve_pow(salt, target, max_number):
    """SHA-256 Proof-of-Work：穷举 number ∈ [0, max_number]

    使 sha256(salt + str(number)) == target（challenge 响应中的 challenge 字段）。
    无解返回 None（实际 maxnumber 内必有解）
    """
    for n in range(max_number + 1):
        if hashlib.sha256(f'{salt}{n}'.encode()).hexdigest() == target:
            return n
    return None


def _fetch_proxies(num=10):
    """从本地接口获取 91HTTP 动态代理列表

    代理不稳定（可用率约 6 成），故批量获取、并发尝试；接口异常或返回
    空时返回空列表（调用方回退直连）

    Args:
        num: 单次获取的代理条数

    Returns:
        list: [{ip, port}, ...]
    """
    try:
        r = requests.get(PROXY_API_URL, params={'num': num}, timeout=15)
        proxies = (r.json().get('data') or {}).get('proxies') or []
        return [{'ip': p['ip'], 'port': p['port']}
                for p in proxies if p.get('ip') and p.get('port')]
    except Exception:
        return []


def _get_complete_url(detail_id, proxy=None):
    """通过指定代理执行验证码 PoW 授权，换取真实原图下载地址

    流程与 fetch_download_url 一致（challenge -> 穷举 -> verify ->
    getCompleteUrl）；proxy 为 None 时直连。授权绑定独立 Session 的
    askId Cookie，与全局 Session 隔离避免相互干扰

    Args:
        detail_id: 壁纸详情 ID
        proxy: {'ip', 'port'} 或 None（直连）

    Returns:
        真实下载 URL；任何一步失败返回 None
    """
    s = requests.Session()
    s.headers.update(REQUEST_HEADERS)
    askid = _gen_ask_id()
    s.cookies.set('askId', askid, domain='haowallpaper.com', path='/')
    # 91HTTP 为 HTTP 代理，通过 CONNECT 隧道转发 HTTPS
    proxies = {'http': f"http://{proxy['ip']}:{proxy['port']}",
               'https': f"http://{proxy['ip']}:{proxy['port']}"} if proxy else None
    try:
        # 1. 获取挑战
        r = s.get(f'{BASE_URL}/link/pc/certify/challenge', proxies=proxies, timeout=8)
        if r.status_code != 200:
            return None
        ch = r.json()
        # 2. 穷举 PoW 解（约 20 万次 sha256，毫秒级）
        start = time.time()
        number = _solve_pow(ch['salt'], ch['challenge'], ch['maxnumber'])
        if number is None:
            return None
        tok = (time.time() - start) * 1000
        # 3. 提交验证：payload 为 base64 编码的 JSON，token 头 = askId
        payload = base64.b64encode(json.dumps({
            'algorithm': ch['algorithm'],
            'challenge': ch['challenge'],
            'number': number,
            'salt': ch['salt'],
            'signature': ch['signature'],
            'tok': tok,
        }, separators=(',', ':')).encode()).decode()
        r = s.post(f'{BASE_URL}/link/pc/certify/verify', json={'payload': payload},
                   headers={'token': askid}, proxies=proxies, timeout=8)
        if r.status_code != 200 or r.json().get('status') != 200:
            return None
        # 4. 换取真实下载地址
        r = s.get(f'{BASE_URL}/link/common/file/getCompleteUrl/{detail_id}',
                  headers={'token': askid}, proxies=proxies, timeout=8)
        if r.status_code != 200:
            return None
        data = r.json()
        return data.get('data') if data.get('status') == 200 else None
    except Exception:
        return None


def _probe_latency(proxy):
    """探测代理到哲风 challenge 接口的响应速度

    代理质量参差（部分节点访问慢/超时），先用单请求并发筛选，
    避免在慢代理上执行完整 PoW 流程（3 次串行请求会放大延迟）

    Args:
        proxy: {'ip', 'port'}

    Returns:
        (proxy, 响应秒数)；探测失败返回 None
    """
    proxies = {'http': f"http://{proxy['ip']}:{proxy['port']}",
               'https': f"http://{proxy['ip']}:{proxy['port']}"}
    try:
        t0 = time.time()
        r = requests.get(f'{BASE_URL}/link/pc/certify/challenge',
                         headers=REQUEST_HEADERS, proxies=proxies, timeout=6)
        if r.status_code == 200:
            return proxy, time.time() - t0
    except Exception:
        pass
    return None


def _fast_proxies(proxies, fast=3):
    """并发探测代理速度，返回响应最快的 fast 条（按耗时升序）

    探测到足够候选即提前结束，不等待慢代理（后台跑完即弃）
    """
    executor = ThreadPoolExecutor(max_workers=len(proxies))
    try:
        futures = [executor.submit(_probe_latency, p) for p in proxies]
        hits = []
        for future in as_completed(futures):
            result = future.result()
            if result:
                hits.append(result)
                if len(hits) >= fast:
                    break
        hits.sort(key=lambda x: x[1])
        return [p for p, _ in hits[:fast]]
    finally:
        executor.shutdown(wait=False)


def fetch_download_url(detail_id, num_proxies=10, fast_proxies=3):
    """获取哲风壁纸真实原图下载地址

    哲风对访客 IP 有每日下载配额，直连很快耗尽；故经 91HTTP 动态代理获取：
    1. 批量获取 num_proxies 条代理
    2. 并发探测 challenge 响应速度，取最快的 fast_proxies 条
    3. 对候选代理并发执行 PoW 授权，第一条成功的下载地址即返回
    代理获取失败或全部失败时回退直连兜底。地址带签名有时效，需尽快下载。

    Args:
        detail_id: 壁纸详情 ID
        num_proxies: 单次获取的代理条数（代理不稳定，批量提高成功率）
        fast_proxies: 速度筛选后进入完整流程的候选条数

    Returns:
        真实下载 URL（down.haowallpaper.com 带签名）；全部失败返回 None
    """
    proxies = _fetch_proxies(num_proxies)
    if proxies:
        candidates = _fast_proxies(proxies, fast_proxies)
        if candidates:
            with ThreadPoolExecutor(max_workers=len(candidates)) as executor:
                futures = {executor.submit(_get_complete_url, detail_id, p): p for p in candidates}
                for future in as_completed(futures):
                    url = future.result()
                    if url:
                        for f in futures:
                            f.cancel()
                        return url
    return _get_complete_url(detail_id)


def _clean_title(title):
    """去除标题尾部「哲风壁纸」站点后缀"""
    return _SUFFIX_RE.sub('', title or '').strip()


def home_page_url(page_num=1):
    """首页(电脑壁纸)第 page_num 页 URL：页1 为 /homeView，其余 /homeView?page=N"""
    return f'{BASE_URL}/homeView' if page_num == 1 else f'{BASE_URL}/homeView?page={page_num}'


def category_url(cat_path, page_num=1):
    """分类页第 page_num 页 URL

    手机壁纸走 /mobileView 入口；其余哲风分类走 /homeView?sortType=3&rows=9&typeId=<hex> 筛选
    """
    for c in CATEGORIES:
        if c['path'] != cat_path:
            continue
        if not c.get('typeId'):
            return f'{BASE_URL}/mobileView' if page_num == 1 \
                else f'{BASE_URL}/mobileView?page={page_num}'
        url = f'{BASE_URL}/homeView?sortType=3&rows=9&typeId={c["typeId"]}'
        return url if page_num == 1 else f'{url}&page={page_num}'
    return home_page_url(page_num)


def _parse_pager(tree):
    """解析 .hao-pagination 分页信息

    结构：.page-content 下 .current(当前页) / 数字 div(页码) / .ellipsis(省略号)
    翻页由前端 JS 驱动无 href，prev/next 由当前页与总页数推导

    Returns:
        dict: current / pages(含None省略号) / prev_num / next_num，无分页则空字典
    """
    current = None
    pages = []
    for div in tree.xpath('//div[contains(@class, "page-content")]/div'):
        text = ''.join(div.itertext()).strip()
        cls = div.get('class', '')
        if 'current' in cls and text.isdigit():
            current = int(text)
            pages.append(current)
        elif 'ellipsis' in cls:
            pages.append(None)
        elif text.isdigit():
            pages.append(int(text))
    if not pages:
        return {}
    total = max(p for p in pages if p is not None)
    current = current if current is not None else 1
    # 去重保序（省略号仅保留一个）
    seen = set()
    dedup = []
    for p in pages:
        if p is None:
            if None not in seen:
                seen.add(None)
                dedup.append(None)
        elif p not in seen:
            seen.add(p)
            dedup.append(p)
    return {
        'current': current,
        'pages': dedup,
        'prev_num': current - 1 if current > 1 else None,
        'next_num': current + 1 if current < total else None,
    }


def fetch_wallpapers(page_url=BASE_URL + '/homeView'):
    """获取哲风壁纸列表数据与分页信息

    兼容 homeView（电脑壁纸）与 mobileView（手机壁纸）两种页面结构：
    - 手机壁纸：<a class="cardMobile"><img></a>，图片在链接内部
    - 电脑壁纸：<div class="card"> 内 resource-container 的图片 + card--button 的"前往"链接
    视频卡片无预览图，直接跳过

    Args:
        page_url: 目标页面地址，默认电脑壁纸首页

    Returns:
        dict: {'wallpapers': [{title, image, detail_id}, ...], 'pager': {...}}
    """
    response = _get_session().get(page_url, timeout=10)
    if response.status_code != 200:
        return {'wallpapers': [], 'pager': {}}
    response.encoding = response.apparent_encoding
    tree = etree.HTML(response.text)

    wallpapers = []
    # 手机壁纸：图片与详情链接在同一 a 标签内
    for a in tree.xpath('//a[contains(@href, "/mobileViewLook/")]'):
        imgs = a.xpath('.//img[contains(@src, "getCroppingImg")]')
        if not imgs:
            continue
        img = imgs[0]
        m = _DETAIL_ID_RE.search(a.get('href', ''))
        if not m:
            continue
        wallpapers.append({
            'title': _clean_title(a.get('title') or img.get('alt') or ''),
            'image': img.get('src', ''),
            'detail_id': m.group(1),
        })
    # 电脑壁纸：card 容器同时含"前往"详情链接与预览图
    for card in tree.xpath('//div[contains(@class, "card")]'):
        a_list = card.xpath('.//a[contains(@href, "/homeViewLook/")]')
        img_list = card.xpath('.//img[contains(@src, "getCroppingImg")]')
        if not a_list or not img_list:
            continue
        a = a_list[0]
        img = img_list[0]
        m = _DETAIL_ID_RE.search(a.get('href', ''))
        if not m:
            continue
        wallpapers.append({
            'title': _clean_title(a.get('title') or img.get('alt') or ''),
            'image': img.get('src', ''),
            'detail_id': m.group(1),
        })
    return {'wallpapers': wallpapers, 'pager': _parse_pager(tree)}


def _grab(pattern, text):
    """从文本中提取首个匹配项，无则返回空串"""
    m = re.search(pattern, text)
    return m.group(1).strip() if m else ''


def _cat_href(name):
    """原站分类名 → 站内分类路由路径（/mobile/ /dongman/ 等）；未匹配返回空"""
    for c in CATEGORIES:
        if c['orig_name'] == name:
            return f'/{c["path"]}/'
    return ''


def _cat_display(name):
    """原站分类名 → 站内展示名（重命名后的分类名）；未匹配时原样返回原站名"""
    for c in CATEGORIES:
        if c['orig_name'] == name:
            return c['name']
    return name


def _parse_detail(url, pid):
    """解析详情页 JSON-LD 结构化数据

    JSON-LD 为 schema.org ImageObject：contentUrl(原图) / caption(标题) /
    description(分类/分辨率/体积/发布时间等) / width / height / contentSize
    mainEntityOfPage 的 ID 与请求 pid 不一致时视为抓错页面（ID 跨命名空间探测的误命中）

    Returns:
        dict: 详情数据；解析失败返回 None
    """
    resp = _get_session().get(url, timeout=10)
    if resp.status_code != 200:
        return None
    resp.encoding = resp.apparent_encoding
    tree = etree.HTML(resp.text)

    data = None
    for s in tree.xpath('//script[@type="application/ld+json"]'):
        try:
            obj = json.loads(''.join(s.itertext()).strip())
        except Exception:
            continue
        if isinstance(obj, dict) and obj.get('@type') == 'ImageObject':
            data = obj
            break
    if not data or not data.get('contentUrl'):
        return None
    # 校验抓到的确实是该 ID 的详情页（跨命名空间探测时防止误命中）
    # pid 可能为 int（Django URL 转换器），统一转字符串比较
    pid = str(pid)
    if pid not in (data.get('mainEntityOfPage') or ''):
        return None

    desc = data.get('description', '')
    category = _grab(r'所属分类[：:]\s*「?([^」、]+)', desc)
    size = _grab(r'分辨率[：:]\s*「?([^」]+)', desc)
    if not size and data.get('width') and data.get('height'):
        # 手机壁纸描述无分辨率字段，用 JSON-LD 宽高兜底
        size = f'{data["width"]}x{data["height"]}'
    volume = _grab(r'大小[：:]\s*([0-9.]+ ?[KMG]?B)', desc) or data.get('contentSize', '')
    updated = _grab(r'(?:发布时间|创建于)[：:]\s*([\d-]+)', desc)

    # 猜你喜欢（相似推荐）：兼容两种页面结构，按 detail_id 去重合并——
    # 手机壁纸详情：<a class="cardMobile"><img></a>，图片在链接内部
    # 电脑壁纸详情：<div class="card"> 内图片(resource-container)与"前往"链接(card--button)为兄弟节点
    related = []
    seen = set()

    def _add(detail_id, title, image):
        if detail_id in seen:
            return
        seen.add(detail_id)
        related.append({'detail_id': detail_id, 'title': title, 'image': image})

    # 结构一：链接直接含预览图（手机壁纸等）
    for a in tree.xpath('//a[contains(@href, "/homeViewLook/") or contains(@href, "/mobileViewLook/")]'):
        imgs = a.xpath('.//img[contains(@src, "getCroppingImg")]')
        if not imgs:
            continue
        m = _DETAIL_ID_RE.search(a.get('href', ''))
        if not m or m.group(1) == pid:
            continue
        img = imgs[0]
        _add(m.group(1), _clean_title(a.get('title') or img.get('alt') or ''), img.get('src', ''))

    # 结构二：div.card 容器内配对图片与详情链接（电脑壁纸）
    for card in tree.xpath('//div[contains(@class, "card")]'):
        a_list = card.xpath('.//a[contains(@href, "/homeViewLook/") or contains(@href, "/mobileViewLook/")]')
        img_list = card.xpath('.//img[contains(@src, "getCroppingImg")]')
        if not a_list or not img_list:
            continue
        m = _DETAIL_ID_RE.search(a_list[0].get('href', ''))
        if not m or m.group(1) == pid:
            continue
        img = img_list[0]
        _add(m.group(1), _clean_title(a_list[0].get('title') or img.get('alt') or ''), img.get('src', ''))

    return {
        'pid': pid,
        'title': _clean_title(data.get('caption', '')),
        'image': data.get('contentUrl', ''),
        'category': _cat_display(category),
        'category_href': _cat_href(category),
        'size': size,
        'volume': volume,
        'updated': updated,
        'related': related,
        # 对方网站 SEO（Nuxt SSR 已输出 <title>/keywords/description），
        # 站内详情页复用它并追加品牌关键词，避免与原站完全雷同
        'seo_title': _clean_title(''.join(tree.xpath('//title/text()')).strip()),
        'seo_keywords': ','.join(tree.xpath('//meta[@name="keywords"]/@content')).strip(),
        'seo_description': ','.join(tree.xpath('//meta[@name="description"]/@content')).strip(),
    }


def fetch_wallpaper_detail(pid):
    """获取壁纸详情数据

    电脑壁纸与手机壁纸的 ID 分属 /homeViewLook/ 与 /mobileViewLook/ 两个命名空间，
    逐一尝试，取首个解析成功（且 ID 匹配）者

    Args:
        pid: 壁纸 ID

    Returns:
        dict: {pid, title, image, category, category_href, size, volume,
               updated, related([{detail_id, title, image}, ...])}
        抓取或解析失败返回 None
    """
    data = _parse_detail(f'{BASE_URL}/homeViewLook/{pid}', pid)
    if data is None:
        data = _parse_detail(f'{BASE_URL}/mobileViewLook/{pid}', pid)
    return data


def fetch_image(url):
    """获取哲风壁纸图片二进制

    哲风图片无防盗链，代理转发即可；仅允许本站及图片下载子域（真实原图
    在 down.haowallpaper.com 带签名分发），防止 SSRF

    Args:
        url: 哲风壁纸图片完整 URL

    Returns:
        (content_bytes, content_type) 元组；URL 非法或获取失败返回 None
    """
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or parsed.hostname not in (
            'haowallpaper.com', 'down.haowallpaper.com'):
        return None
    img_headers = {
        'Sec-Fetch-Dest': 'image',
        'Sec-Fetch-Mode': 'no-cors',
        'Sec-Fetch-Site': 'cross-site',
    }
    try:
        resp = _get_session().get(url, headers=img_headers, timeout=10)
    except Exception:
        return None
    if resp.status_code != 200:
        return None
    return resp.content, resp.headers.get('Content-Type', 'image/jpeg')


def search_wallpapers(keyword, page_num=1):
    """站内搜索：首页带 search 参数即搜索页，结果结构与首页一致

    URL 格式：/?page=N&sortType=3&rows=9&search=<关键词>（与列表页同构），
    分页由 page 参数驱动，复用 fetch_wallpapers 解析

    Args:
        keyword: 搜索关键词
        page_num: 页码，从 1 开始

    Returns:
        dict: 同 fetch_wallpapers：{wallpapers, pager}
    """
    url = f'{BASE_URL}/?page={page_num}&sortType=3&rows=9&search={quote(keyword)}'
    return fetch_wallpapers(url)


if __name__ == '__main__':
    # 直接运行示例：打印电脑壁纸数量、分页、前 3 条与详情
    data = fetch_wallpapers()
    print(f"共获取 {len(data['wallpapers'])} 条壁纸，分页：{data['pager']}")
    for item in data['wallpapers'][:3]:
        print(item)
    if data['wallpapers']:
        detail = fetch_wallpaper_detail(data['wallpapers'][0]['detail_id'])
        print('详情示例:', {k: v for k, v in detail.items() if k != 'related'})
        print('相关推荐数:', len(detail['related']))
