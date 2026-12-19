"""Django's SMTP backend, but it introduces itself to the mail server (EHLO) with
settings.EMAIL_LOCAL_HOSTNAME (the site's name) instead of the server machine's own name."""
from django.conf import settings
from django.core.mail.backends.smtp import EmailBackend as DjangoSMTP


class EmailBackend(DjangoSMTP):
    def open(self):
        if self.connection:
            return False
        if self._partial_connection is not None:
            self._close_connection(self._partial_connection)
            self._partial_connection = None
        params = {"local_hostname": settings.EMAIL_LOCAL_HOSTNAME}
        if self.timeout is not None:
            params["timeout"] = self.timeout
        if self.use_ssl:
            params["context"] = self.ssl_context
        try:
            self._partial_connection = self.connection_class(self.host, self.port, **params)
            if not self.use_ssl and self.use_tls:
                self._partial_connection.starttls(context=self.ssl_context)
            if self.username and self.password:
                self._partial_connection.login(self.username, self.password)
            self.connection = self._partial_connection
            self._partial_connection = None
            return True
        except OSError:
            if not self.fail_silently:
                raise
