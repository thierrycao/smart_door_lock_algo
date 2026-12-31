"""Non-destructive device smoke test: no registrations or persisted edits."""
import argparse
import json
from pathlib import Path
import struct
import time
from .client import Client
from . import protocol as p

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--port',required=True)
    ap.add_argument('--seconds',type=float,default=15)
    ap.add_argument('--output',type=Path,default=Path('face-validation'))
    args=ap.parse_args();args.output.mkdir(parents=True,exist_ok=True)
    c=Client(args.port);seen_images=set();seen_results=set();busy_rejected=False
    try:
        cfg=c.command(p.GET_CONFIG);p.checked_config(p.CONFIG.unpack(cfg), c.height)
        assert struct.unpack_from('<I',c.command(p.STATUS))[0]==0,'not stopped at connect'
        c.command(p.SUBSCRIBE,struct.pack('<I',3));c.command(p.START)
        c.command(p.CAMERA_START)
        # CAMERA_START is independent from START. If the first capture fails,
        # the firmware tears down the algorithm and returns to STOPPED; report
        # that as a camera smoke failure instead of treating SET_CONFIG as a
        # valid running-state check.
        status = struct.unpack('<5I', c.command(p.STATUS))
        assert status[0] == 2, f'camera did not keep algorithm running: state={status[0]} error={status[4]}'
        try:c.command(p.SET_CONFIG,cfg)
        except RuntimeError as exc:busy_rejected=str(exc)==p.ERRORS[3]
        assert busy_rejected,'running config edit must be rejected'
        deadline=time.monotonic()+args.seconds
        with (args.output/'results.jsonl').open('w') as log:
            c.command(p.NEXT_FRAME)
            requested=1
            while time.monotonic()<deadline:
                for f in c.poll():
                    if f.message_id==p.RESULT:
                        r=p.parse_result(f.payload);seen_results.add((r['session'],r['frame'],r['static']))
                        log.write(json.dumps(r)+'\n')
                    elif f.message_id==p.IMAGE:
                        key,pixels=p.parse_image(f.payload);seen_images.add(key)
                        if len(seen_images)==1:(args.output/'input.pgm').write_bytes(f'P5\n{c.width} {c.height}\n255\n'.encode('ascii')+pixels)
                if len(seen_images & seen_results) == requested:
                    c.command(p.NEXT_FRAME)
                    requested += 1
                time.sleep(.02)
        c.command(p.CAMERA_STOP)
        c.command(p.STOP)
        assert struct.unpack_from('<I',c.command(p.STATUS))[0]==0,'stop failed'
        paired=seen_images&seen_results
        assert paired,'no correlated input/result pairs'
        report={'protocol':'2.2','paired_frames':len(paired),'busy_edit_rejected':busy_rejected,'stopped':True}
        (args.output/'report.json').write_text(json.dumps(report,indent=2)+'\n')
        print(report)
    finally:c.close()
if __name__=='__main__':main()
