"""A parser for Backup.bin, the settings file used on Sony cameras"""

from collections import namedtuple

from ..util import *

BackupHeader = Struct('BackupHeader', [
 ('magic', Struct.INT32),
 ('cookie', Struct.INT32),
 ('writeComp', Struct.INT32),
 ('revision', Struct.STR % 4),
 ('numSubsystems', Struct.INT32),
 ('numProperties', Struct.INT32),
 ('dataOffset', Struct.INT32),
 ('dataSize', Struct.INT32),
 ('checksum', Struct.INT32),
 ('...', 4),
 ('id1', Struct.INT32),
 ('...', 0x14),
 ('version', Struct.STR % 0x20),
 ('...', 0x60),
 ('region', Struct.STR % 0x20),
 ('...', 0x20),
])

SubsystemTableEntry = Struct('SubsystemTableEntry', [
 ('numProperties', Struct.INT16),
 ('ptr', Struct.INT32),
])

PropertyTableEntryV2 = Struct('PropertyTableEntryV2', [
 ('attr', Struct.INT8),
 ('ptr', Struct.INT32),
])

PropertyTableEntryV4 = Struct('PropertyTableEntryV4', [
 ('attr', Struct.INT16),
 ('ptr', Struct.INT32),
])

OversizeProperty = Struct('OversizeProperty', [
 ('size', Struct.INT16),
])

VariableSizeProperty = Struct('VariableSizeProperty', [
 ('size', Struct.INT16),
 ('maxSize', Struct.INT16),
])

BackupPropertyPtr = namedtuple('BackupPropertyPtr', 'attr, size, maxSize, ptr')

BackupProperty = namedtuple('BackupProperty', 'attr, data, resetData')

