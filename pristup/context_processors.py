from .perms import module_access


def access(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"ACCESS": {}}
    return {"ACCESS": module_access(user)}
