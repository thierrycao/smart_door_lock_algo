"""Verify same-frame scene diagnostics and render the real device events in Qt."""
import argparse
import json
import os
from pathlib import Path
import struct
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PIL import Image
from PySide6 import QtWidgets as Q
from . import protocol as p
from .client import Client
from .gui import Workbench
from .hardware_smoke import SerialLogCapture


def run(args):
    args.output.mkdir(parents=True, exist_ok=True)
    app = Q.QApplication.instance() or Q.QApplication([])
    window = Workbench()
    window.timer.stop()  # The check owns NEXT; event decoding/rendering is unchanged.
    window.speech.mute(True)
    window.show()
    capture = SerialLogCapture(args.log_port, args.output / 'device.log') if args.log_port else None
    client = None
    report = dict(complete=False, rows=[])
    try:
        if capture:
            capture.start()
        client = Client(args.cdc_port)
        if not client.capabilities & p.CAP_FACE_SCENE:
            raise RuntimeError('scene capability is missing')
        window.client = client
        window.width, window.height = client.width, client.height
        window.connection.setText(f'已连接 · {args.cdc_port} · {client.width}×{client.height}')
        window._set_rotation(p.decode_rotation(client.command(p.GET_ROTATION)))
        window.enable_controls()
        registry_before = client.command(p.BIO_REGISTRY, struct.pack('<I', p.ALGO_FACE))
        with Image.open(args.image) as image:
            pixels = image.convert('L').resize((client.width, client.height), Image.Resampling.BILINEAR).tobytes()
        report['size'] = [client.width, client.height]
        report['orientation'] = window.rotation_applied
        client.command(p.START_ALGORITHM)
        client.command(p.SCENE_IMAGE, struct.pack('<HH', client.width, client.height) + pixels)
        client.poll()
        window.state = 4
        window.enable_controls()
        for mask in (3, 7):
            client.command(p.SUBSCRIBE, struct.pack('<I', mask))
            for _ in range(5):
                scene = result = image_key = None
                client.command(p.NEXT_FRAME)
                deadline = time.monotonic() + 10
                while result is None or image_key is None:
                    if time.monotonic() >= deadline:
                        raise TimeoutError('missing frame/result')
                    for event in client.poll():
                        window.handle_event(event)
                        if event.message_id == p.FACE_SCENE:
                            scene = p.parse_face_scene(event.payload)
                        elif event.message_id == p.FACE_RESULT:
                            result = p.parse_result(event.payload)
                        elif event.message_id == 0x202:
                            info, received = p.parse_image(event.payload)
                            image_key = info[:2]
                            if received != pixels:
                                raise AssertionError('static pixels changed')
                    app.processEvents()
                    time.sleep(.001)
                key = (result['session'], result['frame'])
                if image_key != key:
                    raise AssertionError('image/result pairing failed')
                if mask == 3 and scene is not None:
                    raise AssertionError('unsubscribed scene event')
                if mask == 7:
                    if not scene or (scene['session'], scene['frame']) != key:
                        raise AssertionError('scene/result pairing failed')
                    if not scene['flags'] & p.SCENE_VALID or scene['analyze_us'] <= 0:
                        raise AssertionError('sample image needs a valid face and positive scene duration')
                    if window.result_labels['scene_time'].text() != f"{scene['analyze_us']/1000:.3f} ms":
                        raise AssertionError('GUI did not display the paired device duration')
                report['rows'].append(dict(mask=mask, result=result, scene=scene,
                    displayed=window.result_labels['scene_time'].text()))
        window.grab().save(str(args.output / 'gui-scene.png'))
        client.command(p.STOP_ALGORITHM)
        client.command(p.CAMERA_STOP)
        registry_after = client.command(p.BIO_REGISTRY, struct.pack('<I', p.ALGO_FACE))
        if registry_before != registry_after:
            raise AssertionError('static diagnostics changed the registry')
        report['registry_unchanged'] = True
        report['complete'] = True
    except Exception as exc:
        report['error'] = repr(exc)
        raise
    finally:
        if client:
            client.close()
        window.client = None
        window.close()
        app.processEvents()
        if capture:
            report['log_capture'] = capture.stop()
        (args.output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({key: value for key, value in report.items() if key != 'rows'}, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cdc-port', required=True)
    parser.add_argument('--log-port')
    parser.add_argument('--image', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    run(parser.parse_args())
