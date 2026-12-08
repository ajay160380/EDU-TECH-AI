"""
URL configuration for focustube project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from django.http import HttpResponse, FileResponse
from django.shortcuts import render


def manifest_view(request):
    path_to_file = settings.BASE_DIR / 'static' / 'manifest.json'
    return FileResponse(open(path_to_file, 'rb'), content_type='application/manifest+json')


def sw_view(request):
    path_to_file = settings.BASE_DIR / 'static' / 'sw.js'
    resp = FileResponse(open(path_to_file, 'rb'), content_type='application/javascript')
    resp['Service-Worker-Allowed'] = '/'
    return resp


def offline_view(request):
    return render(request, 'courses/offline.html')


def robots_txt(request):
    sitemap_url = request.build_absolute_uri('/sitemap.xml')
    content = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /admin/\n"
        "Disallow: /dashboard/\n"
        "Disallow: /profile/\n"
        f"Sitemap: {sitemap_url}\n"
    )
    return HttpResponse(content, content_type='text/plain')


def sitemap_xml(request):
    base = f"{request.scheme}://{request.get_host()}"
    pages = ['/', '/about/', '/pricing/', '/features/', '/login/', '/register/', '/terms/', '/privacy/']
    urls_xml = "".join(
        f"<url><loc>{base}{p}</loc><changefreq>weekly</changefreq></url>"
        for p in pages
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"{urls_xml}</urlset>"
    )
    return HttpResponse(xml, content_type='application/xml')


urlpatterns = [
    path('admin/', admin.site.urls),
    path('manifest.json', manifest_view, name='pwa_manifest'),
    path('sw.js', sw_view, name='pwa_sw'),
    path('offline/', offline_view, name='offline'),
    path('robots.txt', robots_txt, name='robots_txt'),
    path('sitemap.xml', sitemap_xml, name='sitemap_xml'),
    path('', include('courses.urls')),
]

if settings.DEBUG:
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

