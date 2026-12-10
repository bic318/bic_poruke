from django.urls import path

from .views import compose, contacts, imports, lists, misc, replies, sent

urlpatterns = [
    path("", lists.lists_home, name="lists"),
    path("lists/new/", lists.list_edit, name="list_new"),
    path("lists/<int:pk>/", lists.list_detail, name="list_detail"),
    path("lists/<int:pk>/edit/", lists.list_edit, name="list_edit"),
    path("lists/<int:pk>/delete/", lists.list_delete, name="list_delete"),
    path("lists/<int:pk>/add/", lists.list_add_member, name="list_add_member"),
    path("lists/<int:pk>/export.csv", lists.list_export, name="list_export"),

    path("contacts/", contacts.contact_list, name="contacts"),
    path("contacts/new/", contacts.contact_edit, name="contact_new"),
    path("contacts/<int:pk>/edit/", contacts.contact_edit, name="contact_edit"),
    path("contacts/<int:pk>/lists/<int:list_pk>/", contacts.contact_membership, name="contact_membership"),
    path("contacts/<int:pk>/opt-out/", contacts.contact_opt_out, name="contact_opt_out"),
    path("contacts/<int:pk>/delete/", contacts.contact_delete, name="contact_delete"),

    path("compose/", compose.compose, name="compose"),
    path("compose/<int:pk>/", compose.compose, name="compose_edit"),
    path("messages/", sent.message_list, name="messages"),
    path("messages/<int:pk>/", sent.message_detail, name="message_detail"),
    path("messages/<int:pk>/preview/", compose.message_preview, name="message_preview"),
    path("messages/<int:pk>/send/", compose.message_send, name="message_send"),
    path("messages/<int:pk>/test/", compose.message_test, name="message_test"),
    path("messages/<int:pk>/cancel/", sent.message_cancel, name="message_cancel"),
    path("messages/<int:pk>/export.csv", sent.message_export, name="message_export"),

    path("replies/", replies.replies, name="replies"),
    path("replies/mark-read/", replies.mark_read, name="replies_mark_read"),
    path("replies/no-reply/", replies.no_reply, name="replies_no_reply"),
    path("replies/<str:phone>/", replies.conversation, name="conversation"),
    path("replies/<str:phone>/send/", replies.reply, name="reply"),

    path("import/", imports.import_upload, name="import"),
    path("import/<int:pk>/", imports.import_map, name="import_map"),
    path("import/<int:pk>/done/", imports.import_done, name="import_done"),

    path("settings/", misc.settings_view, name="settings"),

    path("twilio/odgovor/", misc.twilio_inbound, name="twilio_inbound"),
    path("twilio/status/", misc.twilio_status, name="twilio_status"),
    path("m/<str:token>.<str:ext>", misc.media_file, name="media_file"),

    path("join/", misc.join, name="join"),
    path("privacy/", misc.privacy, name="privacy"),
    path("terms/", misc.terms, name="terms"),
    path("healthz", misc.healthz, name="healthz"),
]
