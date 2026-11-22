from django.contrib import admin

from .models import (AppSettings, AuditLog, Contact, ContactList, ImportJob, Inbound, Membership, MediaFile, Message,
                     Recipient, Template)


class MembershipInline(admin.TabularInline):
    model = Membership
    extra = 0
    autocomplete_fields = ["contact_list"]


@admin.register(Contact)
class ContactAdmin(admin.ModelAdmin):
    list_display = ["phone", "last_name", "first_name", "status", "opt_in_source", "updated_at"]
    list_filter = ["status", "language"]
    search_fields = ["phone", "last_name", "first_name", "email"]
    inlines = [MembershipInline]


@admin.register(ContactList)
class ContactListAdmin(admin.ModelAdmin):
    list_display = ["name", "keyword", "public_join", "urgent", "is_active"]
    search_fields = ["name", "keyword"]
    filter_horizontal = ["managers"]


@admin.register(Template)
class TemplateAdmin(admin.ModelAdmin):
    list_display = ["name", "body"]


class RecipientInline(admin.TabularInline):
    model = Recipient
    extra = 0
    fields = ["phone", "status", "segments", "error_code", "sent_at"]
    readonly_fields = fields
    can_delete = False
    show_change_link = True


@admin.register(Message)
class MessageAdmin(admin.ModelAdmin):
    list_display = ["id", "title", "kind", "status", "created_by", "created_at"]
    list_filter = ["kind", "status"]
    inlines = [RecipientInline]


@admin.register(Recipient)
class RecipientAdmin(admin.ModelAdmin):
    list_display = ["phone", "message", "status", "segments", "error_code", "sent_at"]
    list_filter = ["status"]
    search_fields = ["phone", "twilio_sid"]


@admin.register(Inbound)
class InboundAdmin(admin.ModelAdmin):
    list_display = ["phone", "body", "opt_out_type", "keyword_list", "received_at", "read_at"]
    search_fields = ["phone", "body"]


admin.site.register(AppSettings)
admin.site.register(ImportJob, list_display=["file_name", "status", "created_by", "created_at"], exclude=["data"])
admin.site.register(MediaFile, list_display=["original_name", "content_type", "size", "created_at"], exclude=["data"])
admin.site.register(AuditLog, list_display=["created_at", "user", "action", "detail"])
admin.site.site_header = "STLIC Poruke admin"
