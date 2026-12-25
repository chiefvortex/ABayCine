from ..backup import *

_HEX_ASCII_TABLE = bytes.maketrans(
 bytes(range(256)),
 bytes(c if 0x21 <= c <= 0x7e else 0x2e for c in range(256)),
)

def printHexDump(data, n=16, indent=0):
 if not isinstance(data, (bytes, bytearray)):
  data = bytes(data)
 prefix = '%*s' % (indent, '')
 width = n * 3
 for i in range(0, len(data), n):
  chunk = data[i:i+n]
  hex = chunk.hex(' ')
  text = chunk.translate(_HEX_ASCII_TABLE).decode('ascii')
  print('%s%-*s %s' % (prefix, width, hex, text))

def printBackupCommand(file):
 """Prints all properties in a Backup.bin file"""
 for id, property in BackupFile(file).listProperties():
  print('id=0x%08x, size=0x%04x, attr=0x%02x:' % (id, len(property.data), property.attr))
  printHexDump(property.data, indent=2)
  if property.resetData and property.resetData != property.data:
   print('reset data:')
   printHexDump(property.resetData, indent=2)
  print('')
