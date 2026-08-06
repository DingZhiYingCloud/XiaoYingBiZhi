import os
import re
from importlib import import_module
from django.shortcuts import render
from django.http import HttpResponse
from django.urls import reverse
from urllib.parse import quote, unquote, urlparse

# 壁纸数据源：由 .env 的 WALLPAPER_SOURCE 指定（biantuwang=彼岸图网 / haowallpaper=哲风壁纸），
# 修改后需重启服务生效。两个源的爬虫模块提供相同接口（CATEGORIES/BASE_URL/fetch_* 等），
# 视图层按配置动态选用，页面模板无需区分来源。
_SOURCE_MODULES = {
    'biantuwang': 'SpiderServices.BiAnTuWang.main',
    'haowallpaper': 'SpiderServices.Haowallpaper.main',
}

def _source():
    """返回当前启用的壁纸数据源模块（import 结果由 sys.modules 缓存）"""
    name = os.getenv('WALLPAPER_SOURCE', 'biantuwang').strip().lower()
    return import_module(_SOURCE_MODULES.get(name, _SOURCE_MODULES['biantuwang']))

# 当前数据源标识（供模板上下文处理器注入，头部导航按数据源差异化渲染）
SOURCE_NAME = os.getenv('WALLPAPER_SOURCE', 'biantuwang').strip().lower()

# 当前数据源接口别名：供本模块视图统一引用，切换数据源时自动跟随
_SRC = _source()
BASE_URL = _SRC.BASE_URL
CATEGORIES = _SRC.CATEGORIES
fetch_wallpapers = _SRC.fetch_wallpapers
fetch_image = _SRC.fetch_image
fetch_wallpaper_detail = _SRC.fetch_wallpaper_detail
search_wallpapers = _SRC.search_wallpapers
home_page_url = _SRC.home_page_url
category_url = _SRC.category_url

def active_categories():
    """返回当前数据源的分类列表（供 urls.py 构建分类路由正则）"""
    return _source().CATEGORIES

def _sniff_ext(data):
    """按图片字节魔数推断扩展名

    Content-Type 不可靠（如哲风将 WebP 图也声明为 image/jpeg），
    下载时用于给无扩展名的 URL（按 ID 命名的原图）补后缀
    """
    if data[:2] == b'\xff\xd8':
        return '.jpg'
    if data[:4] == b'\x89PNG':
        return '.png'
    if data[:4] == b'GIF8':
        return '.gif'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return '.webp'
    if data[:2] == b'BM':
        return '.bmp'
    return '.jpg'

def error_404(request, exception=None):
    """404 错误页：访问不存在的路径或文件时返回（DEBUG=False 时生效）"""
    return render(request, '404.html', status=404)


def error_500(request, exception=None):
    """500 错误页：服务器内部错误时返回（DEBUG=False 时生效）"""
    return render(request, '500.html', status=500)

def index(request):
    # 首页：抓取当前数据源首页壁纸
    return _render_page(request, home_page_url(1))

def page(request, num):
    """首页分页：按页码抓取当前数据源对应分页"""
    return _render_page(request, home_page_url(num))

def category(request, cat, num=None):
    """分类页：按分类路由标识与页码抓取当前数据源对应分类"""
    num = int(num) if num else 1
    return _render_page(request, category_url(cat, num), current_cat=cat, page_title=_cat_title(cat))

def _page_url(num, current_cat):
    """页码转站内 URL：分类页用 category 路由，首页用 home/page 路由"""
    if current_cat:
        return reverse('category', args=[current_cat]) if num == 1 \
            else reverse('category_page', args=[current_cat, num])
    return reverse('home') if num == 1 else reverse('page', args=[num])

