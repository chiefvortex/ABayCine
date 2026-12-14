#!/usr/bin/env python3
"""camdata.py - 

 camtool/ senser_probe/
 1.5GB 


  export CAM_DATA_ROOT=D:/
"""
import os

HERE = os.path.dirname(os.path.abspath(__file__))

DATA_ROOT = os.environ.get('CAM_DATA_ROOT') or os.path.join(
    os.path.dirname(HERE), 'senser_probe')
if not os.path.isdir(DATA_ROOT):
    #  clone  senser_probe data/ gitignore
    DATA_ROOT = os.path.join(HERE, 'data')

BACKUP_DIR = os.path.join(DATA_ROOT, 'backup_full')
EVIDENCE_DIR = os.path.join(DATA_ROOT, 'evidence')
STATE_FILE = os.path.join(DATA_ROOT, '.cam_state.json')
PAYLOAD_DIR = os.path.join(HERE, 'payload')
