import select
import signal
import threading

from ....util import *

UsbSequenceTransferHeader = Struct('UsbSequenceTransferHeader', [
 ('sequence', Struct.INT32),
])

_U32_STRUCT = struct.Struct('<I')
_U32x2_STRUCT = struct.Struct('<II')
_U32x3_STRUCT = struct.Struct('<III')
_U32x4_STRUCT = struct.Struct('<IIII')
_USB_DATA_PAYLOAD_SIZE = 0xfff8
_USB_DATA_MSG_SIZE = 4 + _USB_DATA_PAYLOAD_SIZE


class UsbSequenceTransfer(object):
 def __init__(self, dev, cmd):
  self._dev = dev
  self._cmd = cmd
  self._sequence = 0

 def send(self, data, bufferSize):
  d = self._dev.sendSonyExtCommand(self._cmd, UsbSequenceTransferHeader.pack(
   sequence = self._sequence
  ) + data, UsbSequenceTransferHeader.size + bufferSize)
  if UsbSequenceTransferHeader.unpack(d[:UsbSequenceTransferHeader.size]).sequence != self._sequence:
   raise Exception("Wrong sequence")
  self._sequence += 1
  return d[UsbSequenceTransferHeader.size:]

 def send_raw(self, frame, bufferSize):
  seq = self._sequence
  _U32_STRUCT.pack_into(frame, 0, seq)
  d = self._dev.sendSonyExtCommand(self._cmd, frame, 4 + bufferSize)
  if len(d) < 4 or _U32_STRUCT.unpack_from(d, 0)[0] != seq:
   raise Exception("Wrong sequence")
  self._sequence = seq + 1
  return d


USB_STATUS_EOF = 1
USB_STATUS_CANCEL = 1

UsbStatusMsg = Struct('UsbStatusMsg', [
 ('status', Struct.INT32),
])

UsbDataMsg = Struct('UsbDataMsg', [
 ('size', Struct.INT32),
 ('data', Struct.STR % 0xfff8),
])

UsbSocketHeader = Struct('UsbSocketHeader', [
 ('status', Struct.INT32),
 ('rxSize', Struct.INT32),
 ('txSize', Struct.INT32),
])

USB_SOCKET_BUFFER_SIZE = 0xfff4


def usb_transfer_socket(transfer, conn):
 interruptible = threading.current_thread() is threading.main_thread()
 closed = threading.Event()
 if not conn:
  closed.set()

 if interruptible:
  def sigHandler(sig, frame):
   if not closed.isSet():
    print("Aborting...")
    conn.close()
    closed.set()
  oldHandler = signal.signal(signal.SIGINT, sigHandler)

 rxBuf = b''
 txBuf = b''
 while True:
  ready = select.select([conn], [conn], [], 0) if not closed.isSet() else ([], [], [])

  # Write to socket
  if not closed.isSet() and rxBuf != b'' and ready[1]:
   try:
    n = conn.send(rxBuf)
    rxBuf = rxBuf[n:]
   except ConnectionError:
    conn.close()
    closed.set()
  if closed.isSet():
   rxBuf = b''

  # Read from socket
  if not closed.isSet() and txBuf == b'' and ready[0]:
   try:
    txBuf = conn.recv(USB_SOCKET_BUFFER_SIZE)
    if txBuf == b'':
     raise ConnectionError()
   except ConnectionError:
    conn.close()
    closed.set()

  # Send & receive headers
  masterHeader = UsbSocketHeader.tuple(
   USB_STATUS_EOF if closed.is_set() else 0,
   USB_SOCKET_BUFFER_SIZE if rxBuf == b'' else 0,
   len(txBuf),
  )
  slaveHeader = UsbSocketHeader.tuple._make(_U32x3_STRUCT.unpack_from(
   transfer.send(_U32x3_STRUCT.pack(*masterHeader), 12), 0
  ))

  # Calculate transfer size
  rxSize = min(masterHeader.rxSize, slaveHeader.txSize)
  txSize = min(masterHeader.txSize, slaveHeader.rxSize)

  # End condition
  if masterHeader.status == USB_STATUS_EOF and slaveHeader.status == USB_STATUS_EOF:
   break

  # Close socket if requested
  if not closed.isSet() and rxBuf == b'' and slaveHeader.status == USB_STATUS_EOF:
   conn.close()
   closed.set()

  # Send & receive data
  data = transfer.send(txBuf[:txSize], rxSize)
  txBuf = txBuf[txSize:]
  if rxSize > 0:
   rxBuf = data

 if interruptible:
  signal.signal(signal.SIGINT, oldHandler)


