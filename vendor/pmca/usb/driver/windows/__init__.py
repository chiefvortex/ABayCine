import re

_DEV_ID_RE = re.compile(r'(?:#|\\)vid_([a-f0-9]{4})&pid_([a-f0-9]{4})(?:&|#|\\)', re.IGNORECASE)

def parseDeviceId(id):
 match = _DEV_ID_RE.search(id)
 return [int(match.group(1), 16), int(match.group(2), 16)] if match else [None, None]
