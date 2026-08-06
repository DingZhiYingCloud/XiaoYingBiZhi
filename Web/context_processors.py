"""模板全局上下文：按当前壁纸数据源注入差异化信息

供头部导航等全局模板区分数据源行为：
- 哲风源（haowallpaper）隐藏彼岸特色导航（最新/热门/尺寸/带鱼屏等），
  分类下拉改为渲染哲风自身分类
- 数据源标识、分类列表与站点名称直接复用 settings/Web.views.request，避免多处维护
"""
from django.conf import settings

from Web.views.request import CATEGORIES, SOURCE_NAME


def wallpaper_context(request):
    """注入数据源标识、当前数据源的分类列表与站点名称（头部 logo 文字）"""
    return {
        'WALLPAPER_SOURCE': SOURCE_NAME,
        'CATEGORIES': CATEGORIES,
        'SITE_NAME': settings.SITE_NAME,
        'STATIC_VERSION': settings.STATIC_VERSION,  # 静态资源版本号（防缓存）
    }
