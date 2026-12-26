import io
import time

from .transfer import *
from .. import *
from ....usb import *
from ....util import *

class UsbPlatformBackend(ShellPlatformBackend, FilePlatformBackend, MemoryPlatformBackend, BootloaderPlatformBackend, AndroidPlatformBackend, BackupPlatformBackend):
 USB_FEATURE_SHELL = 0x23
 USB_RESULT_ERROR = -1
 USB_RESULT_ERROR_PROTECTION = -2

 UsbShellRequest = Struct('UsbShellRequest', [
  ('cmd', Struct.STR % 4),
  ('data', Struct.STR % 0xfff8),
 ])

 UsbShellResponse = Struct('UsbShellResponse', [
  ('result', Struct.INT32),
 ])

 UsbMemoryReadRequest = Struct('UsbMemoryReadRequest', [
  ('offset', Struct.INT32),
  ('size', Struct.INT32),
 ])

 UsbBackupReadRequest = Struct('UsbBackupReadRequest', [
  ('id', Struct.INT32),
 ])

 UsbBackupWriteRequest = Struct('UsbBackupWriteRequest', [
  ('id', Struct.INT32),
  ('size', Struct.INT32),
  ('data', Struct.STR % 0xfff4),
 ])

 UsbBackupDataRequest = Struct('UsbBackupDataRequest', [
  ('size', Struct.INT32),
 ])

 UsbBackupProtectionRequest = Struct('UsbBackupProtectionRequest', [
  ('enable', Struct.INT32),
 ])

 UsbAndroidUnmountRequest = Struct('UsbAndroidUnmountRequest', [
  ('commitBackup', Struct.INT32),
 ])

 def __init__(self, dev):
  self.transfer = UsbSequenceTransfer(dev, self.USB_FEATURE_SHELL)
  self._initFastFrame()

 def _req(self, cmd, data=b'', errorStrings={}):
  if type(self.transfer) is UsbSequenceTransfer and 'send' not in self.transfer.__dict__:
   return self._fastReq(cmd, data, errorStrings)
  r = self.UsbShellResponse.unpack(self.transfer.send(self.UsbShellRequest.pack(
   cmd = cmd,
   data = data.ljust(0xfff8, b'\0'),
  ), self.UsbShellResponse.size))
  if r.result & 0x80000000:
   raise Exception(errorStrings.get(r.result - 0x100000000, 'Unknown error'))
  return r.result

 def start(self):
  for i in range(10):
   try:
    self._req(b'TEST')
    break
   except (InvalidCommandException, UnknownMscException):
    pass
   time.sleep(.5)
  else:
   raise Exception('Shell not connected')

 def interactiveShell(self, conn):
  self._req(b'SHEL')
  usb_transfer_socket(self.transfer, conn)

 def writeFile(self, path, f):
  self._req(b'PUSH', path.encode('latin1'))
  usb_transfer_write(self.transfer, f)

 def readFile(self, path, f, sizeCb=None):
  size = self._req(b'PULL', path.encode('latin1'))
  if sizeCb:
   sizeCb(size)
  usb_transfer_read(self.transfer, f)

 def readMemory(self, offset, size, f):
  self._req(b'RMEM', self.UsbMemoryReadRequest.pack(offset=offset, size=size))
  usb_transfer_read(self.transfer, f)

 def readBootloader(self):
  for i in range(self._req(b'BLDR')):
   f = io.BytesIO()
   usb_transfer_read(self.transfer, f)
   yield f.getvalue()

 def readBackup(self, id):
  size = self._req(b'BKRD', self.UsbBackupReadRequest.pack(id=id))
  return self.transfer.send(b'', size)

 _U32 = struct.Struct('<I')
 _REQ_HDR = struct.Struct('<I4s')
 _BKWR_HDR = struct.Struct('<I4sII')
 _ZERO_MV = memoryview(bytes(0xfff8))
 _BKWR_ERRORS = {USB_RESULT_ERROR_PROTECTION: 'Protection enabled'}

 def _initFastFrame(self):
  buf = bytearray(0x10000)
  mv = memoryview(buf)
  self._fastFrame = buf
  self._fastPayload = mv[8:]
  self._fastDirty = 0

 def _sendFastFrame(self, tr, seq, errorStrings):
  d = tr._dev.sendSonyExtCommand(tr._cmd, self._fastFrame, 8)
  if len(d) < 4 or self._U32.unpack_from(d, 0)[0] != seq:
   raise Exception('Wrong sequence')
  tr._sequence = (seq + 1) & 0xFFFFFFFF
  if len(d) < 8:
   raise ValueError('Truncated UsbShellResponse')
  res = self._U32.unpack_from(d, 4)[0]
  if res & 0x80000000:
   raise Exception(errorStrings.get(res - 0x100000000, 'Unknown error'))
  return res

 def _fastReq(self, cmd, data=b'', errorStrings={}):
  if getattr(self, '_fastFrame', None) is None:
   self._initFastFrame()
  if not isinstance(cmd, bytes):
   if not isinstance(cmd, (bytearray, memoryview)):
    raise TypeError('cmd must be bytes-like')
   cmd = bytes(cmd)
  if len(cmd) > 4:
   raise ValueError('Invalid USB shell command length: %d' % len(cmd))
  payload = self._fastPayload
  if isinstance(data, (bytes, bytearray)):
   n = len(data)
   if n > 0xfff8:
    raise ValueError('USB shell payload exceeds 0xfff8 bytes: %d' % n)
   if n:
    payload[:n] = data
  else:
   mv = data if isinstance(data, memoryview) else memoryview(data)
   if mv.format != 'B' or mv.ndim != 1:
    mv = mv.cast('B')
   n = len(mv)
   if n > 0xfff8:
    raise ValueError('USB shell payload exceeds 0xfff8 bytes: %d' % n)
   if n:
    payload[:n] = mv
  dirty = self._fastDirty
  if n < dirty:
   payload[n:dirty] = self._ZERO_MV[:dirty - n]
  self._fastDirty = n
  tr = self.transfer
  seq = tr._sequence & 0xFFFFFFFF
  self._REQ_HDR.pack_into(self._fastFrame, 0, seq, cmd)
  return self._sendFastFrame(tr, seq, errorStrings)

 def writeBackup(self, id, data):
  if isinstance(data, (bytes, bytearray)):
   raw = data
   n = len(raw)
  else:
   raw = data if isinstance(data, memoryview) else memoryview(data)
   if raw.format != 'B' or raw.ndim != 1:
    raw = raw.cast('B')
   n = len(raw)
  if n > 0xfff0:
   raise ValueError('USB backup payload exceeds 0xfff0 bytes: %d' % n)
  errs = self._BKWR_ERRORS if self.USB_RESULT_ERROR_PROTECTION == -2 else {self.USB_RESULT_ERROR_PROTECTION: 'Protection enabled'}
  if type(self.transfer) is UsbSequenceTransfer and 'send' not in self.transfer.__dict__:
   if getattr(self, '_fastFrame', None) is None:
    self._initFastFrame()
   tr = self.transfer
   seq = tr._sequence & 0xFFFFFFFF
   self._BKWR_HDR.pack_into(self._fastFrame, 0, seq, b'BKWR', id, n)
   payload = self._fastPayload
   if n:
    payload[8:8 + n] = raw
   used = 8 + n
   dirty = self._fastDirty
   if used < dirty:
    payload[used:dirty] = self._ZERO_MV[:dirty - used]
   self._fastDirty = used
   self._sendFastFrame(tr, seq, errs)
   return
  if isinstance(raw, memoryview):
   raw = raw.tobytes()
  self._req(b'BKWR', self.UsbBackupWriteRequest.pack(id=id, size=n, data=raw.ljust(0xfff4, b'\0')), errs)

 def syncBackup(self):
  self._req(b'BKSY')

 def getBackupStatus(self):
  size = self._req(b'BKST')
  return self.transfer.send(b'', size)

 def getBackupData(self):
  self._req(b'BKDA')
  f = io.BytesIO()
  usb_transfer_read(self.transfer, f)
  return f.getvalue()

 def setBackupData(self, data):
  self._req(b'BKDW', self.UsbBackupDataRequest.pack(size=len(data)))
  usb_transfer_write(self.transfer, io.BytesIO(data))

 def setBackupProtection(self, enable):
  self._req(b'BKPR', self.UsbBackupProtectionRequest.pack(enable=enable))

 def mountAndroidData(self):
  size = self._req(b'AMNT')
  return self.transfer.send(b'', size).decode('latin1')

 def unmountAndroidData(self, commitBackup):
  self._req(b'AUMT', self.UsbAndroidUnmountRequest.pack(commitBackup=commitBackup))

 def stop(self):
  self._req(b'EXIT')
