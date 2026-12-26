import contextlib
from http.server import BaseHTTPRequestHandler
from socketserver import TCPServer
from threading import Thread
import tlslite

from . import *
from .. import spk


class HttpHandler(BaseHTTPRequestHandler):
 rbufsize = -1
 wbufsize = -1

 def log_request(self, code='-', size='-'):
  pass

 def output(self, mimeType, data, filename=None):
  self.close_connection = False
  if type(data) is bytes:
   mv = None
   n = len(data)
  else:
   mv = data if isinstance(data, memoryview) else memoryview(data)
   if mv.format != 'B' or mv.ndim != 1:
    mv = mv.cast('B')
   n = len(mv)
  if getattr(self, 'request_version', None) == 'HTTP/0.9':
   self.wfile.write(data if mv is None else mv)
   return
  proto = getattr(self, 'protocol_version', 'HTTP/1.0')
  if filename:
   hdr = ('%s 200 OK\r\nConnection: Keep-Alive\r\nContent-Type: %s\r\nContent-Length: %d\r\nContent-Disposition: attachment;filename="%s"\r\n\r\n' % (proto, mimeType, n, filename)).encode('latin-1', 'strict')
  else:
   hdr = ('%s 200 OK\r\nConnection: Keep-Alive\r\nContent-Type: %s\r\nContent-Length: %d\r\n\r\n' % (proto, mimeType, n)).encode('latin-1', 'strict')
  if not n:
   self.wfile.write(hdr)
  elif len(hdr) + n <= 16384:
   self.wfile.write(hdr + (data if mv is None else mv))
  else:
   if mv is None:
    mv = memoryview(data)
   split = max(0, 16384 - len(hdr))
   if split:
    self.wfile.write(hdr + mv[:split])
    self.wfile.write(mv[split:])
   else:
    self.wfile.write(hdr)
    self.wfile.write(mv)

 def do_POST(self):
  self.server.handlePost(self, self.rfile.read(int(self.headers['Content-Length'])))

 def do_GET(self):
  self.server.handleGet(self)


class TLSConnection(tlslite.TLSConnection):
 def recv_into(self, b):
  return super(TLSConnection, self).recv_into(b) or 0


class LocalMarketServer(TCPServer):
 """A local https server to communicate with the camera"""
 allow_reuse_address = True

 def __init__(self, certFile, host='127.0.0.1', port=4443):
  super(LocalMarketServer, self).__init__((host, port), HttpHandler)
  self.url = 'https://' + host + '/'
  self.apk = None
  self.result = None

  with open(certFile) as f:
   cert = f.read()
  self.certChain = tlslite.X509CertChain()
  self.certChain.parsePemList(cert)
  self.privateKey = tlslite.parsePEMKey(cert, private=True)

 def finish_request(self, sock, client_address):
  sock = TLSConnection(sock)
  sock.handshakeServer(certChain=self.certChain, privateKey=self.privateKey)
  super(LocalMarketServer, self).finish_request(sock, client_address)
  sock.close()

 def startup(self):
  """Start the local server"""
  thread = Thread(target=self.serve_forever)
  thread.daemon = True
  thread.start()

 def setApk(self, apkData):
  self.apk = apkData

 def getXpd(self):
  """Return the xpd contents"""
  return getXpdResponse('0', constants.baseUrl)

 def getResult(self):
  """Return the result sent from the camera"""
  if not self.result:
   raise Exception('Task was not completed')
  return self.result

 def handlePost(self, handler, body):
  """Handle POST requests to the server"""
  if not self.result and self.apk:
   # Tell the camera to download and install an app
   response = getJsonInstallResponse('app', self.url)
  else:
   response = getJsonResponse()

  self.result = parsePostData(body)# Save the result sent by the camera
  handler.output(constants.jsonMimeType, response)

 def handleGet(self, handler):
  """Handle GET requests to the server"""
  # Send the spk file to the camera
  handler.output(spk.constants.mimeType, spk.dump(self.apk), 'app%s' % spk.constants.extension)


class ServerContext(contextlib.AbstractContextManager):
 """Use this in a with statement"""
 def __init__(self, server):
  self._server = server

 def __enter__(self):
  self._server.startup()
  return self._server

 def __exit__(self, type, value, traceback):
  self._server.shutdown()
