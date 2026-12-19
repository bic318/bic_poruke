from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from poruke.views.lists import lists_home

urlpatterns = [
    path("i18n/", include("django.conf.urls.i18n")),  # language switch (set_language)
    path("admin/", admin.site.urls),
    path("login/", auth_views.LoginView.as_view(next_page="/"), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("korisnici/", include("pristup.urls")),
    path("sigurnost/", include("sigurnost.urls")),
    path("", include("donacije.urls")),
    path("", include("kalendar.urls")),
    path("", include("poruke.urls")),
    # Poruke lists also at /lists/; being last, this is where {% url 'lists' %} points, so "/" can be the
    # donations Overview for users with donation access (see pristup/middleware.py and SEPARATION.md)
    path("lists/", lists_home, name="lists"),
]