def _build_pager_urls(data, page_url_fn):
    """将分页页码转为站内 URL，供模板直接渲染

    page_url_fn: 接收页码(1-based)返回站内URL的回调，由各视图提供
    """
    pager = data.get('pager')
    if not pager:
        return
    pager['pages'] = [
        None if p is None else {
            'num': p,
            'url': page_url_fn(p),
            'current': p == pager.get('current'),
        }
        for p in pager.get('pages', [])
    ]
    if pager.get('prev_num'):
        pager['prev_url'] = page_url_fn(pager['prev_num'])
    if pager.get('next_num'):
        pager['next_url'] = page_url_fn(pager['next_num'])

def _render_page(request, source_url, page_url_fn=None, current_cat=None, page_title=None):
    """渲染壁纸列表页，采集异常时降级为空数据保证页面可用

    page_url_fn 缺省时按首页/分类页规则生成分页URL
    """
    try:
        data = fetch_wallpapers(source_url)
    except Exception:
        data = {'wallpapers': [], 'pager': {}}
    data['categories'] = CATEGORIES
    data['current_cat'] = current_cat
    data['page_title'] = page_title
    if page_url_fn is None:
        page_url_fn = lambda n: _page_url(n, current_cat)
    _build_pager_urls(data, page_url_fn)
    return render(request, 'index.html', data)

def proxy_image(request):
    """图片代理：后端带 Referer 转发壁纸图片，绕过防盗链

    ?url=图片地址&download=1 时以附件形式下发，触发浏览器下载
    &detail_id=<id>（哲风源）时下载真实原图：先经验证码 PoW 换取
    down.haowallpaper.com 带签名原图地址再转发，否则退回预览图
    """
    url = request.GET.get('url', '')
    download = request.GET.get('download')
    detail_id = request.GET.get('detail_id', '')
    if download and detail_id:
        # 数据源支持真实原图下载时（哲风），用真实原图地址替换预览图；
        # 获取失败则降级为原 URL（预览图），保证下载行为可用
        fetch_download_url = getattr(_SRC, 'fetch_download_url', None)
        if fetch_download_url:
            real_url = fetch_download_url(detail_id)
            if real_url:
                url = real_url
    result = fetch_image(url)
    if result is None:
        return HttpResponse(status=403)
    content, content_type = result
    resp = HttpResponse(content, content_type=content_type)
    if download:
        # 文件名取自原 URL 路径末段（真实原图地址带 sign 等查询参数，不能整段当文件名）；
        # URL 无扩展名（如哲风按 ID 命名的预览图）时按图片真实格式补后缀
        filename = unquote(urlparse(url).path.rsplit('/', 1)[-1]) or 'wallpaper'
        if not re.search(r'\.(jpg|jpeg|png|webp|gif|bmp)$', filename, re.I):
            filename += _sniff_ext(content)
        resp['Content-Disposition'] = f'attachment; filename="{filename}"'
    # 浏览器缓存 1 天，减少重复代理请求
    resp['Cache-Control'] = 'public, max-age=86400'
    return resp


def detail(request, pid):
    """壁纸详情页：抓取彼岸详情数据，站内渲染大图/信息/猜你喜欢

    WAF 拦截或抓取失败时返回 404，保证页面行为可预期
    """
    data = fetch_wallpaper_detail(pid)
    if data is None:
        return render(request, '404.html', status=404)
    # 分类面包屑站内化：彼岸路径补尾斜杠后与站内分类/导航路由一致
    if data['category_href'] and not data['category_href'].startswith('http'):
        data['category_href'] = data['category_href'].rstrip('/') + '/'
    # 数据源支持真实原图下载时（哲风，需经代理 PoW 换取地址，耗时较长），
    # 下载按钮启用 loading 反馈；彼岸直连秒下，无需提示
    data['slow_download'] = hasattr(_SRC, 'fetch_download_url')
    data['categories'] = CATEGORIES
    return render(request, 'detail.html', data)


