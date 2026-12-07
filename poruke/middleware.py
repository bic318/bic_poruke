from django.conf import settings
from django.utils import translation


class DefaultLanguageMiddleware:
    """
    Start everyone in Bosnian (LANGUAGE_CODE), like STLIC Mekteb, instead of
    following the browser's language. Once someone picks English or Bosanski,
    the language cookie decides.

    ?lang=en or ?lang=bs on any page picks the language and remembers it, so a
    link like https://poruke.stlic.org/privacy/?lang=en opens in English
    (used for the carrier registration).
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        lang = request.GET.get("lang", "")
        codes = {code for code, _name in settings.LANGUAGES}
        if lang in codes:
            request.COOKIES[settings.LANGUAGE_COOKIE_NAME] = lang
            translation.activate(lang)
        elif settings.LANGUAGE_COOKIE_NAME not in request.COOKIES:
            request.META["HTTP_ACCEPT_LANGUAGE"] = settings.LANGUAGE_CODE
        response = self.get_response(request)
        if lang in codes:
            response.set_cookie(settings.LANGUAGE_COOKIE_NAME, lang, max_age=365 * 24 * 3600,
                                samesite="Lax", secure=request.is_secure())
        return response
