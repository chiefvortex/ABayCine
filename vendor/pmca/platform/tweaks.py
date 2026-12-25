import abc

from .backend import *
from .backup import *
from ..util import *

class BaseTweak(abc.ABC):
 def available(self):
  try:
   self.enabled()
   return True
  except:
   return False

 @abc.abstractmethod
 def enabled(self):
  pass

 @abc.abstractmethod
 def setEnabled(self, enabled):
  pass

 def strValue(self):
  return 'Enabled' if self.enabled() else 'Disabled'


class BackupTweak(BaseTweak):
 def __init__(self, backup, name, checkValue):
  self._backup = backup
  self._name = name
  self._checkValue = checkValue

 def read(self):
  return self._backup.readProp(self._name)

 def available(self):
  try:
   data = self.read()
   if self._checkValue:
    return data == self.onValue() or data == self.offValue()
   return True
  except:
   return False

 def enabled(self):
  return self.read() == self.onValue()

 def setEnabled(self, enabled):
  self._backup.writeProp(self._name, self.onValue() if enabled else self.offValue())

 @abc.abstractmethod
 def offValue(self):
  pass

 @abc.abstractmethod
 def onValue(self):
  pass


class BooleanBackupTweak(BackupTweak):
 _OFF_VALUE = b'\x00'
 _ON_VALUE = b'\x01'

 def __init__(self, backend, name):
  super(BooleanBackupTweak, self).__init__(backend, name, True)

 def offValue(self):
  return self._OFF_VALUE

 def onValue(self):
  return self._ON_VALUE


class RecLimitTweak(BackupTweak):
 _OFF_BYTES = b'\x00\x1d\x32' # 29m50s
 _ON_BYTES = b'\x0d\x01\x00' # 13h01m00s

 def __init__(self, backend):
  super(RecLimitTweak, self).__init__(backend, 'recLimit', False)

 def offValue(self):
  return bytearray(self._OFF_BYTES)

 def onValue(self):
  return bytearray(self._ON_BYTES)

 def enabled(self):
  if type(self) is RecLimitTweak:
   return self.read() == self._ON_BYTES
  return super(RecLimitTweak, self).enabled()

 def strValue(self):
  hours, minutes, seconds = self.read()
  return '%dh %02dm %02ds' % (hours, minutes, seconds)


class RecLimit4kTweak(BackupTweak):
 _OFF_VALUE = dump16le(5 * 60) # 5m00s
 _ON_VALUE = dump16le(0x7fff) # 9h06m07s

 def __init__(self, backend):
  super(RecLimit4kTweak, self).__init__(backend, 'recLimit4k', False)

 def offValue(self):
  return self._OFF_VALUE

 def onValue(self):
  return self._ON_VALUE

 def strValue(self):
  limit = parse16le(self.read())
  minutes, seconds = divmod(limit, 60)
  hours, minutes = divmod(minutes, 60)
  return '%dh %02dm %02ds' % (hours, minutes, seconds)


class LanguageTweak(BackupTweak):
 BACKUP_LANG_ENABLED = 1
 BACKUP_LANG_DISABLED = 2

 def __init__(self, backend):
  super(LanguageTweak, self).__init__(backend, 'language', False)
  self._onLangs = None
  self._offRegion = None
  self._offLangs = None

 def available(self):
  try:
   val = self.read()
   valid = (self.BACKUP_LANG_ENABLED, self.BACKUP_LANG_DISABLED)
   for v in val:
    if v not in valid:
     return False
   self._getOffBytes()
   return True
  except:
   return False

 def _getLangs(self, region):
  en = self.BACKUP_LANG_ENABLED
  dis = self.BACKUP_LANG_DISABLED
  return bytearray([en if l else dis for l in self._backup.getDefaultLanguages(region)])

 def _getOffBytes(self):
  region = self._backup.getRegion()
  if region != self._offRegion or self._offLangs is None:
   self._offLangs = bytes(self._getLangs(region[region.index('_') + 1:]))
   self._offRegion = region
  return self._offLangs

 def _getOnBytes(self):
  if self._onLangs is None:
   self._onLangs = bytes(self._getLangs('ALLLANG'))
  return self._onLangs

 def offValue(self):
  return bytearray(self._getOffBytes())

 def onValue(self):
  return bytearray(self._getOnBytes())

 def enabled(self):
  if type(self) is LanguageTweak:
   return self.read() == self._getOnBytes()
  return super(LanguageTweak, self).enabled()

 def strValue(self):
  val = self.read()
  count = val.count(self.BACKUP_LANG_ENABLED) if hasattr(val, 'count') else bytearray(val).count(self.BACKUP_LANG_ENABLED)
  return '%d / %d languages activated' % (count, len(val))


class TweakInterface:
 def __init__(self, backend):
  self.backend = backend
  self._tweaks = OrderedDict()

  try:
   self.backupPatch = BackupPatchDataInterface(self.backend)
  except:
   self.backupPatch = None
   return

  backup = BackupInterface(self.backupPatch)
  self.addTweak('recLimit', 'Disable video recording limit', RecLimitTweak(backup))
  self.addTweak('recLimit4k', 'Disable 4K video recording limit', RecLimit4kTweak(backup))
  self.addTweak('language', 'Unlock all languages', LanguageTweak(backup))
  self.addTweak('palNtscSelector', 'Enable PAL / NTSC selector & warning', BooleanBackupTweak(backup, 'palNtscSelector'))
  self.addTweak('usbAppInstaller', 'Enable USB app installer', BooleanBackupTweak(backup, 'usbAppInstaller'))

 def addTweak(self, name, desc, tweak):
  self._tweaks[name] = (desc, tweak)

 def available(self, name):
  return self._tweaks[name][1].available()

 def enabled(self, name):
  return self._tweaks[name][1].enabled()

 def setEnabled(self, name, enabled):
  self._tweaks[name][1].setEnabled(enabled)

 def strValue(self, name):
  return self._tweaks[name][1].strValue()

 def getTweaks(self):
  for name, (desc, tweak) in self._tweaks.items():
   if tweak.available():
    yield name, desc, tweak.enabled(), tweak.strValue()

 def apply(self):
  if self.backupPatch:
   patch = BackupPatchDataInterface(self.backend)
   patch.setPatch(self.backupPatch.getPatch())
   patch.setProtection(True)
   patch.apply()
