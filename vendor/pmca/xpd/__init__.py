"""Methods for reading and writing xpd files"""

from configparser import ConfigParser
import hashlib
import hmac
from io import StringIO

from . import constants

def parse(data):
 """Parses an xpd file

 Returns:
  A dict containing the properties
 """
 config = ConfigParser()
 config.optionxform = str
 config.read_file(StringIO(data.decode('latin1')))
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
 return hmac.new(constants.cicKey, data, hashlib.sha256).hexdigest()
