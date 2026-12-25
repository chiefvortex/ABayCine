import copy
import json
import threading
from ..util import http

_jsonCache = {}
_cacheLock = threading.Lock()

def clearCache():
 with _cacheLock:
  _jsonCache.clear()

def _decodeUtf8Text(resp):
 raw = getattr(resp, 'raw_data', None)
 if isinstance(raw, bytes):
  return raw.decode('utf-8')
 if isinstance(raw, (bytearray, memoryview)):
  return bytes(raw).decode('utf-8')
 return resp.data

class GithubApi(object):
 def __init__(self, user, repo):
  self.apiBase = 'https://api.github.com'
  self.rawBase = 'https://raw.githubusercontent.com'
  self.user = user
  self.repo = repo

 def request(self, endpoint, useCache=True):
  key = (self.apiBase, self.user, self.repo, endpoint)
  if useCache:
   with _cacheLock:
    if key in _jsonCache:
     return copy.deepcopy(_jsonCache[key])
  url = '/repos/%s/%s' % (self.user, self.repo) + endpoint
  data = json.loads(_decodeUtf8Text(http.get(self.apiBase + url)))
  with _cacheLock:
   _jsonCache[key] = copy.deepcopy(data)
  return data

 def getFile(self, branch, path):
  resp = http.get(self.rawBase + '/%s/%s/%s/%s' % (self.user, self.repo, branch, path))
  try:
   return _decodeUtf8Text(resp)
  except UnicodeDecodeError:
   return resp.data

 def getReleases(self, useCache=True):
  return self.request('/releases', useCache=useCache)
