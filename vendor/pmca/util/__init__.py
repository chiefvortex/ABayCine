"""Some utility functions to pack and unpack integers"""

import struct
from collections import namedtuple

_U32LE = struct.Struct('<I')
_U32BE = struct.Struct('>I')
_U16LE = struct.Struct('<H')
_U16BE = struct.Struct('>H')
_U8 = struct.Struct('B')

_U32LE_UNPACK = _U32LE.unpack
_U32BE_UNPACK = _U32BE.unpack
_U16LE_UNPACK = _U16LE.unpack
_U16BE_UNPACK = _U16BE.unpack
_U8_UNPACK = _U8.unpack

def parse32le(data):
 return _U32LE_UNPACK(data)[0]

dump32le = _U32LE.pack

def parse32be(data):
 return _U32BE_UNPACK(data)[0]

dump32be = _U32BE.pack

def parse16le(data):
 return _U16LE_UNPACK(data)[0]

dump16le = _U16LE.pack

def parse16be(data):
 return _U16BE_UNPACK(data)[0]

dump16be = _U16BE.pack

def parse8(data):
 return _U8_UNPACK(data)[0]

dump8 = _U8.pack

class Struct(object):
 LITTLE_ENDIAN = '<'
 BIG_ENDIAN = '>'
 PADDING = '%dx'
 CHAR = 'c'
 STR = '%ds'
 INT64 = 'Q'
 INT32 = 'I'
 INT16 = 'H'
 INT8 = 'B'

 def __init__(self, name, fields, byteorder=LITTLE_ENDIAN):
  self.tuple = namedtuple(name, (n for n, fmt in fields if not isinstance(fmt, int)))
  self.format = byteorder + ''.join(self.PADDING % fmt if isinstance(fmt, int) else fmt for n, fmt in fields)
  self.size = struct.calcsize(self.format)

 def unpack(self, data, offset = 0):
  if isinstance(data, bytes):
   data = data[offset:offset+self.size]
  else:
   data.seek(offset)
   data = data.read(self.size)
  if len(data) < self.size:
   return None
  return self.tuple._make(struct.unpack_from(self.format, data))

 def pack(self, **kwargs):
  return struct.pack(self.format, *self.tuple(**kwargs))