def search(request):
    """站内搜索：调用当前数据源的搜索接口

    彼岸源经 POST 换取 searchid 中转，哲风源为首页 search 参数；
    URL: /search/?kw=关键词&p=页码
    结果页复用 index.html；分页链接站内化 /search/?kw=...&p=N，不暴露数据源内部参数
    """
    kw = request.GET.get('kw', '').strip()
    try:
        p = int(request.GET.get('p', 1))
    except (TypeError, ValueError):
        p = 1
    if p < 1:
        p = 1

    if not kw:
        data = {'wallpapers': [], 'pager': {}}
    else:
        data = search_wallpapers(kw, p)
        if data.get('challenged'):  # WAF 拦截时降级为空数据
            data = {'wallpapers': [], 'pager': {}}
    data['categories'] = CATEGORIES
    data['current_cat'] = None
    data['page_title'] = f'{kw}壁纸' if kw else None
    data['search_kw'] = kw

    def page_url_fn(n):
        # 站内分页链接：带关键词与页码，稳定可分享
        return f'/search/?kw={quote(kw)}&p={n}'
    _build_pager_urls(data, page_url_fn)
    return render(request, 'index.html', data)


# 导航页标题映射：slug → 显示名（用于页面 title）
# slug 为站内路径前缀(不含首尾/)，与彼岸源路径一致
_NAV_NAMES = {
    'new': '最新壁纸', 'hot': '热门壁纸',
    's/3440x1440daiyuping': '带鱼屏壁纸', 's/8K': '8K壁纸',
    's/3840x2400diannaobizhi': '3840x2400壁纸',
    '5120x1440': '双屏壁纸', '5760x1080': '三屏壁纸',
    '3840x1080': '3840x1080壁纸', '2560x1600': '2560x1600壁纸',
    'search/774': '4K壁纸', 'search/783': '带鱼屏壁纸',
    'search/369': '5K壁纸', 'search/2332': '8K壁纸',
}


def _cat_title(cat):
    """分类路径转标题：从 CATEGORIES 查显示名（分类名已含"壁纸"后缀时不重复追加）"""
    for c in CATEGORIES:
        if c['path'] == cat:
            name = c['name']
            return name if name.endswith('壁纸') else f'{name}壁纸'
    return None


def _render_nav_index(request, slug, num, name):
    """通用 index 分页导航页：/new/ /hot/ /s/<kw>/ /<size>/ 等

    slug: 站内/彼岸路径前缀(不含首尾/)，如 'new'、's/8K'、'5120x1440'
    分页规则：页1 = /{slug}/，页N = /{slug}/index_{N}.html
    """
    num = int(num) if num else 1
    source_url = f'{BASE_URL}/{slug}/' if num == 1 else f'{BASE_URL}/{slug}/index_{num}.html'
    url_fn = lambda n: f'/{slug}/' if n == 1 else f'/{slug}/index_{n}.html'
    return _render_page(request, source_url, url_fn, page_title=name)


def nav(request, slug, num=None):
    """最新/热门导航页：slug ∈ {new, hot}"""
    return _render_nav_index(request, slug, num, _NAV_NAMES.get(slug))


def nav_s(request, kw, num=None):
    """s/ 搜索导航页：带鱼屏、8K、3840x2400 等"""
    return _render_nav_index(request, f's/{kw}', num, _NAV_NAMES.get(f's/{kw}', f'{kw} 壁纸'))


def nav_size(request, size, num=None):
    """尺寸导航页：5120x1440、2560x1600 等"""
    return _render_nav_index(request, size, num, _NAV_NAMES.get(size, f'{size} 壁纸'))


def nav_search(request, sid, n):
    """search 搜索导航页：页码 n 从 0 开始，页1 = /search/<sid>-0.html

    站内/彼岸分页 URL 一致：/search/<sid>-<n>.html，其中 n = 页码-1
    """
    n = int(n)
    slug = f'search/{sid}'
    source_url = f'{BASE_URL}/{slug}-{n}.html'
    url_fn = lambda p: f'/{slug}-{p - 1}.html'
    return _render_page(request, source_url, url_fn, page_title=_NAV_NAMES.get(slug, '搜索结果'))
