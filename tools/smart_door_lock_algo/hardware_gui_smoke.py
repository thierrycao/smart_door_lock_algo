"""Hardware-backed checks for the reference-layout workbench."""
import argparse
import json
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import struct
import time
from unittest.mock import patch
from PySide6 import QtWidgets as Q, QtGui
from .gui import Workbench
from . import protocol as p


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cdc-port', required=True)
    parser.add_argument('--output', type=Path, default=Path('build/biometric-gui'))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    app = Q.QApplication([])
    font = Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'Fonts/msyh.ttc'
    if font.is_file():
        QtGui.QFontDatabase.addApplicationFont(str(font))
    window = Workbench()
    window.output.setText(str(args.output / 'captures'))
    window.speech.mute(True)
    window.show()
    report = {'complete': False, 'checks': {}}
    def wait(predicate, timeout=20):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            app.processEvents()
            if predicate():
                return
            time.sleep(.01)
        raise AssertionError(window.log.toPlainText())
    def click(button):
        assert button.isEnabled(), button.text()
        button.click()
        wait(lambda: window.pending is None and window.business_action is None)
    try:
        window.port.setCurrentText(args.cdc_port)
        click(window.connect_button)
        assert window.client and not window.capturing
        report['checks']['connection_idle'] = True
        click(window.preview_button)
        wait(lambda: window.gray is not None)
        assert window.recorder is None
        report['checks']['preview_without_recording'] = True
        window.algorithm_buttons.button(p.ALGO_PALM).setChecked(True)
        wait(lambda: window.pending is None)
        original = window.palm_threshold.value()
        window.command(p.SET_PALM_CONFIG, struct.pack('<f', .65))
        wait(lambda: window.pending is None)
        actual = struct.unpack('<f', window.client.command(p.GET_PALM_CONFIG))[0]
        assert abs(actual - .65) < .001
        window.command(p.SET_PALM_CONFIG, struct.pack('<f', original))
        wait(lambda: window.pending is None)
        report['checks']['palm_parameter_readback'] = True
        for mode, name in ((1, 'palm'), (0, 'face')):
            window.algorithm_buttons.button(mode + 1).setChecked(True)
            wait(lambda: window.pending is None)
            click(window.algorithm_start)
            wait(lambda: window.last_result is not None and window.last_result.get('algorithm') == mode + 1)
            report['checks'][name + '_result'] = dict(window.last_result)
            assert window.grab().save(str(args.output / (name + '.png')))
            with patch.object(Q.QFileDialog, 'getSaveFileName', return_value=(str(args.output / (name + '.bmp')), 'BMP')):
                window.save_image()
            click(window.algorithm_stop)
            assert window.capturing
            window.policy_fields[0].setValue(3)
            window.palm_samples.setValue(2)
            click(window.recognize_button)
            wait(lambda: window.workflow is None, 30)
            assert window.last_business and window.last_business['outcome_name'] in ('timeout', 'recognized'), window.log.toPlainText()
            report['checks'][name + '_business'] = window.last_business
            wait(lambda: window.pending is None)
        click(window.disconnect_button)
        assert window.client is None
        assert '错误：' not in window.log.toPlainText(), window.log.toPlainText()
        report['complete'] = True
    finally:
        (args.output / 'gui.log').write_text(window.log.toPlainText(), encoding='utf-8')
        window.close()
        app.processEvents()
        (args.output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print('GUI: independent preview, parameters, paired images, device business, recording and disconnect PASS')


if __name__ == '__main__':
    main()
