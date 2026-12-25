import codecs as _codecs
import struct as _struct


def AXMLPrinter(*args, **kwargs):
 from axmlparserpy.axmlprinter import AXMLPrinter as _cls
 return _cls(*args, **kwargs)


class _LazyContentInfo:
 def __call__(self, *args, **kwargs):
  from asn1crypto.cms import ContentInfo as _cls
  return _cls(*args, **kwargs)

 def __getattr__(self, name):
  from asn1crypto.cms import ContentInfo as _cls
  return getattr(_cls, name)


ContentInfo = _LazyContentInfo()
from xml.dom import minidom
from zipfile import ZipFile

class ApkParser:
 def __init__(self, file):
  self._file = ZipFile(file)

 def getManifest(self):
  return minidom.parseString(AXMLPrinter(self._file.read('AndroidManifest.xml')).getBuff())

 def getPackageName(self):
  return self.getManifest().documentElement.getAttribute('package')

 def getVersionCode(self):
  if getattr(self, '_manifest', None) is not None:
   return int(self._manifest.documentElement.getAttribute('android:versionCode'))
  meta = self._getAxmlMeta()
  if meta is not None and meta[1] is not None:
   return meta[1]
  return int(self.getManifest().documentElement.getAttribute('android:versionCode'))

 def getVersionName(self):
  if getattr(self, '_manifest', None) is not None:
   return self._manifest.documentElement.getAttribute('android:versionName')
  meta = self._getAxmlMeta()
  if meta is not None and meta[2] is not None:
   return meta[2]
  return self.getManifest().documentElement.getAttribute('android:versionName')

 def getMinSdkVersion(self):
  if getattr(self, '_manifest', None) is not None:
   return int(self._manifest.documentElement.getElementsByTagName('uses-sdk')[0].getAttribute('android:minSdkVersion'))
  meta = self._getAxmlMeta()
  if meta is not None and meta[3] is not None:
   return meta[3]
  return int(self.getManifest().documentElement.getElementsByTagName('uses-sdk')[0].getAttribute('android:minSdkVersion'))

 def _getAxmlMeta(self):
  meta = getattr(self, '_axmlMeta', False)
  if meta is False:
   meta = self._parseAxmlMeta(self._file.read('AndroidManifest.xml'))
   self._axmlMeta = meta
  return meta

 @staticmethod
 def _parseAxmlMeta(data):
  if not isinstance(data, (bytes, bytearray, memoryview)):
   return None
  buf = data if isinstance(data, (bytes, bytearray)) else bytes(data)
  n = len(buf)
  if n < 8:
   return None
  xmlType, xmlHdrSize, xmlSize = _struct.unpack_from('<HHI', buf, 0)
  if xmlType != 0x0003 or xmlHdrSize < 8 or xmlSize > n or xmlHdrSize > xmlSize:
   return None

  poolPos = -1
  poolEnd = 0
  offsetsBase = 0
  stringCount = 0
  poolDataStart = 0
  isUtf8 = False
  strCache = {}

  def _getStr(idx):
   if idx in strCache:
    return strCache[idx]
   if poolPos < 0 or idx >= stringCount:
    return None
   strOff = _struct.unpack_from('<I', buf, offsetsBase + idx * 4)[0]
   p = poolDataStart + strOff
   if p >= poolEnd:
    return None
   if isUtf8:
    b0 = buf[p]
    p += 2 if (b0 & 0x80) else 1
    if p >= poolEnd:
     return None
    b1 = buf[p]
    if b1 & 0x80:
     if p + 1 >= poolEnd:
      return None
     u8len = ((b1 & 0x7F) << 8) | buf[p + 1]
     p += 2
    else:
     u8len = b1
     p += 1
    if p + u8len > poolEnd:
     return None
    try:
     s = buf[p:p + u8len].decode('utf-8')
    except UnicodeDecodeError:
     return None
   else:
    if p + 2 > poolEnd:
     return None
    u0 = _struct.unpack_from('<H', buf, p)[0]
    if u0 & 0x8000:
     if p + 4 > poolEnd:
      return None
     u16len = ((u0 & 0x7FFF) << 16) | _struct.unpack_from('<H', buf, p + 2)[0]
     p += 4
    else:
     u16len = u0
     p += 2
    byteLen = u16len * 2
    if p + byteLen > poolEnd:
     return None
    try:
     s = _codecs.utf_16_le_decode(buf[p:p + byteLen], 'strict', True)[0]
    except UnicodeDecodeError:
     return None
   strCache[idx] = s
   return s

  resMapBase = -1
  resMapCount = 0
  androidUriIdx = None
  sawNamespace = False
  depth = 0
  sawManifest = False
  sawUsesSdk = False
  pkg = None
  verCode = None
  verName = None
  minSdk = None

  pos = xmlHdrSize
  while pos + 8 <= xmlSize:
   cType, cHdrSize, cSize = _struct.unpack_from('<HHI', buf, pos)
   if cHdrSize < 8 or cSize < cHdrSize or pos + cSize > xmlSize:
    return None
   cEnd = pos + cSize

   if cType == 0x0001:
    if cHdrSize < 28 or pos + 28 > cEnd:
     return None
    sCount, _stCount, flags, stringsStart, _stylesStart = _struct.unpack_from('<IIIII', buf, pos + 8)
    offBase = pos + cHdrSize
    if offBase + sCount * 4 > cEnd or (sCount > 0 and stringsStart >= cSize):
     return None
    poolPos = pos
    poolEnd = cEnd
    offsetsBase = offBase
    stringCount = sCount
    poolDataStart = pos + stringsStart
    isUtf8 = bool(flags & 0x0100)
    strCache.clear()

   elif cType == 0x0180:
    resMapBase = pos + cHdrSize
    resMapCount = (cSize - cHdrSize) // 4

   elif cType == 0x0100:
    if cHdrSize < 16 or pos + cHdrSize + 8 > cEnd:
     return None
    prefixIdx, uriIdx = _struct.unpack_from('<II', buf, pos + cHdrSize)
    uriStr = _getStr(uriIdx)
    prefixStr = _getStr(prefixIdx)
    if uriStr is None or prefixStr is None:
     return None
    sawNamespace = True
    if uriStr == 'http://schemas.android.com/apk/res/android':
     if prefixStr != 'android':
      return None
     androidUriIdx = uriIdx

   elif cType == 0x0102:
    if poolPos < 0 or cHdrSize < 16:
     return None
    extBase = pos + cHdrSize
    if extBase + 20 > cEnd:
     return None
    _elemNs, elemNameIdx, attrStart, attrSize, attrCount = _struct.unpack_from('<IIHHH', buf, extBase)
    if attrSize < 20 or extBase + attrStart + attrCount * attrSize > cEnd:
     return None
    elemName = _getStr(elemNameIdx)
    if elemName is None:
     return None

    if depth == 0:
     if sawManifest or elemName != 'manifest':
      return None
     sawManifest = True
     pkg = ''
     verName = ''
     for k in range(attrCount):
      aOff = extBase + attrStart + k * attrSize
      aNs, aNameIdx, aRawIdx, _tSize, _tRes0, aType, aData = _struct.unpack_from('<IIIHBBI', buf, aOff)
      resId = _struct.unpack_from('<I', buf, resMapBase + aNameIdx * 4)[0] if (resMapBase >= 0 and aNameIdx < resMapCount) else 0
      if aNs == 0xFFFFFFFF and _getStr(aNameIdx) == 'package':
       if aType == 0x03:
        s = _getStr(aData if aData != 0xFFFFFFFF else aRawIdx)
        if s is None:
         return None
        pkg = s
       else:
        return None
      elif resId == 0x0101021b or (resId == 0 and aNs != 0xFFFFFFFF and (not sawNamespace or aNs == androidUriIdx) and _getStr(aNameIdx) == 'versionCode'):
       if aType == 0x10:
        verCode = aData if aData < 0x80000000 else aData - 0x100000000
       elif aType == 0x03:
        s = _getStr(aData if aData != 0xFFFFFFFF else aRawIdx)
        if s is None:
         return None
        try:
         verCode = int(s)
        except ValueError:
         return None
       else:
        return None
      elif resId == 0x0101021c or (resId == 0 and aNs != 0xFFFFFFFF and (not sawNamespace or aNs == androidUriIdx) and _getStr(aNameIdx) == 'versionName'):
       if aType == 0x03:
        s = _getStr(aData if aData != 0xFFFFFFFF else aRawIdx)
        if s is None:
         return None
        verName = s
       elif aType == 0x10:
        verName = str(aData if aData < 0x80000000 else aData - 0x100000000)
       else:
        return None

    elif elemName == 'uses-sdk' and not sawUsesSdk:
     sawUsesSdk = True
     for k in range(attrCount):
      aOff = extBase + attrStart + k * attrSize
      aNs, aNameIdx, aRawIdx, _tSize, _tRes0, aType, aData = _struct.unpack_from('<IIIHBBI', buf, aOff)
      resId = _struct.unpack_from('<I', buf, resMapBase + aNameIdx * 4)[0] if (resMapBase >= 0 and aNameIdx < resMapCount) else 0
      if resId == 0x0101020c or (resId == 0 and aNs != 0xFFFFFFFF and (not sawNamespace or aNs == androidUriIdx) and _getStr(aNameIdx) == 'minSdkVersion'):
       if aType == 0x10:
        minSdk = aData if aData < 0x80000000 else aData - 0x100000000
       elif aType == 0x03:
        s = _getStr(aData if aData != 0xFFFFFFFF else aRawIdx)
        if s is None:
         return None
        try:
         minSdk = int(s)
        except ValueError:
         return None
       else:
        return None
     if sawManifest:
      break

    depth += 1

   elif cType == 0x0103:
    if depth <= 0:
     return None
    depth -= 1

   pos = cEnd

  if not sawManifest:
   return None
  return pkg, verCode, verName, minSdk

 @staticmethod
 def _extractPkcs7Certs(data):
  if not isinstance(data, (bytes, bytearray, memoryview)):
   return None
  buf = data if isinstance(data, bytes) else bytes(data)
  n = len(buf)

  def _tlv(pos, limit):
   if pos + 2 > limit:
    return None
   tag = buf[pos]
   if (tag & 0x1F) == 0x1F:
    return None
   lb = buf[pos + 1]
   pos += 2
   if lb < 0x80:
    length = lb
   else:
    nb = lb & 0x7F
    if nb == 0 or nb > 4 or pos + nb > limit or buf[pos] == 0:
     return None
    length = int.from_bytes(buf[pos:pos + nb], 'big')
    if length < 0x80:
     return None
    pos += nb
   end = pos + length
   if end > limit:
    return None
   return tag, pos, end

  outer = _tlv(0, n)
  if outer is None or outer[0] != 0x30 or outer[2] != n:
   return None
  oid = _tlv(outer[1], n)
  if oid is None or oid[0] != 0x06 or buf[oid[1]:oid[2]] != b'\x2a\x86\x48\x86\xf7\x0d\x01\x07\x02':
   return None
  ctx0 = _tlv(oid[2], n)
  if ctx0 is None or ctx0[0] != 0xA0 or ctx0[2] != n:
   return None
  sd = _tlv(ctx0[1], n)
  if sd is None or sd[0] != 0x30 or sd[2] != n:
   return None

  ver = _tlv(sd[1], n)
  if ver is None or ver[0] != 0x02:
   return None
  digests = _tlv(ver[2], n)
  if digests is None or digests[0] != 0x31:
   return None
  encap = _tlv(digests[2], n)
  if encap is None or encap[0] != 0x30:
   return None
  certSet = _tlv(encap[2], n)
  if certSet is None or certSet[0] != 0xA0:
   return None

  certs = []
  cPos = certSet[1]
  cLimit = certSet[2]
  while cPos < cLimit:
   cStart = cPos
   certTlv = _tlv(cPos, cLimit)
   if certTlv is None or certTlv[0] != 0x30:
    return None
   tbs = _tlv(certTlv[1], certTlv[2])
   if tbs is None or tbs[0] != 0x30:
    return None
   alg = _tlv(tbs[2], certTlv[2])
   if alg is None or alg[0] != 0x30:
    return None
   sig = _tlv(alg[2], certTlv[2])
   if sig is None or sig[0] != 0x03 or sig[2] != certTlv[2] or sig[2] <= sig[1] or buf[sig[1]] >= 8:
    return None
   certs.append(buf[cStart:certTlv[2]])
   cPos = certTlv[2]

  nextTlv = _tlv(cLimit, n)
  if nextTlv is None:
   return None
  if nextTlv[0] == 0xA1:
   nextTlv = _tlv(nextTlv[2], n)
   if nextTlv is None:
    return None
  if nextTlv[0] != 0x31 or nextTlv[2] != n:
   return None
  return tuple(certs)

 def _getCerts(self):
  certs = getattr(self, '_certsCache', None)
  if certs is not None:
   yield from certs
   return
  out = []
  for info in self._file.infolist():
   if info.filename.startswith('META-INF/') and info.filename.endswith('.RSA'):
    raw = self._file.read(info)
    parsed = self._extractPkcs7Certs(raw)
    if parsed is not None:
     for cert in parsed:
      out.append(cert)
      yield cert
    else:
     for cert in ContentInfo.load(raw)['content']['certificates']:
      dumped = cert.dump()
      out.append(dumped)
      yield dumped
  self._certsCache = tuple(out)

 def getCert(self):
  certs = getattr(self, '_certsCache', None)
  if certs is None:
   certs = tuple(self._getCerts())
  if len(certs) != 1:
   raise Exception('Cannot read certificate')
  return certs[0]
