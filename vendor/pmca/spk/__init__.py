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

def parse(data):
 """Parses an spk file

 Returns:
  The contained apk data
 """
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
 mv = memoryview(data)
 if mv.itemsize != 1 or mv.ndim != 1:
  mv = mv.cast('B')
 total = len(mv)
 if not total:
  mv.release()
  return b''
 blockSize = constants.blockSize
 padSize = constants.paddingSize
 if blockSize <= 0 or padSize <= 0 or blockSize % padSize != 0:
  res = b''.join(aes.encrypt(util.pad(bytes(mv[i:i + blockSize]), padSize)) for i in range(0, total, blockSize))
  mv.release()
  return res
 fullChunks, tailLen = divmod(total, blockSize)
 outChunkSize = blockSize + padSize
 rem = tailLen % padSize
 alignedTail = tailLen - rem
 outSize = fullChunks * outChunkSize + (alignedTail + padSize if tailLen else 0)
 out = bytearray(outSize)
 outMv = memoryview(out)
 hasOutput = True
 fullPadEnc = None
 if fullChunks > 0 or rem == 0:
  fullPadPlain = bytes((padSize,)) * padSize
  try:
   aes.encrypt(fullPadPlain, output=outMv[:padSize])
   fullPadEnc = bytes(outMv[:padSize])
  except TypeError:
   hasOutput = False
   fullPadEnc = aes.encrypt(fullPadPlain)
 inOff = 0
 outOff = 0
 for _ in range(fullChunks):
  if hasOutput:
   aes.encrypt(mv[inOff:inOff + blockSize], output=outMv[outOff:outOff + blockSize])
  else:
   try:
    outMv[outOff:outOff + blockSize] = aes.encrypt(mv[inOff:inOff + blockSize])
   except TypeError:
    outMv[outOff:outOff + blockSize] = aes.encrypt(bytes(mv[inOff:inOff + blockSize]))
  outMv[outOff + blockSize:outOff + outChunkSize] = fullPadEnc
  inOff += blockSize
  outOff += outChunkSize
 if tailLen:
  if alignedTail:
   if hasOutput:
    try:
     aes.encrypt(mv[inOff:inOff + alignedTail], output=outMv[outOff:outOff + alignedTail])
    except TypeError:
     hasOutput = False
   if not hasOutput:
    try:
     outMv[outOff:outOff + alignedTail] = aes.encrypt(mv[inOff:inOff + alignedTail])
    except TypeError:
     outMv[outOff:outOff + alignedTail] = aes.encrypt(bytes(mv[inOff:inOff + alignedTail]))
   inOff += alignedTail
   outOff += alignedTail
  if rem == 0:
   outMv[outOff:outOff + padSize] = fullPadEnc
  else:
   padLen = padSize - rem
   lastBlock = bytes(mv[inOff:inOff + rem]) + bytes((padLen,)) * padLen
   if hasOutput:
    try:
     aes.encrypt(lastBlock, output=outMv[outOff:outOff + padSize])
    except TypeError:
     hasOutput = False
   if not hasOutput:
    outMv[outOff:outOff + padSize] = aes.encrypt(lastBlock)
 outMv.release()
 mv.release()
 return bytes(out)
