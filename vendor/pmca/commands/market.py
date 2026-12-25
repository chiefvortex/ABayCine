from concurrent.futures import ThreadPoolExecutor
import os
import re

from .. import marketclient
from .. import spk

def marketCommand(token):
 devices = marketclient.getDevices(token)
 print('%d devices found\n' % len(devices))

 uniqueNames = list(dict.fromkeys(device.name for device in devices))
 apps = []
 if len(uniqueNames) <= 1:
  fetched = {}
  for device in devices:
   print('%s (%s)' % (device.name, device.serial))
   if device.name not in fetched:
    fetched[device.name] = list(marketclient.getApps(device.name))
   for app in fetched[device.name]:
    if not app.price:
     apps.append((device.deviceid, app.id))
     print(' [%2d] %s' % (len(apps), app.name))
   print('')
 else:
  with ThreadPoolExecutor(max_workers=4) as executor:
   futures = dict((name, executor.submit(marketclient.getApps, name)) for name in uniqueNames)
   for device in devices:
    print('%s (%s)' % (device.name, device.serial))
    for app in futures[device.name].result():
     if not app.price:
      apps.append((device.deviceid, app.id))
      print(' [%2d] %s' % (len(apps), app.name))
    print('')

 if apps:
  while True:
   i = int(input('Enter number of app to download (0 to exit): '))
   if i == 0:
    break
   app = apps[i - 1]
   print('Downloading app %s' % app[1])
   spkName, spkData = marketclient.download(token, app[0], app[1])
   fn = re.sub('(%s)?$' % re.escape(spk.constants.extension), '.apk', spkName)
   data = spk.parse(spkData)

   if os.path.exists(fn):
    print('File %s exists already' % fn)
   else:
    with open(fn, 'wb') as f:
     f.write(data)
    print('App written to %s' % fn)
   print('')
