from django.urls import path

from . import views

urlpatterns = [
    path("", views.user_list, name="pristup_users"),
    path("novi/", views.user_edit, name="pristup_user_new"),
    path("<int:pk>/", views.user_edit, name="pristup_user_edit"),
    path("<int:pk>/obrisi/", views.user_delete, name="pristup_user_delete"),
    path("bez-pristupa/", views.no_access, name="pristup_no_access"),
]