class BackupFile:
 def __init__(self, file):
  self.file = file

  self.header = BackupHeader.unpack(self.file)
  if self.header.revision[:2] != b'BK' or self.header.revision[3:] != b'\0':
   raise Exception('Invalid backup file')

  self.revision = int(self.header.revision[2:3])
  if self.revision not in [2, 4]:
   raise Exception('Invalid backup revision')

  self.size = self.header.dataOffset + self.header.dataSize
  if self.header.checksum != self._calcChecksum():
   raise Exception('Wrong checksum')

  self.PropertyTableEntry = PropertyTableEntryV4 if self.revision >= 4 else PropertyTableEntryV2
  self.subsystemTableOffset = BackupHeader.size
  self.propertyTableOffset = self.subsystemTableOffset + self.header.numSubsystems * SubsystemTableEntry.size
  if self.propertyTableOffset + self.header.numProperties * self.PropertyTableEntry.size > self.header.dataOffset:
   raise Exception('Invalid data offset')
  self.file.seek(0)
  self._buf = bytearray(self.file.read(self.size))
  self._bufFile = self.file
  self._subCache = {}
  self._ptrCache = {}
  self._propCache = {}

 def _read32(self, off):
  self.file.seek(off)
  return parse32le(self.file.read(4))

 def _write32(self, off, value):
  self.file.seek(off)
  return self.file.write(dump32le(value))

 def _calcChecksum(self):
  self.file.seek(0)
  data = self.file.read(self.size)
  return sum(bytearray(data[:0x20] + data[0x24:]))

 def updateChecksum(self):
  self._write32(0x20, self._calcChecksum())

 def getRegion(self):
  return self.header.region.decode('latin1').rstrip('\0')

 def getId1(self):
  return self._read32(0x28)

 def setId1(self, enable):
  return self._write32(0x28, 1 if enable else 0)

 def _getBuf(self):
  if self.file is not self._bufFile:
   self.file.seek(0)
   self._buf = bytearray(self.file.read(self.size))
   self._bufFile = self.file
   self._subCache.clear()
   self._ptrCache.clear()
   self._propCache.clear()
  return self._buf

 def _readSubsystemTable(self, i):
  buf = self._getBuf()
  s = self._subCache.get(i)
  if s is not None:
   return s
  if i < 0 or i >= self.header.numSubsystems:
   raise Exception('Invalid subsystem id')
  off = self.subsystemTableOffset + i * SubsystemTableEntry.size
  if off + SubsystemTableEntry.size > len(buf):
   raise Exception('Invalid size')
  s = SubsystemTableEntry.tuple._make(struct.unpack_from(SubsystemTableEntry.format, buf, off))
  if s.ptr + s.numProperties > self.header.numProperties:
   raise Exception('Invalid subsystem')
  self._subCache[i] = s
  return s

 def _getPropertyTableOffset(self, id):
  subsystem = self._readSubsystemTable(id >> 16)
  i = id & 0xffff
  if i >= subsystem.numProperties:
   raise Exception('Invalid property id')
  return self.propertyTableOffset + (subsystem.ptr + i) * self.PropertyTableEntry.size

 def _readPropertyTable(self, id):
  buf = self._getBuf()
  off = self._getPropertyTableOffset(id)
  entry = self.PropertyTableEntry
  if off + entry.size > len(buf):
   raise Exception('Invalid size')
  return entry.tuple._make(struct.unpack_from(entry.format, buf, off))

 def _writePropertyTable(self, id, attr, ptr):
  buf = self._getBuf()
  off = self._getPropertyTableOffset(id)
  packed = self.PropertyTableEntry.pack(attr=attr, ptr=ptr)
  if off + len(packed) <= len(buf):
   buf[off:off + len(packed)] = packed
  self._ptrCache.pop(id, None)
  self._propCache.pop(id, None)
  self.file.seek(off)
  self.file.write(packed)

 def getPropertyAttr(self, id):
  off = self._getPropertyTableOffset(id)
  entry = self.PropertyTableEntry.unpack(self.file, off)
  if entry is None:
   raise Exception('Invalid size')
  buf = self._getBuf()
  packed = self.PropertyTableEntry.pack(attr=entry.attr, ptr=entry.ptr)
  if off + len(packed) <= len(buf) and buf[off:off + len(packed)] != packed:
   buf[off:off + len(packed)] = packed
   self._ptrCache.pop(id, None)
   self._propCache.pop(id, None)
  return entry.attr

 def _readProperty(self, id):
  buf = self._getBuf()
  cached = self._ptrCache.get(id)
  if cached is not None:
   return cached
  property = self._readPropertyTable(id)
  if property.ptr == 0xffffffff:
   raise Exception('Invalid property')

  size = property.ptr >> 24
  maxSize = size
  offset = property.ptr & 0xffffff

  if offset < self.header.dataOffset:
   raise Exception('Invalid offset')

  if size == 0xff:
   if offset + OversizeProperty.size > len(buf):
    raise Exception('Invalid size')
   (size,) = struct.unpack_from(OversizeProperty.format, buf, offset)
   maxSize = size
   offset += OversizeProperty.size
  elif size == 0:
   if offset + VariableSizeProperty.size > len(buf):
    raise Exception('Invalid size')
   size, maxSize = struct.unpack_from(VariableSizeProperty.format, buf, offset)
   offset += VariableSizeProperty.size

  if size > maxSize or offset + maxSize > self.size or offset + maxSize > len(buf):
   raise Exception('Invalid size')

  res = BackupPropertyPtr(property.attr, size, maxSize, offset)
  self._ptrCache[id] = res
  return res

 def getProperty(self, id):
  buf = self._getBuf()
  cached = self._propCache.get(id)
  if cached is not None:
   return cached
  p = self._readProperty(id)
  data = bytes(buf[p.ptr:p.ptr + p.size])
  resetData = bytes(buf[p.ptr + p.maxSize:p.ptr + p.maxSize + p.size]) if p.attr & 0x74 else None
  res = BackupProperty(p.attr, data, resetData)
  self._propCache[id] = res
  return res

 def setProperty(self, id, data):
  buf = self._getBuf()
  p = self._readProperty(id)
  if len(data) == p.size:
   buf[p.ptr:p.ptr + p.size] = data
   self._propCache.pop(id, None)
  if len(data) != p.size:
   raise Exception('Wrong data size')
  self.file.seek(p.ptr)
  self.file.write(data)

 def setPropertyAttr(self, id, attr):
  self._writePropertyTable(id, attr, self._readPropertyTable(id).ptr)

 def listProperties(self):
  for i in range(self.header.numSubsystems):
   for j in range(self._readSubsystemTable(i).numProperties):
    id = i << 16 | j
    p = self._readPropertyTable(id)
    if p.ptr != 0xffffffff:
     yield id, self.getProperty(id)
