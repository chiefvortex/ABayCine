import select

from . import *

class SenserPlatformBackend(ShellPlatformBackend, FilePlatformBackend, MemoryPlatformBackend, BackupPlatformBackend):
 def __init__(self, dev):
  self.dev = dev

 def start(self):
  self.dev.readHasp()

 def interactiveShell(self, conn):
  self.dev.setTerminalEnable(False)
  self.dev.setTerminalEnable(True)
  print('Terminal activated. Press <CTRL+C> to exit.')
  self.transferSenserTerminal(conn)
  self.dev.setTerminalEnable(False)

 def writeFile(self, path, f):
  self.dev.writeFile(path, f.read())

 def readFile(self, path, f, sizeCb=None):
  self.dev.readFile(path, f)

 def readMemory(self, offset, size, f):
  self.dev.readMemory(offset, size, f)

 def readBackup(self, id):
  return self.dev.readBackup(id)

 def writeBackup(self, id, data):
  self.dev.writeBackup(id, data)

 def syncBackup(self):
  self.dev.saveBackup(0)

 def getBackupStatus(self):
  return self.dev.getBackupPresetDataStatus()

 def getBackupData(self):
  return self.dev.getBackupPresetData(True)

 def setBackupData(self, data):
  self.dev.setBackupPresetData(2, data)

 def setBackupProtection(self, enable):
  self.dev.setBackupId1(enable)

 def transferSenserTerminal(self, conn):
  if not conn:
   return

  try:
   eof = False
   while not eof:
    ready = select.select([conn], [conn], [], 0)

    if ready[0]:
     for _ in range(16):
      d = conn.recv(4096)
      if d == b'':
       eof = True
       break
      self.dev.dev.writeTerminal(d)
      if not select.select([conn], [], [], 0)[0]:
       break
     if eof:
      break

    if ready[1]:
     d = self.dev.dev.readTerminal()
     if d:
      conn.sendall(d)

  except (ConnectionError, KeyboardInterrupt):
   pass
  conn.close()
