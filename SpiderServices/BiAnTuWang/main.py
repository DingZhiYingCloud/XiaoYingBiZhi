import re
import time
import requests
from lxml import etree
from urllib.parse import urlparse

# 彼岸图网基础配置
BASE_URL = "https://pic.netbian.com"
# 分类列表（对应彼岸图网 classify 模块）：name 显示名，path 站内/彼岸路径标识
CATEGORIES = [
    {'name': '4K动漫', 'path': '4kdongman'},
    {'name': '4K游戏', 'path': '4kyouxi'},
    {'name': '4K美女', 'path': '4kmeinv'},
    {'name': '4K风景', 'path': '4kfengjing'},
    {'name': '4K剧照', 'path': '4kjuzhao'},
    {'name': '4K汽车', 'path': '4kqiche'},
    {'name': '4K动物', 'path': '4kdongwu'},
    {'name': '4K宗教', 'path': '4kzongjiao'},
    {'name': '4K背景', 'path': '4kbeijing'},
    {'name': '平板',   'path': 'pingban'},
    {'name': '车机',   'path': 'cheji'},
    {'name': '4K手机', 'path': 'shoujibizhi'},
]
# 完整浏览器请求头：彼岸图网部署百度云 WAF(BAUDU_WAF)，请求头不完整会被拦截 403
# 此头照真实浏览器抓包设置，UA/Accept/sec-fetch-* 缺一易触发风控
REQUEST_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,"
              "image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Accept-Encoding": "gzip, deflate, br, zstd",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Referer": BASE_URL,
}
# 分页链接页码正则：/index_N.html
_PAGE_NUM_RE = re.compile(r'index_(\d+)\.html')
# 搜索结果分页正则：/search/<id>-N.html（第 N+1 页，页码从 0 开始）
_SEARCH_PAGE_NUM_RE = re.compile(r'/(\d+)-(\d+)\.html$')

# 全局 Session：复用 WAF 下发的 Cookie（如 abymg_id），避免每次请求被风控
_session = None

# 搜索结果 searchid 缓存：关键词 → (searchid, 获取时间)
# 彼岸搜索接口有 5 秒间隔限制（重复搜索返回提示页），缓存规避之
_search_sid_cache = {}
_SEARCH_SID_TTL = 1800  # 缓存有效期：30 分钟


def home_page_url(page_num=1):
    """首页第 page_num 页 URL：页1 为根路径，其余 /index_N.html"""
    return BASE_URL if page_num == 1 else f'{BASE_URL}/index_{page_num}.html'


def category_url(cat_path, page_num=1):
    """分类页第 page_num 页 URL：页1 为 /{cat}/，其余 /{cat}/index_N.html"""
    return f'{BASE_URL}/{cat_path}/' if page_num == 1 \
        else f'{BASE_URL}/{cat_path}/index_{page_num}.html'


def _get_session():
    """懒加载全局 Session，首次调用时预热首页以获取 WAF Cookie"""
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers.update(REQUEST_HEADERS)
        # 预热：访问首页让 WAF 下发 Cookie，后续分页请求复用
        try:
            _session.get(BASE_URL, timeout=10)
        except Exception:
            pass
    return _session


def _href_to_num(href):
    """从分页 href 提取页码：/index_N.html → N；/search/<id>-N.html → N+1；/index.html → 1"""
    m = _PAGE_NUM_RE.search(href)
    if m:
        return int(m.group(1))
    # 搜索结果分页 /search/<id>-N.html：第 N+1 页（页码从 0 开始）
    m = _SEARCH_PAGE_NUM_RE.search(href)
    if m:
        return int(m.group(2)) + 1
    # 彼岸图网页1的链接形如 /index.html
    if 'index.html' in href:
        return 1
    return None


def _tupian_id(href):
    """从壁纸链接提取详情 ID：/tupian/<id>.html → id；非详情链接返回 None"""
    m = re.search(r'/tupian/(\d+)\.html', href or '')
    return m.group(1) if m else None


def _abs_url(path):
    """相对路径拼接为完整 URL；已是完整 URL（http 开头）则原样返回

    彼岸部分图片(如猜你喜欢)直接给绝对地址，避免重复拼接域名
    """
    if not path or path.startswith('http'):
        return path
    return BASE_URL + path


