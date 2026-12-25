import binascii
import io
from xml.dom import minidom

from .backend import *
from ..apk import *

class AndroidInterface:
 def __init__(self, backend):
  self.backend = backend

 def installApk(self, apkFile):
  apk = ApkParser(apkFile)

  # Mount android data partition
  dataDir = self.backend.mountAndroidData()
  commitBackup = False

  # Patch packages.xml
  xmlFile = dataDir + '/system/packages.xml'
  xmlData = io.BytesIO()
  self.backend.readFile(xmlFile, xmlData)
  xmlData = self.patchXml(xmlData.getvalue(), apk.getPackageName(), apk.getCert())
  if xmlData:
   self.backend.writeFile(xmlFile, io.BytesIO(xmlData))
   commitBackup = True

  # Write apk
  i = 0
  while True:
   path = '%s/app/app-%d.apk' % (dataDir, i)
   try:
    self.backend.readFile(path, io.BytesIO())
   except:
    break
   i += 1
  apkFile.seek(0)
  self.backend.writeFile(path, apkFile)

  # Unmount android data partition
  self.backend.unmountAndroidData(commitBackup)

 def patchXml(self, xmlData, packageName, certKey):
  return _patchXmlFast(xmlData, packageName, certKey)


import re as _re
from xml.etree import ElementTree as _ET
from xml.parsers import expat as _expat

_XML_ENC_RE = _re.compile(br'''\bencoding\s*=\s*(['"])([^'"]*)\1''', _re.IGNORECASE)
_XML_WS = b' \t\r\n'
_XML_NAME_STOP = b' \t\r\n=/>'


def _isSimpleUtf8Xml(raw):
 if b'\x00' in raw or raw.startswith((b'\xff\xfe', b'\xfe\xff')):
  return False
 if b'<!DOCTYPE' in raw:
  return False
 start = 3 if raw.startswith(b'\xef\xbb\xbf') else 0
 if raw[start:start + 5] == b'<?xml':
  end = raw.find(b'?>', start + 5, start + 256)
  if end < 0:
   return False
  if b'encoding' in raw[start + 5:end]:
   m = _XML_ENC_RE.search(raw, start + 5, end)
   if m is None or m.group(2).lower() not in (b'utf-8', b'utf8', b'us-ascii', b'ascii'):
    return False
 return True


def _escapeXmlAttr(val):
 return (
  val.replace('&', '&amp;')
  .replace('<', '&lt;')
  .replace('"', '&quot;')
  .replace('>', '&gt;')
  .encode('utf-8')
 )


def _patchStartTagAttr(raw, tagStart, attrName, newValBytes):
 n = len(raw)
 if tagStart < 0 or tagStart >= n or raw[tagStart:tagStart + 1] != b'<':
  return None
 i = tagStart + 1
 while i < n and raw[i] not in _XML_NAME_STOP:
  i += 1
 while i < n:
  wsStart = i
  while i < n and raw[i] in _XML_WS:
   i += 1
  if i >= n:
   return None
  if raw[i:i + 1] == b'>':
   return (wsStart, wsStart, b' ' + attrName + b'="' + newValBytes + b'"')
  if raw[i:i + 2] == b'/>':
   return (wsStart, wsStart, b' ' + attrName + b'="' + newValBytes + b'"')
  nameStart = i
  while i < n and raw[i] not in _XML_NAME_STOP:
   i += 1
  if i == nameStart:
   return None
  curName = raw[nameStart:i]
  while i < n and raw[i] in _XML_WS:
   i += 1
  if i >= n or raw[i:i + 1] != b'=':
   return None
  i += 1
  while i < n and raw[i] in _XML_WS:
   i += 1
  if i >= n:
   return None
  quote = raw[i:i + 1]
  if quote != b'"' and quote != b"'":
   return None
  valEnd = raw.find(quote, i + 1)
  if valEnd < 0:
   return None
  if curName == attrName:
   return (i, valEnd + 1, b'"' + newValBytes + b'"')
  i = valEnd + 1
 return None


