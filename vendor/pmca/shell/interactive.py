import contextlib
import signal
import socket
import sys
import threading

def run_interactive_shell(serverFunc, stdin=True, stdout=True, port=5005):
 addr = '127.0.0.1'

 readyFlag = threading.Event()
 t = threading.Thread(target=console_loop, args=(addr, port, readyFlag, stdin, stdout))
 t.setDaemon(True)
 t.start()

 start_socket_server(serverFunc, addr, port, readyFlag)

 try:
  t.join()
 except KeyboardInterrupt:
  pass


def start_socket_server(serverFunc, addr, port, readyFlag=None):
 import select
 with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
  abortFlag = threading.Event()
  wakeRead, wakeWrite = socket.socketpair()
  with contextlib.closing(wakeRead), contextlib.closing(wakeWrite):
   wakeRead.setblocking(False)
   wakeWrite.setblocking(False)

   def sigHandler(sig, frame):
    if not abortFlag.is_set():
     print("Aborting...")
     abortFlag.set()
    try:
     wakeWrite.send(b'\0')
    except (BlockingIOError, OSError):
     pass

   isMain = threading.current_thread() is threading.main_thread()
   oldHandler = signal.signal(signal.SIGINT, sigHandler) if isMain else None
   conn = None
   try:
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((addr, port))
    sock.listen(1)

    if readyFlag:
     readyFlag.set()

    while not abortFlag.is_set():
     try:
      readable, _, _ = select.select([sock, wakeRead], [], [])
     except InterruptedError:
      continue
     if abortFlag.is_set() or wakeRead in readable:
      break
     if sock in readable:
      conn, _ = sock.accept()
      break
   finally:
    if isMain:
     signal.signal(signal.SIGINT, oldHandler)
  serverFunc(conn)


def console_loop(addr, port, readyFlag=None, stdin=True, stdout=True):
 if readyFlag:
  readyFlag.wait()
 with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
  sock.connect((addr, port))
  stopped = threading.Event()
  if stdin:
   t = threading.Thread(target=stdin_loop, args=(sock, stopped))
   t.setDaemon(True)
   t.start()
  if stdout:
   stdout_loop(sock)
  stopped.set()
  if stdin:
   print('Please press enter')
   t.join()


def stdin_loop(sock, stoppedFlag):
 while not stoppedFlag.isSet():
  try:
   sock.send(sys.stdin.readline().encode('latin1', 'replace'))
  except ConnectionError:
   break


def stdout_loop(sock):
 while True:
  try:
   d = sock.recv(4096)
   if d == b'':
    raise ConnectionError()
   sys.stdout.write(d.decode('latin1', 'replace'))
   sys.stdout.flush()
  except ConnectionError:
   break
