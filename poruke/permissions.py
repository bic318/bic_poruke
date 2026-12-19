"""
Roles:
- Admin (staff user): everything – settings, imports, all lists, users (in /admin).
- List manager: any user listed as a manager on a list can send to it and edit its members.
- Viewer: any other logged-in user can read lists, contacts and sent messages.
"""
from django.core.exceptions import PermissionDenied
from django.utils.translation import gettext as _

from .models import ContactList


def is_admin(user):
    return user.is_authenticated and (user.is_staff or user.is_superuser)


def sendable_lists(user):
    from .hooks import visible_lists

    qs = ContactList.objects.filter(is_active=True)
    return visible_lists(user, qs if is_admin(user) else qs.filter(managers=user))


def sendable_contacts(user):
    """Contacts a user may text one-to-one: everyone for admins, members of their lists for list managers."""
    from .models import Contact

    if is_admin(user):
        return Contact.objects.all()
    return Contact.objects.filter(memberships__contact_list__in=sendable_lists(user)).distinct()


def can_send(user):
    return is_admin(user) or sendable_lists(user).exists()


def can_manage_list(user, lst):
    return is_admin(user) or lst.managers.filter(pk=user.pk).exists()


def require_admin(user):
    if not is_admin(user):
        raise PermissionDenied(_("Only admins can do this."))


def require_sender(user):
    if not can_send(user):
        raise PermissionDenied(_("You can't send messages. Ask an admin to make you a list manager."))