def usb_transfer_read(transfer, f, total=0, progress=None):
 interruptible = threading.current_thread() is threading.main_thread()
 abortFlag = threading.Event()

 if interruptible:
  def sigHandler(sig, frame):
   if not abortFlag.isSet():
    print("Aborting...")
    abortFlag.set()
  oldHandler = signal.signal(signal.SIGINT, sigHandler)

 written = 0
 useFast = type(transfer) is UsbSequenceTransfer and 'send' not in transfer.__dict__
 req = bytearray(8) if useFast else None
 pack32 = _U32_STRUCT.pack
 pack32Into = _U32_STRUCT.pack_into
 unpack32From = _U32_STRUCT.unpack_from
 sendFn = transfer.send_raw if useFast else transfer.send
 writeFn = f.write
 isAborted = abortFlag.is_set
 while True:
  statusCode = USB_STATUS_CANCEL if isAborted() else 0
  if useFast:
   pack32Into(req, 4, statusCode)
   raw = sendFn(req, _USB_DATA_MSG_SIZE)
   if len(raw) < 4 + _USB_DATA_MSG_SIZE:
    raise ValueError("Truncated UsbDataMsg")
   size = unpack32From(raw, 4)[0]
   if size > _USB_DATA_PAYLOAD_SIZE:
    raise ValueError("Invalid UsbDataMsg size")
   writeFn(memoryview(raw)[8:8 + size])
  else:
   raw = sendFn(pack32(statusCode), _USB_DATA_MSG_SIZE)
   if len(raw) < _USB_DATA_MSG_SIZE:
    raise ValueError("Truncated UsbDataMsg")
   size = unpack32From(raw, 0)[0]
   if size > _USB_DATA_PAYLOAD_SIZE:
    raise ValueError("Invalid UsbDataMsg size")
   writeFn(memoryview(raw)[4:4 + size])
  written += size
  if progress:
   progress(written, total)
  if size == 0 or statusCode == USB_STATUS_CANCEL:
   break

 if interruptible:
  signal.signal(signal.SIGINT, oldHandler)


def usb_transfer_write(transfer, f, total=0, progress=None):
 interruptible = threading.current_thread() is threading.main_thread()
 flag = threading.Event()

 if interruptible:
  def sigHandler(sig, frame):
   if not flag.isSet():
    print("Aborting...")
    flag.set()
  oldHandler = signal.signal(signal.SIGINT, sigHandler)

 written = 0
 useFast = type(transfer) is UsbSequenceTransfer and 'send' not in transfer.__dict__
 readinto = getattr(f, 'readinto', None)
 readFn = f.read if readinto is None else None
 pack32Into = _U32_STRUCT.pack_into
 unpack32From = _U32_STRUCT.unpack_from
 sendFn = transfer.send_raw if useFast else transfer.send
 isAborted = flag.is_set
 buf = bytearray(4 + _USB_DATA_MSG_SIZE)
 mv = memoryview(buf)
 payloadMv = mv[8:]
 dirty = 0
 try:
  while True:
   if isAborted():
    n = 0
   elif readinto is not None:
    n = readinto(payloadMv) or 0
   else:
    data = readFn(_USB_DATA_PAYLOAD_SIZE)
    n = len(data)
    if n:
     payloadMv[:n] = data
   if n < dirty:
    payloadMv[n:dirty] = b'\0' * (dirty - n)
   dirty = n
   pack32Into(buf, 4, n)
   if useFast:
    resp = sendFn(buf, 4)
    respStatus = unpack32From(resp, 4)[0]
   else:
    resp = sendFn(bytes(mv[4:]), 4)
    respStatus = unpack32From(resp, 0)[0]
   written += n
   if progress:
    progress(written, total)
   if n == 0 or respStatus == USB_STATUS_CANCEL:
    break
 finally:
  payloadMv.release()
  mv.release()

 if interruptible:
  signal.signal(signal.SIGINT, oldHandler)
