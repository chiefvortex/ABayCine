"""Some methods to make HTTP requests"""

from http.cookiejar import CookieJar
from http.cookies import SimpleCookie
from urllib.parse import *
from urllib.request import *

_UNSET = object()
_SSL_CONTEXT = None
_DEFAULT_OPENER = None


class HttpResponse(object):
 __slots__ = ('url', 'raw_data', 'headers', 'cookies', '_encoding', '_data')

 def __init__(self, raw_data, headers=None, cookies=None, url=None, encoding='latin1'):
  self.url = url
  self.raw_data = raw_data
  self.headers = headers if headers is not None else {}
  self.cookies = cookies if cookies is not None else {}
  self._encoding = encoding or 'latin1'
  self._data = _UNSET

 @property
 def data(self):
  if self._data is _UNSET:
   self._data = self.raw_data.decode(self._encoding)
  return self._data

 def __len__(self):
  return 3

 def __iter__(self):
  yield self.data
  yield self.headers
  yield self.cookies

 def __getitem__(self, index):
  if isinstance(index, slice):
   return (self.data, self.headers, self.cookies)[index]
  if index < 0:
   index += 3
  if index == 0:
   return self.data
  if index == 1:
   return self.headers
  if index == 2:
   return self.cookies
  raise IndexError('HttpResponse index out of range')

 def __repr__(self):
  return 'HttpResponse(url=%r, raw_len=%d, headers=%r, cookies=%r)' % (
   self.url, len(self.raw_data), self.headers, self.cookies
  )


def _get_ssl_context():
 global _SSL_CONTEXT
 if _SSL_CONTEXT is None:
  try:
   import ssl
   try:
    import certifi
    cafile = certifi.where()
   except ImportError:
    cafile = None
   _SSL_CONTEXT = ssl.create_default_context(cafile=cafile)
  except Exception:
   # App engine or environment without ssl
   pass
 return _SSL_CONTEXT


def _get_opener(auth=None, full_url=None, proxies=None):
 global _DEFAULT_OPENER
 if not auth and not proxies:
  if _DEFAULT_OPENER is None:
   handlers = []
   ctx = _get_ssl_context()
   if ctx is not None:
    handlers.append(HTTPSHandler(context=ctx))
   _DEFAULT_OPENER = build_opener(*handlers)
  return _DEFAULT_OPENER

 handlers = []
 if proxies:
  handlers.append(ProxyHandler(proxies))
 if auth:
  manager = HTTPPasswordMgrWithDefaultRealm()
  manager.add_password(None, full_url, auth[0], auth[1])
  handlers.append(HTTPBasicAuthHandler(manager))
  handlers.append(HTTPDigestAuthHandler(manager))
 ctx = _get_ssl_context()
 if ctx is not None:
  handlers.append(HTTPSHandler(context=ctx))
 return build_opener(*handlers)


def _extract_cookies(response, req, resp_headers):
 if not any(k.lower() == 'set-cookie' for k in resp_headers):
  return {}
 cookies = {}
 try:
  cj = CookieJar()
  cj.extract_cookies(response, req)
  for c in cj:
   cookies[c.name] = c.value
 except Exception:
  pass
 if not cookies:
  for k, v in resp_headers.items():
   if k.lower() == 'set-cookie' and v:
    sc = SimpleCookie()
    try:
     sc.load(v)
     for name, morsel in sc.items():
      cookies[name] = morsel.value
    except Exception:
     pass
 return cookies


def get(url, data=None, headers=None, cookies=None, auth=None, proxies=None):
 if data:
  url = str(url) + '?' + urlencode(data)
 return request(url, None, headers, cookies, auth, proxies)


def post(url, data=None, headers=None, cookies=None, auth=None, proxies=None):
 return request(url, data, headers, cookies, auth, proxies)


def request(url, data=None, headers=None, cookies=None, auth=None, proxies=None):
 hdrs = dict(headers) if headers else {}
 if cookies:
  hdrs['Cookie'] = '; '.join(quote(k) + '=' + quote(v) for (k, v) in cookies.items())
 req = Request(str(url), data, hdrs)
 opener = _get_opener(auth=auth, full_url=req.get_full_url(), proxies=proxies)
 with opener.open(req) as response:
  resp_headers = dict(response.headers)
  raw_contents = response.read()
  resp_url = urlparse(response.geturl())
  resp_cookies = _extract_cookies(response, req, resp_headers)
 return HttpResponse(
  raw_data=raw_contents,
  headers=resp_headers,
  cookies=resp_cookies,
  url=resp_url,
  encoding=resp_headers.get('charset', 'latin1'),
 )
