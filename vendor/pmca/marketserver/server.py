import contextlib
from http.server import BaseHTTPRequestHandler
from socketserver import TCPServer
from threading import Thread

from . import *
from .. import spk

_TLS_CONN_CLASSES = {}


def _get_tls_connection_class(tlslite_mod):
 base = tlslite_mod.TLSConnection
 cls = _TLS_CONN_CLASSES.get(base)
 if cls is None:
  class TLSConnection(base):
   def recv_into(self, b):
    return super(TLSConnection, self).recv_into(b) or 0
  _TLS_CONN_CLASSES[base] = TLSConnection
  cls = TLSConnection
 return cls


class HttpHandler(BaseHTTPRequestHandler):
 rbufsize = -1
 wbufsize = -1

 def log_request(self, code='-', size='-'):
  pass

 def output(self, mimeType, data, filename=None):
  self.send_response(200)
  self.send_header('Connection', 'Keep-Alive')
  self.send_header('Content-Type', mimeType)
  self.send_header('Content-Length', len(data))
  if filename:
   self.send_header('Content-Disposition', 'attachment;filename="%s"' % filename)
  self.end_headers()
  self.wfile.write(data)

 def do_POST(self):
  self.server.handlePost(self, self.rfile.read(int(self.headers['Content-Length'])))

 def do_GET(self):
  self.server.handleGet(self)


class LocalMarketServer(TCPServer):
 """A local https server to communicate with the camera"""
 allow_reuse_address = True

 def __init__(self, certFile, host='127.0.0.1', port=4443):
  import tlslite
  with open(certFile) as f:
   cert = f.read()
  certChain = tlslite.X509CertChain()
  certChain.parsePemList(cert)
  privateKey = tlslite.parsePEMKey(cert, private=True)

  super(LocalMarketServer, self).__init__((host, port), HttpHandler)
  self._tlsConnectionClass = _get_tls_connection_class(tlslite)
  self.url = 'https://' + host + '/'
  self.apk = None
  self.result = None
  self.certChain = certChain
  self.privateKey = privateKey

 @property
 def apk(self):
  return getattr(self, '_apk', None)

 @apk.setter
 def apk(self, apkData):
  self._apk = apkData
  self._spkCache = None

 def finish_request(self, sock, client_address):
  tls_cls = getattr(self, '_tlsConnectionClass', None)
  if tls_cls is None:
   import tlslite
   tls_cls = _get_tls_connection_class(tlslite)
   self._tlsConnectionClass = tls_cls
  sock = tls_cls(sock)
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

 def _getSpk(self):
  cached = getattr(self, '_spkCache', None)
  if cached is None:
   cached = spk.dump(self.apk)
   self._spkCache = cached
  return cached

 def handleGet(self, handler):
  """Handle GET requests to the server"""
  # Send the spk file to the camera
  handler.output(spk.constants.mimeType, self._getSpk(), 'app%s' % spk.constants.extension)


class ServerContext(contextlib.AbstractContextManager):
 """Use this in a with statement"""
 def __init__(self, server):
  self._server = server

 def __enter__(self):
  self._server.startup()
  return self._server

 def __exit__(self, type, value, traceback):
  try:
   self._server.shutdown()
  finally:
   self._server.server_close()
