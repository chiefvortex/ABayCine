import abc
from collections import namedtuple

from .driver import *
from ..util import *

MscDeviceInfo = namedtuple('MscDeviceInfo', 'manufacturer, model')
MtpDeviceInfo = namedtuple('MtpDeviceInfo', 'manufacturer, model, serialNumber, operationsSupported, vendorExtension')

class MscException(Exception):
 pass

class UnknownMscException(MscException):
 pass

class MtpException(Exception):
 pass

class InvalidCommandException(Exception):
 pass


class UsbDevice(object):
 def __init__(self, driver):
  self.driver = driver
  self.reset()

 def reset(self):
  self.driver.reset()


class MscDevice(UsbDevice):
 """Manages communication with a USB mass storage device"""
 MSC_OC_INQUIRY = 0x12

 MSC_SENSE_InvalidCommandOperationCode = (0x5, 0x20, 0x0)

 def _checkResponse(self, sense):
  if sense != MSC_SENSE_OK:
   msg = 'Mass storage error: Sense 0x%x 0x%x 0x%x' % sense
   if sense == self.MSC_SENSE_InvalidCommandOperationCode:
    raise InvalidCommandException(msg)
   elif sense == MSC_SENSE_ERROR_UNKNOWN:
    raise UnknownMscException(msg)
   else:
    raise MscException(msg)

 def reset(self):
  super(MscDevice, self).reset()
  self.driver.sendCommand(6 * b'\0')

 def _sendInquiryCommand(self, size):
  response, data = self.driver.sendReadCommand(dump8(self.MSC_OC_INQUIRY) + 3*b'\0' + dump8(size) + b'\0', size)
  self._checkResponse(response)
  return data

 def getDeviceInfo(self):
  """SCSI Inquiry command"""
  l = 5 + parse8(self._sendInquiryCommand(5)[4:5])
  data = self._sendInquiryCommand(l)

  vendor = data[8:16].decode('latin1').rstrip(' \0')
  product = data[16:32].decode('latin1').rstrip(' \0')
  return MscDeviceInfo(vendor, product)


class MtpDevice(UsbDevice):
 """Manages communication with a PTP/MTP device. Inspired by libptp2"""
 PTP_OC_GetDeviceInfo = 0x1001
 PTP_OC_OpenSession = 0x1002
 PTP_OC_CloseSession = 0x1003
 PTP_RC_OK = 0x2001
 PTP_RC_SessionNotOpen = 0x2003
 PTP_RC_ParameterNotSupported = 0x2006
 PTP_RC_DeviceBusy = 0x2019
 PTP_RC_SessionAlreadyOpened = 0x201E

 def __init__(self, driver):
  super(MtpDevice, self).__init__(driver)
  self.openSession()

 def _checkResponse(self, code, acceptedCodes=[]):
  if code not in [self.PTP_RC_OK] + acceptedCodes:
   msg = 'MTP error 0x%x' % code
   if code == self.PTP_RC_ParameterNotSupported:
    raise InvalidCommandException(msg)
   else:
    raise MtpException(msg)

 def _parseString(self, data, offset):
  length = parse8(data[offset:offset+1])
  offset += 1
  end = offset + 2*length
  return end, data[offset:end].decode('utf16')[:-1]

 def _parseIntArray(self, data, offset):
  length = parse32le(data[offset:offset+4])
  offset += 4
  end = offset + 2*length
  return end, [parse16le(data[o:o+2]) for o in range(offset, end, 2)]

 def _parseDeviceInfo(self, data):
  offset = 8
  offset, vendorExtension = self._parseString(data, offset)
  offset += 2

  dataLen = len(data)
  nOps = self._UNPACK_U32LE(data, offset)[0]
  offset += 4
  if nOps:
   operationsSupported = set(self._unpack_from('<%dH' % nOps, data, offset))
   offset += nOps << 1
  else:
   operationsSupported = set()

  for _ in (0, 1, 2, 3):
   end = offset + 4 + (self._UNPACK_U32LE(data, offset)[0] << 1)
   if end > dataLen:
    raise self._struct_error('unpack_from requires a buffer of at least %d bytes' % end)
   offset = end

  utf16Decode = self._utf16_le_decode
  if offset < dataLen:
   end = offset + 1 + (data[offset] << 1)
   if end <= dataLen:
    if end == offset + 1 or (end == offset + 3 and not (data[offset + 1] or data[offset + 2])):
     manufacturer = ''
    elif not (data[end - 2] or data[end - 1]):
     manufacturer = utf16Decode(data[offset + 1:end - 2], 'strict', True)[0]
    else:
     manufacturer = utf16Decode(data[offset + 1:end], 'strict', True)[0][:-1]
    offset = end
   else:
    offset, manufacturer = self._parseString(data, offset)
  else:
   offset, manufacturer = self._parseString(data, offset)

  if offset < dataLen:
   end = offset + 1 + (data[offset] << 1)
   if end <= dataLen:
    if end == offset + 1 or (end == offset + 3 and not (data[offset + 1] or data[offset + 2])):
     model = ''
    elif not (data[end - 2] or data[end - 1]):
     model = utf16Decode(data[offset + 1:end - 2], 'strict', True)[0]
    else:
     model = utf16Decode(data[offset + 1:end], 'strict', True)[0][:-1]
    offset = end
   else:
    offset, model = self._parseString(data, offset)
  else:
   offset, model = self._parseString(data, offset)

  if offset < dataLen:
   end = offset + 1 + (data[offset] << 1)
   if end <= dataLen:
    offset = end
   else:
    offset, _ = self._parseString(data, offset)
  else:
   offset, _ = self._parseString(data, offset)

  if offset < dataLen:
   end = offset + 1 + (data[offset] << 1)
   if end <= dataLen:
    if end == offset + 1 or (end == offset + 3 and not (data[offset + 1] or data[offset + 2])):
     serial = ''
    elif not (data[end - 2] or data[end - 1]):
     serial = utf16Decode(data[offset + 1:end - 2], 'strict', True)[0]
    else:
     serial = utf16Decode(data[offset + 1:end], 'strict', True)[0][:-1]
   else:
    _, serial = self._parseString(data, offset)
  else:
   _, serial = self._parseString(data, offset)

  return MtpDeviceInfo(manufacturer, model, serial, operationsSupported, vendorExtension)
 _UNPACK_U32LE = staticmethod(__import__('struct').Struct('<I').unpack_from)
 _unpack_from = staticmethod(__import__('struct').unpack_from)
 _struct_error = __import__('struct').error
 _utf16_le_decode = staticmethod(__import__('codecs').utf_16_le_decode)

 def openSession(self, id=1):
  """Opens a new MTP session"""
  response = self.driver.sendCommand(self.PTP_OC_OpenSession, [id])
  self._checkResponse(response, [self.PTP_RC_SessionAlreadyOpened])

 def closeSession(self):
  """Closes the current session"""
  response = self.driver.sendCommand(self.PTP_OC_CloseSession, [])
  self._checkResponse(response, [self.PTP_RC_SessionNotOpen])

 def getDeviceInfo(self):
  """Gets and parses device information"""
  response, data = self.driver.sendReadCommand(self.PTP_OC_GetDeviceInfo, [])
  self._checkResponse(response)
  return self._parseDeviceInfo(data)
