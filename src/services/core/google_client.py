"""Google API clients that are safe to cache and call from several threads."""
from google_auth_httplib2 import AuthorizedHttp
from googleapiclient.discovery import build as _discovery_build
from googleapiclient.http import HttpRequest, build_http


def build(name, version, *, credentials, **kwargs):
    """Like ``googleapiclient.discovery.build``, but every request owns its connection.

    httplib2 is not thread-safe. With one shared client, two worker threads read the
    same TLS socket at once, which corrupted the heap and killed the whole process.
    """

    def request_builder(_shared_http, *args, **request_kwargs):
        http = AuthorizedHttp(credentials, http=build_http())
        return HttpRequest(http, *args, **request_kwargs)

    return _discovery_build(
        name, version, credentials=credentials, requestBuilder=request_builder, **kwargs
    )
