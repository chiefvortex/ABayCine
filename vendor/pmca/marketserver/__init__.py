"""Provides the server part of the functionality used to download apps over USB"""

import json

from . import constants
from .. import xpd

def parsePostData(data):
 """Parses the data submitted by the camera to the portal url

 Returns:
  {
   'accountinfo': {
    'signinid': 'appstore email address',
    'accountid': 'appstore portal id',
    'registered': '1',
   },
   'applications': [{
    'name': 'application name',
    'version': 'application version',
   }, ...],
   'deviceinfo': {
    'deviceid': 'device id',
    'fwversion': 'firmware version',
    'productcode': 'product code',
    'name': 'camera name',
    'battery': 'battery level',
    'freespace': 'free space',
    'storagetotalsize': 'total space',
   },
   'session': {
    'correlationid': 'correlation id',
   },
   'profileversion': {
    'version': '1',
   },
  }
 """
 return json.loads(data.decode('latin1'))

from collections import OrderedDict as _OrderedDict

_CACHE_MAX = 64
_CIC_CACHE = _OrderedDict()
_INSTALL_JSON_CACHE = _OrderedDict()
_EMPTY_JSON_RESPONSE = b'{"actions": []}'

def getXpdResponse(correlation, url):
 """Creates an xpd file which points the camera to the supplied portal url"""
 if type(url) is str:
  cic = _CIC_CACHE.get(url)
  if cic is not None:
   _CIC_CACHE.move_to_end(url)
  else:
   cic = xpd.calculateChecksum(url.encode('latin1'))
   _CIC_CACHE[url] = cic
   if len(_CIC_CACHE) > _CACHE_MAX:
    _CIC_CACHE.popitem(last=False)
  if (type(correlation) is str and type(cic) is str
      and '\n' not in url and '\r' not in url and '%' not in url
      and '\n' not in correlation and '\r' not in correlation and '%' not in correlation):
   try:
    return ('[%s]\nTCD = %s\nTKN = %s\nCIC = %s\n\n' % (xpd.constants.sectionName, url, correlation, cic)).encode('latin1')
   except UnicodeEncodeError:
    pass
  return xpd.dump({
   'TCD': url,
   'TKN': correlation,
   'CIC': cic
  })
 return xpd.dump({
  'TCD': url,
  'TKN': correlation,
  'CIC': xpd.calculateChecksum(url.encode('latin1'))
 })

def getJsonInstallResponse(appName, spkUrl):
 """Creates the response that has to be returned by the portal url to install the given app"""
 if type(appName) is str and type(spkUrl) is str:
  key = (appName, spkUrl)
  cached = _INSTALL_JSON_CACHE.get(key)
  if cached is not None:
   _INSTALL_JSON_CACHE.move_to_end(key)
   return cached
 else:
  key = None
 res = json.dumps({"actions": [{
  "command": "dlandinstall",
  "args": spkUrl,
  "attrs": [{
   "attrname": "appname",
   "attrvalue": appName,
  }],
 }]}).encode('latin1')
 if key is not None:
  _INSTALL_JSON_CACHE[key] = res
  if len(_INSTALL_JSON_CACHE) > _CACHE_MAX:
   _INSTALL_JSON_CACHE.popitem(last=False)
 return res

def getJsonResponse():
 """Creates the response that has to be returned by the portal url if no more actions have to be taken"""
 return _EMPTY_JSON_RESPONSE