def _parse_pager(tree):
    """解析 <div class="page"> 分页信息

    Returns:
        dict: current(当前页) / pages(页码列表，None表示省略号) /
              prev_num(上一页) / next_num(下一页)，无分页则空字典
    """
    pd = tree.xpath('//div[contains(@class,"page")]')
    if not pd:
        return {}
    div = pd[0]

    current = None
    pages = []
    prev_num = None
    next_num = None
    for el in div:
        text = ''.join(el.itertext()).strip()
        if el.tag == 'b' and text.isdigit():
            # <b> 为当前页，同时作为页码入列保持文档顺序
            current = int(text)
            pages.append(current)
        elif el.tag == 'a':
            if '上一页' in text:
                prev_num = _href_to_num(el.get('href', ''))
            elif '下一页' in text:
                next_num = _href_to_num(el.get('href', ''))
            elif text.isdigit():
                pages.append(int(text))
        elif el.tag == 'span':
            # <span class="slh"> 为省略号
            pages.append(None)

    # 去重保序（彼岸内页存在重复页码；省略号仅保留一个）
    seen = set()
    dedup = []
    for p in pages:
        if p not in seen:
            seen.add(p)
            dedup.append(p)
    return {'current': current, 'pages': dedup, 'prev_num': prev_num, 'next_num': next_num}


def fetch_wallpapers(page_url=BASE_URL):
    """获取彼岸图网 slist 模块下的壁纸数据与分页信息

    Args:
        page_url: 目标页面地址，默认首页

    Returns:
        dict: {
            'wallpapers': [{title, image, detail_url}, ...],  # 图片路径已拼接完整域名
            'pager': {current, pages, prev_num, next_num}     # 分页信息，无则空字典
        }
    """
    response = _get_session().get(page_url, timeout=10)
    # WAF JS 挑战检测：频繁访问会触发百度 WAF banti_v2 挑战页，requests 无法执行 JS
    # 此时返回空数据并标记 challenged，由前端提示用户稍后重试
    if response.status_code == 405 or 'banti_v' in response.text:
        return {'wallpapers': [], 'pager': {}, 'challenged': True}
    response.encoding = response.apparent_encoding
    tree = etree.HTML(response.text)

    wallpapers = []
    # 取壁纸列表 li：slist(横屏4K) 或 masonry(手机竖屏瀑布流) 容器
    for li in tree.xpath('//*[contains(@class,"slist") or contains(@class,"masonry")]//li'):
        a_list = li.xpath('./a')
        img_list = li.xpath('.//img')
        if not a_list or not img_list:
            continue
        a = a_list[0]
        img = img_list[0]
        title = a.get('title') or img.get('alt') or ''
        # 相对路径拼接为完整可访问 URL
        wallpapers.append({
            'title': title,
            'image': _abs_url(img.get('src', '')),
            # 详情 ID：从 /tupian/<id>.html 提取，供站内详情页路由使用
            'detail_id': _tupian_id(a.get('href', '')),
        })
    return {'wallpapers': wallpapers, 'pager': _parse_pager(tree)}


def fetch_image(url):
    """获取彼岸图网图片二进制（后端带 Referer 绕过防盗链）

    Args:
        url: 彼岸图网图片完整 URL

    Returns:
        (content_bytes, content_type) 元组；URL 非法或获取失败返回 None
    """
    # 安全校验：仅允许彼岸图网本站图片，防止 SSRF
    parsed = urlparse(url)
    if parsed.scheme != 'https' or parsed.hostname != 'pic.netbian.com':
        return None
    # 图片请求专用 sec-fetch-*，覆盖文档级请求头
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


def _get_search_sid(keyword):
    """获取彼岸搜索结果 searchid（带缓存，规避 5 秒搜索间隔限制）

    流程：POST /e/search/index.php → 302 Location: /search/<sid>-0.html
    同一关键词 30 分钟内复用缓存 sid，避免重复 POST 被"搜索时间间隔"提示页拦截

    Returns:
        searchid 字符串；获取失败返回 None
    """
    cached = _search_sid_cache.get(keyword)
    if cached and time.time() - cached[1] < _SEARCH_SID_TTL:
        return cached[0]
    resp = _get_session().post(
        f'{BASE_URL}/e/search/index.php',
        data={'keyboard': keyword, 'tempid': '1', 'tbname': 'photo', 'show': 'title'},
        timeout=10, allow_redirects=False,
    )
    # 302 携带结果地址；200 为提示页(间隔限制/无结果)，不缓存
    if resp.status_code != 302:
        return None
    m = re.search(r'/search/(\d+)-0\.html', resp.headers.get('Location', ''))
    if not m:
        return None
    sid = m.group(1)
    _search_sid_cache[keyword] = (sid, time.time())
    return sid


