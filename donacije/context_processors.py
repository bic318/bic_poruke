def badges(request):
    """Count of portal updates waiting for review (sidebar badge); PORTAL_ON shows the Donor portal button on the home page."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"PORTAL_ON": True}
    from pristup.perms import has

    if not has(user, "ppl_review"):
        return {"PORTAL_ON": True}
    from .models import PortalRequest

    return {"PORTAL_ON": True, "portal_pending": PortalRequest.objects.filter(status="pending").count()}
