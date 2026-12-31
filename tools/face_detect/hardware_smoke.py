"""Non-enrolling device smoke test. Explicit ports only; saves diagnostics locally."""
import argparse
import json
from pathlib import Path
import struct
import threading
import time
from . import protocol as p
from .client import Client


def wait_frame(client, timeout=12, preview=False):
    deadline=time.monotonic()+timeout
    images={}; results={}
    while time.monotonic()<deadline:
        for event in client.poll():
            if event.message_id==p.STATE:
                state,session,count,drops,error=struct.unpack('<5I',event.payload)
                if error: raise RuntimeError(f'device state={state} error={error}')
            if event.message_id in (p.IMAGE,p.PREVIEW_IMAGE):
                key,pixels=p.parse_image(event.payload)
                if preview and event.message_id==p.PREVIEW_IMAGE:
                    return dict(key=key,bytes=len(pixels))
                if event.message_id==p.IMAGE: images[key]=len(pixels)
            elif event.message_id==p.RESULT:
                r=p.parse_result(event.payload)
                results[(r['session'],r['frame'],r['static'])]=r
        for key in images.keys() & results.keys():
            return dict(key=key,bytes=images[key],result=results[key])
        time.sleep(.01)
    raise TimeoutError('missing complete frame/result pair')


def run(port, output, debug_port=None):
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    stop=threading.Event(); logger=None
    if debug_port:
        def log():
            import serial
            try:
                with serial.Serial(debug_port,921600,timeout=.2) as device, (output/'device.log').open('wb') as target:
                    while not stop.is_set(): target.write(device.read(65536)); target.flush()
            except Exception as exc:
                (output/'debug-error.txt').write_text(str(exc),encoding='utf-8')
        logger=threading.Thread(target=log,daemon=True);logger.start()
    report=dict(port=port,checks=[],complete=False)
    try:
        with_client=Client(port)
        try:
            c=with_client
            report.update(width=c.width,height=c.height,capabilities=c.capabilities)
            def step(name,fn):
                start=time.monotonic(); value=fn()
                report['checks'].append(dict(name=name,elapsed=time.monotonic()-start,value=value))
                print(name,'OK',flush=True)
                return value
            step('status',lambda:list(struct.unpack('<5I',c.command(p.STATUS))))
            c.command(p.SUBSCRIBE,struct.pack('<I',3))
            c.command(p.CAMERA_START)
            step('preview',lambda:wait_frame(c,preview=True))
            c.command(p.START)
            for i in range(3):
                c.command(p.NEXT_FRAME)
                step(f'algorithm_frame_{i+1}',lambda:wait_frame(c))
            # No NEXT_FRAME means no unsolicited algorithm results.
            time.sleep(.3)
            extra=[e for e in c.poll() if e.message_id==p.RESULT]
            if extra: raise AssertionError('engine advanced without host credit')
            report['checks'].append(dict(name='no_extra_frames',value=True))
            c.command(p.REGISTER)
            c.command(p.NEXT_FRAME)
            step('register_frame',lambda:wait_frame(c))
            c.command(p.CANCEL)
            step('cancel_status',lambda:list(struct.unpack('<5I',c.command(p.STATUS))))
            c.command(p.START)
            before=struct.unpack_from('<I',c.command(p.REGISTRY))[0]
            c.command(p.REGISTER_IMAGE,struct.pack('<HH',c.width,c.height)+bytes(c.width*c.height))
            terminal=None
            for attempt in range(16):
                if attempt: c.command(p.NEXT_FRAME)
                deadline=time.monotonic()+12
                image=result=False
                while time.monotonic()<deadline:
                    for event in c.poll():
                        if event.message_id==p.IMAGE: image=True
                        if event.message_id==p.RESULT: result=True
                        if event.message_id==p.REGISTRATION:
                            terminal=list(struct.unpack('<5I',event.payload))
                    if image and result: break
                    time.sleep(.01)
                if not (image and result): raise TimeoutError('static frame incomplete')
                if terminal: break
            deadline=time.monotonic()+3
            while terminal is None and time.monotonic()<deadline:
                for event in c.poll():
                    if event.message_id==p.REGISTRATION: terminal=list(struct.unpack('<5I',event.payload))
                time.sleep(.01)
            if not terminal or terminal[1]==0 or terminal[3]!=before:
                raise AssertionError(f'blank image must not enroll: {terminal}')
            report['checks'].append(dict(name='blank_static_upload',value=terminal))
            for cycle in range(3):
                c.command(p.STOP); c.command(p.START); c.command(p.NEXT_FRAME)
                step(f'restart_cycle_{cycle+1}',lambda:wait_frame(c))
            c.command(p.STOP); c.command(p.CAMERA_STOP)
        finally:
            with_client.close()
        # Windows CDC teardown may lag CloseHandle after the final bulk transfer.
        time.sleep(.5)
        c=Client(port)
        try:
            report['checks'].append(dict(name='reconnect',value=list(struct.unpack('<5I',c.command(p.STATUS)))))
        finally:
            c.close()
        report['complete']=True
    except Exception as exc:
        report['error']=repr(exc)
        raise
    finally:
        stop.set()
        if logger: logger.join(timeout=2)
        (output/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--port',required=True)
    parser.add_argument('--debug-port')
    parser.add_argument('--output',required=True)
    args=parser.parse_args()
    run(args.port,args.output,args.debug_port)
