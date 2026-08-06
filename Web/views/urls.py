# 项目URL配置
from django.urls import path, re_path

from Web.views import request
from Web.views.request import active_categories

# 分类路径枚举（用于路由正则，避免 <cat> 误匹配其他单段路径）
# 跟随 .env 的 WALLPAPER_SOURCE：数据源不同则分类体系不同，需在服务启动时解析
_cat_paths = '|'.join(c['path'] for c in active_categories())

urlpatterns = [
    path('', request.index, name='home'),
    path('index_<int:num>.html', request.page, name='page'),  # 首页分页
    path('proxy/image/', request.proxy_image, name='proxy_image'),  # 图片代理（绕防盗链）
    path('tupian/<int:pid>.html', request.detail, name='detail'),  # 壁纸详情页
    path('search/', request.search, name='search'),  # 站内搜索：/search/?kw=关键词&p=页码
    re_path(rf'^(?P<cat>{_cat_paths})/$', request.category, name='category'),  # 分类首页
    re_path(rf'^(?P<cat>{_cat_paths})/index_(?P<num>\d+)\.html$', request.category, name='category_page'),  # 分类分页

    # header 导航页 —— 最新/热门（单段路径）
    re_path(r'^(?P<slug>new|hot)/$', request.nav, name='nav'),
    re_path(r'^(?P<slug>new|hot)/index_(?P<num>\d+)\.html$', request.nav, name='nav_page'),
    # header 导航页 —— s/ 搜索页（带鱼屏、8K、3840x2400 等）
    re_path(r'^s/(?P<kw>[^/]+)/$', request.nav_s, name='nav_s'),
    re_path(r'^s/(?P<kw>[^/]+)/index_(?P<num>\d+)\.html$', request.nav_s, name='nav_s_page'),
    # header 导航页 —— 尺寸页（数字x数字，如 5120x1440、2560x1600）
    re_path(r'^(?P<size>\d+x\d+)/$', request.nav_size, name='nav_size'),
    re_path(r'^(?P<size>\d+x\d+)/index_(?P<num>\d+)\.html$', request.nav_size, name='nav_size_page'),
    # header 导航页 —— search 搜索页（页码 n 从 0 开始：页1 = /search/<sid>-0.html）
    re_path(r'^search/(?P<sid>\d+)-(?P<n>\d+)\.html$', request.nav_search, name='nav_search'),
]