def search_wallpapers(keyword, page_num=1):
    """搜索彼岸图网壁纸

    Args:
        keyword: 搜索关键词
        page_num: 站内页码，从 1 开始（彼岸搜索结果第1页 URL 为 -0）

    Returns:
        dict: 同 fetch_wallpapers：{wallpapers, pager}；无结果或搜索失败返回空
    """
    sid = _get_search_sid(keyword)
    if sid is None:
        return {'wallpapers': [], 'pager': {}}
    # 搜索结果分页：第 n 页 URL 为 /search/<sid>-(n-1).html
    url = f'{BASE_URL}/search/{sid}-{page_num - 1}.html'
    return fetch_wallpapers(url)


def fetch_wallpaper_detail(pid):
    """获取壁纸详情页数据

    Args:
        pid: 壁纸 ID（如 38845）

    Returns:
        dict: {pid, title, image(原图), category, category_href, size, volume,
               updated, related([{detail_id, title, image}, ...])}
        WAF 拦截或解析失败返回 None
    """
    url = f'{BASE_URL}/tupian/{pid}.html'
    resp = _get_session().get(url, timeout=10)
    if resp.status_code == 405 or 'banti_v' in resp.text:
        return None
    resp.encoding = resp.apparent_encoding
    tree = etree.HTML(resp.text)

    # 标题
    h1 = tree.xpath('//div[contains(@class,"photo-hd")]/h1')
    title = ''.join(h1[0].itertext()).strip() if h1 else ''

    # 大图：优先 data-pic(原图)，回退 src(预览图)
    pic_img = tree.xpath('//*[@id="img"]//img')
    image = ''
    if pic_img:
        image = pic_img[0].get('data-pic') or pic_img[0].get('src') or ''

    # 信息区：分类/尺寸/体积/最近更新
    info = {}
    for p in tree.xpath('//div[contains(@class,"infor")]/p'):
        label = ''.join(p.xpath('text()')).strip()
        value = ''.join(p.xpath('span//text()')).strip()
        if label and value:
            info[label] = value

    # 面包屑中的分类链接（loaction 第 2 个 a），用于站内跳回分类页
    crumb_hrefs = tree.xpath('//div[contains(@class,"loaction")]//a/@href')
    category_href = crumb_hrefs[1] if len(crumb_hrefs) > 1 else ''

    # 猜你喜欢（详情页 slist 容器）
    related = []
    for li in tree.xpath('//div[contains(@class,"slist")]//li'):
        a_list = li.xpath('./a')
        img_list = li.xpath('.//img')
        if not a_list or not img_list:
            continue
        a = a_list[0]
        img = img_list[0]
        rid = _tupian_id(a.get('href', ''))
        if not rid:
            continue
        related.append({
            'detail_id': rid,
            'title': a.get('title') or ''.join(a.itertext()).strip() or img.get('alt', ''),
            'image': _abs_url(img.get('src', '')),
        })

    return {
        'pid': pid,
        'title': title,
        'image': _abs_url(image),
        'category': info.get('分类', ''),
        'category_href': category_href,
        'size': info.get('尺寸', ''),
        'volume': info.get('体积', ''),
        'updated': info.get('最近更新', ''),
        'related': related,
        # 对方网站 SEO（<title>/keywords/description），站内详情页复用并品牌化
        'seo_title': ''.join(tree.xpath('//title/text()')).strip(),
        'seo_keywords': ','.join(tree.xpath('//meta[@name="keywords"]/@content')).strip(),
        'seo_description': ','.join(tree.xpath('//meta[@name="description"]/@content')).strip(),
    }


if __name__ == '__main__':
    # 直接运行示例：打印壁纸数量、分页、前 3 条
    data = fetch_wallpapers()
    print(f"共获取 {len(data['wallpapers'])} 条壁纸，分页：{data['pager']}")
    for item in data['wallpapers'][:3]:
        print(item)
