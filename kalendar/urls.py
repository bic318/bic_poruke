from django.urls import path

from . import views

urlpatterns = [
    path("kalendar/", views.month, name="cal"),
    path("kalendar/novo/", views.event_edit, name="cal_new"),
    path("kalendar/osobe/", views.person_search, name="cal_people"),
    path("kalendar/d/<int:pk>/", views.event_detail, name="cal_event"),
    path("kalendar/d/<int:pk>/uredi/", views.event_edit, name="cal_edit"),
    path("kalendar/d/<int:pk>/obrisi/", views.event_delete, name="cal_delete"),
    path("kalendar/d/<int:pk>/kopiraj/", views.event_copy, name="cal_copy"),
    path("kalendar/d/<int:pk>/osoba/", views.assign, name="cal_assign"),
    path("kalendar/d/<int:pk>/osoba/<int:aid>/ukloni/", views.unassign, name="cal_unassign"),
]
