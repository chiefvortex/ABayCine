"""Methods for reading and writing xpd files"""

try:
 from Cryptodome.Hash import HMAC, SHA256
except ImportError:
 from Crypto.Hash import HMAC, SHA256

from configparser import ConfigParser
from io import StringIO

from . import constants

def parse(data):
 """Parses an xpd file

 Returns:
  A dict containing the properties
 """
 text = data.decode('latin1')
 if '%' not in text:
  lines = text.splitlines()
  if not text or len(lines) == text.count('\n') + (not text.endswith('\n')):
   header = '[' + constants.sectionName + ']'
   inSection = False
   items = {}
   for line in lines:
    if not line:
     continue
    c0 = line[0]
    if c0.isspace():
     inSection = False
     break
    if c0 == ';' or c0 == '#':
     continue
    if not inSection:
     if line.rstrip() == header:
      inSection = True
      continue
     break
    if c0 == '[' or '=' not in line:
     inSection = False
     break
    k, _, v = line.partition('=')
    k = k.rstrip()
    if not k or ':' in k or k in items:
     inSection = False
     break
    items[k] = v.strip()
   if inSection:
    return items
 config = ConfigParser()
 config.optionxform = str
 config.read_file(StringIO(text))
 return dict(config.items(constants.sectionName))

def dump(items):
 """Builds an xpd file"""
 config = ConfigParser()
 config.optionxform = str
 config.add_section(constants.sectionName)
 for k, v in items.items():
  config.set(constants.sectionName, k, v)
 f = StringIO()
 config.write(f)
 return f.getvalue().encode('latin1')

def calculateChecksum(data):
 """The function used to calculate CIC checksums for xpd files"""
 return HMAC.new(constants.cicKey, data, SHA256).hexdigest()
