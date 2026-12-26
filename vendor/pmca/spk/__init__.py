"""Methods for reading and writing spk files"""

try:
 from Cryptodome.Cipher import AES
 from Cryptodome.PublicKey import RSA
 from Cryptodome.Util.number import bytes_to_long, long_to_bytes
except ImportError:
 from Crypto.Cipher import AES
 from Crypto.PublicKey import RSA
 from Crypto.Util.number import bytes_to_long, long_to_bytes

from . import constants
from . import util
from ..util import *

SpkHeader = Struct('SpkHeader', [
 ('magic', Struct.STR % 4),
 ('keyOffset', Struct.INT32),
])
spkHeaderMagic = b'1spk'

SpkKeyHeader = Struct('SpkKeyHeader', [
 ('keySize', Struct.INT32),
])

_st = __import__('struct')
_SPK_HDR_UNPACK = _st.Struct('<4sI').unpack_from
_SPK_KEY_UNPACK = _st.Struct('<I').unpack_from
del _st
_PKCS7_PADS = tuple(bytes((i,)) * i for i in range(17))
_RSA_KEY_CACHE = {}
_RSA_KEY_CACHE_PARAMS = None

def _is_orig_spk_fn(fn, name, mod_file):
 code = getattr(fn, '__code__', None)
 return code is not None and code.co_filename == mod_file and code.co_name == name