def _patchXmlEt(xmlData, packageName, certKey):
 try:
  try:
   tb = _ET.TreeBuilder(insert_comments=True, insert_pis=True)
   root = _ET.fromstring(xmlData, parser=_ET.XMLParser(target=tb))
  except TypeError:
   root = _ET.fromstring(xmlData)
 except _ET.ParseError:
  _expat.ParserCreate().Parse(xmlData, True)
  raise

 packageElementsByName = {}
 firstSigsByPkg = {}
 certKeysByIndex = {}
 definedCertIndexesByName = {}
 dependantCertElementsByIndex = {}

 for pkg in root.iter('package'):
  name = pkg.get('name', '')
  packageElementsByName[name] = pkg
  sigsIter = pkg.iter('sigs')
  try:
   sigs0 = next(sigsIter)
  except StopIteration:
   raise IndexError('list index out of range')
  firstSigsByPkg[id(pkg)] = sigs0
  for certEl in sigs0.iter('cert'):
   index = int(certEl.get('index', ''))
   if 'key' in certEl.attrib:
    certKeysByIndex[index] = certEl.attrib['key']
    definedCertIndexesByName.setdefault(name, []).append(index)
   else:
    dependantCertElementsByIndex.setdefault(index, []).append(certEl)

 if packageName in packageElementsByName:
  pkg = packageElementsByName[packageName]
  pkg.set('version', '0')

  sigs0 = firstSigsByPkg[id(pkg)]
  newSigs = _ET.Element('sigs', {'count': '1'})
  _ET.SubElement(newSigs, 'cert', {
   'index': str(max(certKeysByIndex.keys()) + 1),
   'key': binascii.hexlify(certKey).decode('ascii'),
  })
  newSigs.tail = sigs0.tail

  replaced = False
  for i, child in enumerate(pkg):
   if child is sigs0:
    pkg[i] = newSigs
    replaced = True
    break
  if not replaced:
   for parent in pkg.iter():
    for i, child in enumerate(parent):
     if child is sigs0:
      parent[i] = newSigs
      replaced = True
      break
    if replaced:
     break

  for idx in definedCertIndexesByName.get(packageName, []):
   for e in dependantCertElementsByIndex.get(idx, [])[:1]:
    e.set('key', certKeysByIndex[idx])

  try:
   return _ET.tostring(root, encoding='utf-8', xml_declaration=True)
  except TypeError:
   return b'<?xml version="1.0" encoding="utf-8"?>' + _ET.tostring(root, encoding='utf-8')


