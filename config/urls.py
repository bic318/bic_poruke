from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

urlpatterns = [
    path("i18n/", include("django.conf.urls.i18n")),  # language switch (set_language)
    path("admin/", admin.site.urls),
    path("login/", auth_views.LoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("korisnici/", include("pristup.urls")),
    path("sigurnost/", include("sigurnost.urls")),
    path("", include("donacije.urls")),
    path("", include("kalendar.urls")),
    path("", include("poruke.urls")),
]
