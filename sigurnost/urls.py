from django.urls import path

from . import views

urlpatterns = [
    path("", views.home, name="sig_home"),
    path("backup/sada/", views.backup_now, name="sig_backup_now"),
    path("backup/preuzmi/", views.backup_download, name="sig_backup_download"),
    path("drive/spoji/", views.drive_connect, name="sig_drive_connect"),
    path("drive/povratak/", views.drive_callback, name="sig_drive_callback"),
    path("drive/odspoji/", views.drive_disconnect, name="sig_drive_disconnect"),
    path("upozorenje/test/", views.alert_test, name="sig_alert_test"),
    path("otkljucaj/", views.unlock, name="sig_unlock"),
    path("2fa/", views.twofa_verify, name="sig_2fa"),
    path("2fa/postavi/", views.twofa_setup, name="sig_2fa_setup"),
    path("2fa/kodovi/", views.twofa_codes, name="sig_2fa_codes"),
    path("2fa/reset/<int:pk>/", views.twofa_reset, name="sig_2fa_reset"),
]