def _patchXmlFast(xmlData, packageName, certKey):
 if isinstance(xmlData, bytes):
  raw = xmlData
 elif isinstance(xmlData, (bytearray, memoryview)):
  raw = bytes(xmlData)
 else:
  return _patchXmlEt(xmlData, packageName, certKey)

 if not raw:
  _expat.ParserCreate().Parse(raw, True)
  return None

 if not _isSimpleUtf8Xml(raw) or not isinstance(packageName, str):
  return _patchXmlEt(raw, packageName, certKey)

 if (
  packageName
  and b'&' not in raw
  and (b'<sigs' in raw or b'<package' not in raw)
  and packageName.encode('utf-8') not in raw
 ):
  _expat.ParserCreate().Parse(raw, True)
  return None

 parser = _expat.ParserCreate()
 seenPkgs = set()
 certKeys = {}
 targetDefinedIndexes = []
 firstDepCertOffset = {}
 inPkg = False
 curPkgName = ''
 curPkgStart = -1
 curPkgSigsCount = 0
 inFirstSigs = False
 sigsDepth = 0
 curSigsStart = -1
 curSigsEnd = -1
 targetPkgStart = -1
 targetSigsStart = -1
 targetSigsEnd = -1
 needFallback = False

 def startElement(tag, attrs):
  nonlocal inPkg, curPkgName, curPkgStart, curPkgSigsCount
  nonlocal inFirstSigs, sigsDepth, curSigsStart, needFallback
  if tag not in ('cert', 'package', 'sigs') or needFallback:
   return
  if tag == 'cert':
   if not inFirstSigs:
    return
   try:
    idx = int(attrs.get('index', ''))
   except ValueError:
    needFallback = True
    return
   if 'key' in attrs:
    certKeys[idx] = attrs['key']
    if curPkgName == packageName:
     targetDefinedIndexes.append(idx)
   elif idx not in firstDepCertOffset:
    firstDepCertOffset[idx] = parser.CurrentByteIndex
  elif tag == 'package':
   if inPkg:
    needFallback = True
    return
   name = attrs.get('name', '')
   if name in seenPkgs:
    needFallback = True
    return
   seenPkgs.add(name)
   inPkg = True
   curPkgName = name
   curPkgStart = parser.CurrentByteIndex if name == packageName else -1
   curPkgSigsCount = 0
   inFirstSigs = False
   sigsDepth = 0
   curSigsStart = -1
  else:
   if not inPkg:
    return
   if inFirstSigs:
    sigsDepth += 1
   else:
    curPkgSigsCount += 1
    if curPkgSigsCount == 1:
     inFirstSigs = True
     sigsDepth = 1
     if curPkgName == packageName:
      curSigsStart = parser.CurrentByteIndex

 def endElement(tag):
  nonlocal inPkg, inFirstSigs, sigsDepth, curSigsEnd
  nonlocal targetPkgStart, targetSigsStart, targetSigsEnd, needFallback
  if tag not in ('package', 'sigs') or needFallback:
   return
  if tag == 'sigs':
   if not inFirstSigs:
    return
   sigsDepth -= 1
   if sigsDepth == 0:
    inFirstSigs = False
    if curPkgName == packageName:
     idx = parser.CurrentByteIndex
     if idx + 6 < len(raw) and raw[idx:idx + 6] == b'</sigs' and raw[idx + 6] in b'> \t\r\n':
      gt = raw.find(b'>', idx + 6)
      if gt < 0:
       needFallback = True
       return
      idx = gt + 1
     curSigsEnd = idx
  else:
   if not inPkg:
    return
   if curPkgSigsCount == 0:
    needFallback = True
   elif curPkgName == packageName:
    targetPkgStart = curPkgStart
    targetSigsStart = curSigsStart
    targetSigsEnd = curSigsEnd
   inPkg = False
   inFirstSigs = False

 parser.StartElementHandler = startElement
 parser.EndElementHandler = endElement
 parser.Parse(raw, True)

 if needFallback:
  return _patchXmlEt(raw, packageName, certKey)
 if targetPkgStart < 0:
  return None

 newIdx = max(certKeys.keys()) + 1
 newKeyHex = binascii.hexlify(certKey)
 pkgEdit = _patchStartTagAttr(raw, targetPkgStart, b'version', b'0')
 if pkgEdit is None or targetSigsStart < pkgEdit[1] or targetSigsEnd < targetSigsStart:
  return _patchXmlEt(raw, packageName, certKey)

 newSigs = b'<sigs count="1"><cert index="%d" key="%s"/></sigs>' % (newIdx, newKeyHex)
 edits = [pkgEdit, (targetSigsStart, targetSigsEnd, newSigs)]

 seenDepOffsets = set()
 for idx in targetDefinedIndexes:
  depOff = firstDepCertOffset.get(idx)
  if depOff is None or depOff in seenDepOffsets:
   continue
  seenDepOffsets.add(depOff)
  if targetSigsStart <= depOff < targetSigsEnd:
   continue
  depEdit = _patchStartTagAttr(raw, depOff, b'key', _escapeXmlAttr(certKeys[idx]))
  if depEdit is None:
   return _patchXmlEt(raw, packageName, certKey)
  edits.append(depEdit)

 edits.sort(key=lambda e: e[0])
 out = []
 cursor = 3 if raw.startswith(b'\xef\xbb\xbf') else 0
 for s, e, rep in edits:
  if s < cursor:
   return _patchXmlEt(raw, packageName, certKey)
  out.append(raw[cursor:s])
  out.append(rep)
  cursor = e
 out.append(raw[cursor:])
 return b''.join(out)
