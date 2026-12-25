import re

_WS_PLUS_RE = re.compile(r'\s+')
_WS_CHAR_RE = re.compile(r'\s')
_SINGLE_QUOTED_RE = re.compile(r"'(([^'\\]|\\.)*)'")
_DOUBLE_QUOTED_RE = re.compile(r'"(([^"\\]|\\.)*)"')
_UNQUOTED_RE = re.compile(r'([^\s"\'\\]|\\[^\s])*(\\(?=(\s|$)))?')
_UNESCAPE_RE = re.compile(r'\\([\\"\'])')


class ArgParser:
 def __init__(self, str):
  self.str = str
  self.pos = 0
  self._consumeWhitespace()

 def _match(self, r):
  if isinstance(r, str):
   r = re.compile(r)
  return r.match(self.str, self.pos)

 def _consume(self, r):
  m = self._match(r)
  if m:
   self.pos = m.end()
   return m

 def _consumeWhitespace(self):
  m = _WS_PLUS_RE.match(self.str, self.pos)
  if m:
   self.pos = m.end()
   return m.group(0)

 def _consumeEscaped(self, char):
  if char == "'":
   r = _SINGLE_QUOTED_RE
  elif char == '"':
   r = _DOUBLE_QUOTED_RE
  else:
   r = re.compile('%c(([^%c\\\\]|\\\\.)*)%c' % (3 * (char,)))
  m = r.match(self.str, self.pos)
  if m:
   self.pos = m.end()
   return m.group(1)

 def _consumeSingleQuoted(self):
  m = _SINGLE_QUOTED_RE.match(self.str, self.pos)
  if m:
   self.pos = m.end()
   return m.group(1)

 def _consumeDoubleQuoted(self):
  m = _DOUBLE_QUOTED_RE.match(self.str, self.pos)
  if m:
   self.pos = m.end()
   return m.group(1)

 def _consumeUnquoted(self):
  m = _UNQUOTED_RE.match(self.str, self.pos)
  if m and m.end() > self.pos:
   self.pos = m.end()
   return m.group(0)

 def _unescape(self, str):
  if '\\' not in str:
   return str
  return _UNESCAPE_RE.sub(r'\1', str)

 def available(self):
  return self.pos < len(self.str)

 def _consumeArg(self):
  arg = ''
  while self.pos < len(self.str) and not _WS_CHAR_RE.match(self.str, self.pos):
   for f in (self._consumeSingleQuoted, self._consumeDoubleQuoted, self._consumeUnquoted):
    a = f()
    if a is not None:
     arg += self._unescape(a)
     break
   else:
    raise ValueError("Cannot match quotes")
  self._consumeWhitespace()
  return arg

 def consumeRequiredArg(self):
  if not self.available():
   raise ValueError("Not enough arguments provided")
  return self._consumeArg()

 def consumeOptArg(self, default=None):
  return self._consumeArg() if self.available() else default

 def consumeArgs(self, nRequired=0, nOpt=0, optDefaults=[]):
  args = [self.consumeRequiredArg() for i in range(nRequired)]
  args += [self.consumeOptArg(optDefaults[i] if i < len(optDefaults) else None) for i in range(nOpt)]
  if self.available():
   raise ValueError("Too many arguments provided")
  return args

 def getResidue(self):
  return self.str[self.pos:]
