"""CLI for CUP2 2.2; connection closure stops camera and algorithm."""
import argparse
import json
from pathlib import Path
import struct
import time
from tools.face_detect import protocol as p
from tools.face_detect.client import Client
from tools.face_detect.cup2_gui.workflow import Workflow

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--port',required=True)
    ap.add_argument('--seconds',type=float,default=10)
    ap.add_argument('--output',type=Path,default=Path('face-capture'))
    ap.add_argument('--register',action='store_true')
    ap.add_argument('--image',type=Path)
    ap.add_argument('--config',nargs=10,type=float,metavar='VALUE')
    ap.add_argument('--delete',type=lambda s:int(s,0))
    ap.add_argument('--defaults',action='store_true')
    args=ap.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    c=Client(args.port)
    try:
        if args.defaults:c.command(p.DEFAULT_CONFIG)
        if args.config:c.command(p.SET_CONFIG,p.checked_config(args.config,c.height))
        if args.delete is not None:c.command(p.DELETE,struct.pack('<I',args.delete))
        print('config:',p.CONFIG.unpack(c.command(p.GET_CONFIG)))
        print('registry:',c.command(p.REGISTRY).hex())
        c.command(p.SUBSCRIBE,struct.pack('<I',3))
        c.command(p.START)
        c.command(p.CAMERA_START)
        if args.image:
            from PIL import Image, ImageOps
            with Image.open(args.image) as image:
                data=ImageOps.fit(image.convert('L'),(c.width,c.height)).tobytes()
            c.command(p.REGISTER_IMAGE,struct.pack('<HH',c.width,c.height)+data)
        elif args.register:c.command(p.REGISTER)
        flow=Workflow('register') if args.register and not args.image else None
        if not args.image:c.command(p.NEXT_FRAME)
        images=set(); results={}; terminal=False; waiting_terminal=False
        deadline=time.monotonic()+args.seconds
        with (args.output/'results.jsonl').open('w') as log:
            while time.monotonic()<deadline:
                for f in c.poll():
                    if f.message_id==p.RESULT:
                        row=p.parse_result(f.payload);log.write(json.dumps(row)+'\n');print(row)
                        results[(row['session'],row['frame'],row['static'])]=row
                    elif f.message_id==p.IMAGE:
                        key,data=p.parse_image(f.payload)
                        images.add(key)
                        (args.output/f'{key[0]}-{key[1]}-{key[2]}.pgm').write_bytes(f'P5\n{c.width} {c.height}\n255\n'.encode('ascii')+data)
                    elif f.message_id==p.REGISTRATION:
                        print('registration:',struct.unpack('<5I',f.payload));terminal=True
                if terminal:break
                for key in list(images & results.keys()):
                    row=results.pop(key);images.remove(key)
                    if flow:
                        outcome=flow.consume(row)
                        print('business:',flow.snapshot())
                        if outcome=='commit':
                            c.command(p.COMMIT_REGISTER,struct.pack('<IIi',row['session'],row['frame'],row['track_id']))
                            waiting_terminal=True
                        elif outcome=='timeout':
                            c.command(p.END,struct.pack('<I',7));terminal=True
                    if row['static'] and (row['attempt']>=16 or (row['feature_valid'] and row['is_live'] and row['face_score']>=.7)):
                        waiting_terminal=True
                    if not waiting_terminal and not terminal:c.command(p.NEXT_FRAME)
                if terminal:break
                time.sleep(.02)
        c.command(p.CAMERA_STOP)
        c.command(p.STOP)
    finally:c.close()
if __name__=='__main__':main()