def parse(data):
 """Parses an spk file

 Returns:
  The contained apk data
 """
 global _RSA_KEY_CACHE_PARAMS
 mod_file = parse.__code__.co_filename
 if (
  _is_orig_spk_fn(parseContainer, 'parseContainer', mod_file)
  and _is_orig_spk_fn(decryptKey, 'decryptKey', mod_file)
  and _is_orig_spk_fn(decryptData, 'decryptData', mod_file)
  and constants.paddingSize == 16
  and constants.blockSize > 0
  and (constants.blockSize & 15) == 0
 ):
  mv = data if isinstance(data, memoryview) else memoryview(data)
  if mv.format != 'B' or mv.ndim != 1:
   mv = mv.cast('B')
  total = len(mv)
  if total < 8:
   raise ValueError('Truncated SPK header')
  magic, keyOff = _SPK_HDR_UNPACK(mv, 0)
  if magic != spkHeaderMagic:
   raise Exception('Wrong magic')
  khOff = 8 + keyOff
  if khOff + 4 > total:
   raise ValueError('Truncated SPK key header')
  keySize = _SPK_KEY_UNPACK(mv, khOff)[0]
  kStart = khOff + 4
  dataOffset = kStart + keySize
  if dataOffset > total:
   raise ValueError('Invalid SPK dataOffset')
  encKey = bytes(mv[kStart:dataOffset])

  exp = constants.rsaExponent
  mod = constants.rsaModulus
  params = (exp, mod)
  if params != _RSA_KEY_CACHE_PARAMS:
   _RSA_KEY_CACHE.clear()
   _RSA_KEY_CACHE_PARAMS = params
  key = _RSA_KEY_CACHE.get(encKey)
  if key is None:
   m = pow(int.from_bytes(encKey, 'big'), exp, mod)
   key = b'\x00' if m == 0 else m.to_bytes((m.bit_length() + 7) // 8, 'big')
   if len(_RSA_KEY_CACHE) >= 64:
    _RSA_KEY_CACHE.pop(next(iter(_RSA_KEY_CACHE)))
   _RSA_KEY_CACHE[encKey] = key

  encLen = total - dataOffset
  if encLen == 0:
   return b''
  if encLen & 15:
   raise ValueError('Encrypted SPK payload must be 16-byte aligned')
  aes = AES.new(key, AES.MODE_ECB)
  encChunkSize = constants.blockSize + 16
  nChunks = (encLen + encChunkSize - 1) // encChunkSize
  out = bytearray(encLen - nChunks)
  outMv = memoryview(out)
  padBuf = bytearray(16)
  padMv = memoryview(padBuf)
  hasOut = True
  inPos = dataOffset
  outPos = 0
  try:
   while inPos < total:
    cEnd = inPos + encChunkSize
    if cEnd > total:
     cEnd = total
    tailPos = cEnd - 16
    bodyLen = tailPos - inPos
    if bodyLen:
     src = mv[inPos:tailPos]
     dst = outMv[outPos:outPos + bodyLen]
     if hasOut:
      try:
       aes.decrypt(src, output=dst)
      except TypeError:
       hasOut = False
     if not hasOut:
      try:
       dst[:] = aes.decrypt(src)
      except TypeError:
       dst[:] = aes.decrypt(bytes(src))
     outPos += bodyLen
    tailSrc = mv[tailPos:cEnd]
    if hasOut:
     try:
      aes.decrypt(tailSrc, output=padMv)
     except TypeError:
      hasOut = False
    if not hasOut:
     try:
      padMv[:] = aes.decrypt(tailSrc)
     except TypeError:
      padMv[:] = aes.decrypt(bytes(tailSrc))
    padLen = padBuf[15]
    if padLen < 1 or padLen > 16 or padBuf[16 - padLen:] != _PKCS7_PADS[padLen]:
     raise ValueError('Invalid PKCS#7 padding')
    keep = 16 - padLen
    if keep:
     outMv[outPos:outPos + keep] = padMv[:keep]
     outPos += keep
    inPos = cEnd
   return bytes(outMv[:outPos])
  finally:
   padMv.release()
   outMv.release()

 encryptedKey, encryptedData = parseContainer(data)
 key = decryptKey(encryptedKey)
 return decryptData(key, encryptedData)

def dump(data):
 """Builds an spk file containing the apk data specified"""
 encryptedKey = constants.sampleSpkKey
 key = decryptKey(encryptedKey)
 encryptedData = encryptData(key, data)
 return dumpContainer(encryptedKey, encryptedData)

def isSpk(data):
 return len(data) >= SpkHeader.size and SpkHeader.unpack(data).magic == spkHeaderMagic

def parseContainer(data):
 """Parses an spk file

 Returns:
  ('encrypted key', 'encrypted apk data')
 """
 header = SpkHeader.unpack(data)
 if header.magic != spkHeaderMagic:
  raise Exception('Wrong magic')
 keyHeaderOffset = SpkHeader.size + header.keyOffset
 keyHeader = SpkKeyHeader.unpack(data, keyHeaderOffset)
 keyOffset = keyHeaderOffset + SpkKeyHeader.size
 dataOffset = keyOffset + keyHeader.keySize
 return data[keyOffset:dataOffset], data[dataOffset:]

def dumpContainer(encryptedKey, encryptedData):
 """Builds an spk file from the encrypted key and data specified"""
 return SpkHeader.pack(magic=spkHeaderMagic, keyOffset=0) + SpkKeyHeader.pack(keySize=len(encryptedKey)) + encryptedKey + encryptedData

def decryptKey(encryptedKey):
 """Decrypts an RSA-encrypted key"""
 rsa = RSA.construct((constants.rsaModulus, constants.rsaExponent))
 try:
  return rsa.encrypt(encryptedKey, 0)[0]
 except NotImplementedError:
  # pycryptodome
  return long_to_bytes(rsa._encrypt(bytes_to_long(encryptedKey)))

def decryptData(key, encryptedData):
 """Decrypts the apk data using the specified AES key"""
 aes = AES.new(key, AES.MODE_ECB)
 return b''.join(util.unpad(aes.decrypt(c)) for c in util.chunk(encryptedData, constants.blockSize + constants.paddingSize))

def encryptData(key, data):
 """Encrypts the apk data using the specified AES key"""
 aes = AES.new(key, AES.MODE_ECB)
 return b''.join(aes.encrypt(util.pad(c, constants.paddingSize)) for c in util.chunk(data, constants.blockSize))
