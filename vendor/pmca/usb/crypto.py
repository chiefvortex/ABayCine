# Source: https://github.com/ajalt/python-sha1
import struct

def _left_rotate(n, b):
 return ((n << b) | (n >> (32 - b))) & 0xffffffff

def sha1(message, length=-1):
 if length < 0:
  length = len(message)
 h0 = 0x67452301
 h1 = 0xEFCDAB89
 h2 = 0x98BADCFE
 h3 = 0x10325476
 h4 = 0xC3D2E1F0
 message += b'\x80'
 if type(message) is not bytes:
  message = bytes(message)
 padded = message + (b'\x00' * ((56 - len(message) % 64) % 64)) + _S_U64_BE.pack(length * 8)
 return _compress_blocks(padded)


import ctypes
import ctypes.util
import hashlib
import os
import sys

_S_U64_BE = struct.Struct('>Q')
_S_BLOCK_16I = struct.Struct('>16I')
_S_CTX_5I = struct.Struct('<5I')
_S_DIGEST_5I = struct.Struct('>5I')

_SELFTEST_MSG = b'A' * 64
_SELFTEST_PADDED = _SELFTEST_MSG + b'\x80' + (b'\x00' * 55) + _S_U64_BE.pack((len(_SELFTEST_MSG) & 0x1f) * 8)
_SELFTEST_DIGEST = b'\x04\xdc\x65\x01\x39\x0b\x6d\x77\x01\x7d\xc2\xb2\x8f\x31\xaa\x7a\xf0\xf9\x79\x30'


def _compress_py(padded):
 h0 = 0x67452301
 h1 = 0xEFCDAB89
 h2 = 0x98BADCFE
 h3 = 0x10325476
 h4 = 0xC3D2E1F0
 unpack16 = _S_BLOCK_16I.unpack_from
 w = [0] * 80
 for off in range(0, len(padded), 64):
  w[0:16] = unpack16(padded, off)
  for j in range(16, 80):
   v = w[j - 3] ^ w[j - 8] ^ w[j - 14] ^ w[j - 16]
   w[j] = ((v << 1) | (v >> 31)) & 0xffffffff
  a, b, c, d, e = h0, h1, h2, h3, h4
  for j in range(20):
   t = (((a << 5) | (a >> 27)) + (d ^ (b & (c ^ d))) + e + 0x5A827999 + w[j]) & 0xffffffff
   a, b, c, d, e = t, a, ((b << 30) | (b >> 2)) & 0xffffffff, c, d
  for j in range(20, 40):
   t = (((a << 5) | (a >> 27)) + (b ^ c ^ d) + e + 0x6ED9EBA1 + w[j]) & 0xffffffff
   a, b, c, d, e = t, a, ((b << 30) | (b >> 2)) & 0xffffffff, c, d
  for j in range(40, 60):
   t = (((a << 5) | (a >> 27)) + ((b & c) | (b & d) | (c & d)) + e + 0x8F1BBCDC + w[j]) & 0xffffffff
   a, b, c, d, e = t, a, ((b << 30) | (b >> 2)) & 0xffffffff, c, d
  for j in range(60, 80):
   t = (((a << 5) | (a >> 27)) + (b ^ c ^ d) + e + 0xCA62C1D6 + w[j]) & 0xffffffff
   a, b, c, d, e = t, a, ((b << 30) | (b >> 2)) & 0xffffffff, c, d
  h0 = (h0 + a) & 0xffffffff
  h1 = (h1 + b) & 0xffffffff
  h2 = (h2 + c) & 0xffffffff
  h3 = (h3 + d) & 0xffffffff
  h4 = (h4 + e) & 0xffffffff
 return _S_DIGEST_5I.pack(h0, h1, h2, h3, h4)


def _default_c_candidates():
 cands = []
 if sys.platform == 'darwin':
  cands.append(('/usr/lib/libSystem.B.dylib', 'CC_SHA1_Init', 'CC_SHA1_Update', ctypes.c_uint32))
  cands.append((None, 'CC_SHA1_Init', 'CC_SHA1_Update', ctypes.c_uint32))
 if sys.platform == 'win32':
  dll_names = (
   'libcrypto-3-x64.dll',
   'libcrypto-3.dll',
   'libcrypto-3-arm64.dll',
   'libcrypto-1_1-x64.dll',
   'libcrypto-1_1.dll',
   'libeay32.dll',
  )
  try:
   import _hashlib
   dll_dir = os.path.dirname(_hashlib.__file__)
  except Exception:
   dll_dir = ''
  if dll_dir:
   for name in dll_names:
    full = os.path.join(dll_dir, name)
    if os.path.isfile(full):
     cands.append((full, 'SHA1_Init', 'SHA1_Update', ctypes.c_size_t))
  for name in dll_names:
   cands.append((name, 'SHA1_Init', 'SHA1_Update', ctypes.c_size_t))
 else:
  for name in (None, 'libcrypto.so.3', 'libcrypto.so.1.1', 'libcrypto.so.1.0.0', 'libcrypto.so'):
   cands.append((name, 'SHA1_Init', 'SHA1_Update', ctypes.c_size_t))
 return cands


def _make_c_compressor(init_fn, update_fn):
 create_buf = ctypes.create_string_buffer
 unpack_ctx = _S_CTX_5I.unpack_from
 pack_digest = _S_DIGEST_5I.pack

 def _compress_c(padded):
  ctx = create_buf(128)
  if init_fn(ctx) != 1:
   return _compress_py(padded)
  n = len(padded)
  if n <= 0x40000000:
   if update_fn(ctx, padded, n) != 1:
    return _compress_py(padded)
  else:
   for off in range(0, n, 0x40000000):
    chunk = padded[off:off + 0x40000000]
    if update_fn(ctx, chunk, len(chunk)) != 1:
     return _compress_py(padded)
  return pack_digest(*unpack_ctx(ctx, 0))

 return _compress_c


def _select_compressor(candidates=None, loader=ctypes.CDLL):
 use_find_fallback = candidates is None
 items = list(_default_c_candidates() if candidates is None else candidates)
 idx = 0
 while idx < len(items):
  lib_name, init_sym, update_sym, len_ctype = items[idx]
  idx += 1
  try:
   lib = loader(lib_name)
   init_fn = getattr(lib, init_sym)
   update_fn = getattr(lib, update_sym)
   init_fn.argtypes = [ctypes.c_void_p]
   init_fn.restype = ctypes.c_int
   update_fn.argtypes = [ctypes.c_void_p, ctypes.c_char_p, len_ctype]
   update_fn.restype = ctypes.c_int
   comp = _make_c_compressor(init_fn, update_fn)
   if comp(_SELFTEST_PADDED) == _SELFTEST_DIGEST:
    return comp, True
  except Exception:
   pass
  if idx == len(items) and use_find_fallback:
   use_find_fallback = False
   try:
    found = ctypes.util.find_library('crypto')
   except Exception:
    found = None
   if found:
    items.append((found, 'SHA1_Init', 'SHA1_Update', ctypes.c_size_t))
 return _compress_py, False


def sha1_faulty(message):
 # The sha1 implementation in Sony's senser component has a small bug which is replicated here.
 if len(message) < 32:
  return hashlib.sha1(message).digest()
 if type(message) is not bytes:
  message = bytes(message)
 return sha1(message, len(message) & 0x1f)


_compress_blocks, _USING_C_SHA1 = _select_compressor()
if _USING_C_SHA1 and sha1_faulty(_SELFTEST_MSG) != _SELFTEST_DIGEST:
 _compress_blocks = _compress_py
 _USING_C_SHA1 = False
