from django.conf import settings


class DefaultLanguageMiddleware:
    """
    Start everyone in Bosnian (LANGUAGE_CODE), like STLIC Mekteb, instead of
    following the browser's language. Once someone picks English or Bosanski,
    the language cookie decides.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if settings.LANGUAGE_COOKIE_NAME not in request.COOKIES:
            request.META["HTTP_ACCEPT_LANGUAGE"] = settings.LANGUAGE_CODE
        return self.get_response(request)
