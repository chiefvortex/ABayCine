"""A wrapper to use libusb. Default on linux, on Windows you have to install a generic driver for your camera"""

import usb.core
import usb.util

from . import *

from array import array as _byte_array
import ctypes.util
from weakref import WeakKeyDictionary, ref as _weakref

_BACKEND_CACHE = (None, None)
_PRIMARY_IFACE_CACHE = WeakKeyDictionary()

def _resolveBackend():
 global _BACKEND_CACHE
 findLib = ctypes.util.find_library
 cachedFindLib, cachedBackend = _BACKEND_CACHE
 if cachedBackend is not None and cachedFindLib is findLib:
  return cachedBackend
 backend = None
 try:
  import usb.backend.libusb1 as _libusb1
 except Exception:
  _libusb1 = None
 if _libusb1 is not None:
  try:
   backend = _libusb1.get_backend()
  except Exception:
   backend = None
  if backend is None:
   try:
    import libusb_package as _libusbPkg
   except Exception:
    _libusbPkg = None
   pkgFind = getattr(_libusbPkg, 'find_library', None) if _libusbPkg is not None else None
   if callable(pkgFind):
    try:
     backend = _libusb1.get_backend(find_library=pkgFind)
    except Exception:
     backend = None
 if backend is None:
  try:
   import usb.backend.libusb0 as _libusb0
   backend = _libusb0.get_backend()
  except Exception:
   backend = None
 _BACKEND_CACHE = (findLib, backend) if backend is not None else (None, None)
 return backend

def _cacheGetInterface(dev):
 try:
  cached = _PRIMARY_IFACE_CACHE.get(dev)
 except TypeError:
  return None
 return cached() if type(cached) is _weakref else cached

def _cachePutInterface(dev, iface):
 try:
  ref = _weakref(iface)
  setattr(dev, '_pmca_primary_iface', iface)
  _PRIMARY_IFACE_CACHE[dev] = ref
  return
 except (TypeError, AttributeError):
  pass
 try:
  _PRIMARY_IFACE_CACHE[dev] = iface
 except TypeError:
  pass

def _getPrimaryInterface(dev):
 cached = _cacheGetInterface(dev)
 if cached is not None:
  return cached
 if getattr(dev, 'bNumConfigurations', None) == 1:
  try:
   iface = dev[0][(0, 0)]
  except (TypeError, KeyError, IndexError):
   iface = next((iface for config in dev for iface in config), None)
  if iface is not None and (getattr(iface, 'bInterfaceNumber', 0), getattr(iface, 'bAlternateSetting', 0)) == (0, 0):
   _cachePutInterface(dev, iface)
  return iface
 return next((iface for config in dev for iface in config), None)

def _getEndpoints(dev):
 cached = _cacheGetInterface(dev)
 if cached is not None:
  return cached
 if getattr(dev, 'bNumConfigurations', None) == 1:
  try:
   iface = dev[0][(0, 0)]
  except (TypeError, KeyError, IndexError):
   iface = None
  if iface is not None:
   _cachePutInterface(dev, iface)
   return iface
 return dev.get_active_configuration()[(0, 0)]

class _UsbContext(BaseUsbContext):
 def __init__(self, name, classType, driverClass):
  super(_UsbContext, self).__init__('libusb-%s' % name, classType)
  self._driverClass = driverClass

 def listDevices(self, vendor):
  return _listDevices(vendor, self.classType)

 def openDevice(self, device):
  return self._driverClass(UsbBackend(device.handle))


class MscContext(_UsbContext):
 def __init__(self):
  super(MscContext, self).__init__('MSC', USB_CLASS_MSC, None)

 def openDevice(self, device):
  backend = UsbBackend(device.handle)
  interface = _getPrimaryInterface(device.handle)
  if interface.bInterfaceProtocol in (0, 1):
   return MscCbiDriver(backend)
  elif interface.bInterfaceProtocol == 0x50:
   return MscBbbDriver(backend)
  else:
   raise Exception('Invalid protocol')

class MtpContext(_UsbContext):
 def __init__(self):
  super(MtpContext, self).__init__('MTP', USB_CLASS_PTP, MtpDriver)

class VendorSpecificContext(_UsbContext):
 def __init__(self):
  super(VendorSpecificContext, self).__init__('vendor-specific', USB_CLASS_VENDOR_SPECIFIC, GenericUsbDriver)


def _listDevices(vendor, classType):
 """Lists all detected USB devices"""
 backend = _resolveBackend() if getattr(usb.core.find, '__module__', None) == 'usb.core' else None
 devs = usb.core.find(find_all=True, idVendor=vendor, backend=backend) if backend is not None else usb.core.find(find_all=True, idVendor=vendor)
 for dev in devs:
  interface = _getPrimaryInterface(dev)
  if interface and interface.bInterfaceClass == classType:
   yield UsbDeviceHandle(dev, dev.idVendor, dev.idProduct)


class UsbBackend(BaseUsbBackend):
 """Bulk reading and writing to USB devices"""

 def __init__(self, device):
  self.dev = device
  self.dev.default_timeout = 5000

 def __del__(self):
  usb.util.dispose_resources(self.dev)

 def getId(self):
  return self.dev.idVendor, self.dev.idProduct

 def getEndpoints(self):
  return _getEndpoints(self.dev)

 def reset(self):
  try:
   if self.dev.is_kernel_driver_active(0):
    self.dev.detach_kernel_driver(0)
  except NotImplementedError:
   pass

 def clearHalt(self, ep):
  self.dev.clear_halt(ep)

 def read(self, ep, length, timeout=None):
  try:
   return self.dev.read(ep, length, timeout).tobytes()
  except usb.core.USBError:
   raise GenericUsbException()

 def write(self, ep, data):
  if getattr(type(self.dev), '__module__', None) == 'usb.core' and isinstance(data, (bytes, bytearray, memoryview)):
   buf = _byte_array('B')
   try:
    buf.frombytes(data)
    data = buf
   except BufferError:
    buf.frombytes(data.tobytes())
    data = buf
   except TypeError:
    pass
  try:
   self.dev.write(ep, data)
  except usb.core.USBError:
   raise GenericUsbException()

 def classInterfaceRequestOut(self, request, value, index, data=b''):
  try:
   self.dev.ctrl_transfer(usb.util.CTRL_OUT | usb.util.CTRL_TYPE_CLASS | usb.util.CTRL_RECIPIENT_INTERFACE, request, value, index, data)
  except usb.core.USBError as e:
   raise GenericUsbException()

 def vendorRequestOut(self, request, value, index, data=b''):
  try:
   self.dev.ctrl_transfer(usb.util.CTRL_OUT | usb.util.CTRL_TYPE_VENDOR | usb.util.CTRL_RECIPIENT_OTHER, request, value, index, data)
  except usb.core.USBError as e:
   raise GenericUsbException()
