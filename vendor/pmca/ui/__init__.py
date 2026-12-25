"""Gui related classes"""

import threading
from queue import Queue, Empty
from tkinter import *
from tkinter.ttk import *
from tkinter.filedialog import askopenfilename
from tkinter.simpledialog import Dialog

class UiRoot(Tk):
 def __init__(self):
  Tk.__init__(self)
  self._queue = Queue()
  self._queueLock = threading.Lock()
  self._queueScheduled = False
  self.bind('<<UiQueue>>', self._processQueue)

 def _scheduleQueue(self):
  try:
   ismapped = getattr(self, 'winfo_ismapped', None)
   if ismapped is not None and not ismapped():
    self.after(10, self._processQueue)
    return
   self.event_generate('<<UiQueue>>', when='tail')
  except Exception:
   try:
    self.after(10, self._processQueue)
   except Exception:
    with self._queueLock:
     self._queueScheduled = False

 def run(self, func):
  """Post functions to run them on the main thread"""
  with self._queueLock:
   self._queue.put(func)
   if self._queueScheduled:
    return
   self._queueScheduled = True
  self._scheduleQueue()

 def _processQueue(self, event=None):
  completed = False
  try:
   while True:
    while True:
     try:
      func = self._queue.get(block=False)
     except Empty:
      break
     func()
    with self._queueLock:
     if self._queue.empty():
      self._queueScheduled = False
      completed = True
      return
  finally:
   if not completed:
    needReschedule = False
    with self._queueLock:
     if self._queue.empty():
      self._queueScheduled = False
     else:
      self._queueScheduled = True
      needReschedule = True
    if needReschedule:
     self._scheduleQueue()


class UiFrame(Frame):
 def run(self, func):
  self.master.run(func)


class UiDialog(Dialog):
 def run(self, func):
  self.master.run(func)

 def buttonbox(self):
  pass


class BackgroundTask(object):
 """Similar to Android's AsyncTask"""
 def __init__(self, ui):
  self.ui = ui

 def doBefore(self):
  """Runs on the main thread, returns arg"""
  pass
 def do(self, arg):
  """Runs on a separate thread, returns result"""
  pass
 def doAfter(self, result):
  """Runs on the main thread again"""
  pass

 def run(self):
  """Invoke this on the main thread only"""
  arg = self.doBefore()
  threading.Thread(target=self._onThread, args=[arg]).start()

 def _onThread(self, arg):
  result = self.do(arg)
  self.ui.run(lambda: self.doAfter(result))


class ScrollingText(Frame):
 """A wrapper for a Text widget with a scrollbar"""
 def __init__(self, parent):
  Frame.__init__(self, parent)
  Grid.columnconfigure(self, 0, weight=1)
  Grid.rowconfigure(self, 0, weight=1)
  self.scrollbar = Scrollbar(self)
  self.scrollbar.grid(row=0, column=1, sticky=N+S)
  self.text = Text(self, wrap=WORD, yscrollcommand=self.scrollbar.set)
  self.text.grid(row=0, column=0, sticky=N+S+W+E)
  self.scrollbar.config(command=self.text.yview)
