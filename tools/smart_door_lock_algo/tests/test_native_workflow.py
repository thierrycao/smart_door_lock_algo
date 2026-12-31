"""Execute the production C business policy with host GCC, including fast-math."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class NativeWorkflowTests(unittest.TestCase):
    def test_product_adapter(self):
        compiler = shutil.which('gcc')
        self.assertIsNotNone(compiler)
        root = Path(__file__).resolve().parents[3]
        source = root / 'src/category/smart-door-lock/biometric'
        acomp = root / 'arcs-sdk/components/acomp'
        includes = [source / 'tests/product_host', source, source.parent / 'face',
                    source.parent / 'include', source.parent / 'camera',
                    root / 'src/server/fd', root / 'src/server/palm', root / 'src/server/common',
                    acomp, acomp / 'fd', acomp / 'palm', acomp / 'comm/stream']
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / 'product_test.exe'
            command = [compiler, '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
                       '-pthread', '-DCONFIG_ACOMP_PALM=1']
            for include in includes:
                command += ['-I', str(include)]
            command += [str(source / name) for name in (
                'biometric_product.c', 'biometric_templates.c', 'biometric_workflow.c',
                'biometric_session.c', 'tests/product_test.c', 'tests/product_host/runtime.c')]
            command += [str(source.parent / 'face/face_algo_frame_buffer.c'), '-o', str(binary), '-lm']
            subprocess.run(command, check=True, timeout=60)
            subprocess.run([str(binary)], check=True, timeout=30)

    def test_business_policy(self):
        compiler = shutil.which('gcc')
        self.assertIsNotNone(compiler, 'Host GCC is required for the shared workflow test')
        root = Path(__file__).resolve().parents[3]
        source = root / 'src/category/smart-door-lock/biometric'
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / 'workflow_test.exe'
            subprocess.run([compiler, '-std=c11', '-O2', '-ffast-math', '-Wall', '-Wextra',
                            '-Werror', '-I', str(source), str(source / 'biometric_workflow.c'),
                            str(source / 'tests/workflow_test.c'), '-o', str(binary), '-lm'], check=True)
            subprocess.run([str(binary)], check=True)

    def test_shared_templates(self):
        compiler = shutil.which('gcc')
        self.assertIsNotNone(compiler)
        root = Path(__file__).resolve().parents[3]
        source = root / 'src/category/smart-door-lock/biometric'
        includes = [source, source.parent / 'face', root / 'src/server/fd',
                    root / 'src/server/palm', root / 'src/server/common']
        acomp = root / 'arcs-sdk/components/acomp'
        includes += [acomp, acomp / 'fd', acomp / 'palm', acomp / 'comm/stream']
        with tempfile.TemporaryDirectory() as directory:
            # Only the target memory-section annotation is stubbed. Algorithm
            # result structures and storage records use real project headers.
            Path(directory, 'sysutils.h').write_text('#define __psram_bss__\n')
            binary = Path(directory) / 'templates_test.exe'
            for cascade in (0, 1):
                with self.subTest(cascade=cascade):
                    command = [compiler, '-std=c11', '-O2', '-ffast-math', '-Wall', '-Wextra',
                               '-Werror', '-DCONFIG_ACOMP_PALM=1',
                               f'-DCONFIG_ACOMP_FD_PAPER_DETECT={cascade}',
                               '-DCONFIG_FACE_REGISTRY_PAGED=1',
                               '-DCONFIG_ACOMP_PALM_MAX_REGISTERED_FEATURE_CNT=50',
                               '-DCONFIG_SMART_DOOR_LOCK_FACE_REGISTRY_CAPACITY=50', '-I', directory]
                    for include in includes:
                        command += ['-I', str(include)]
                    command += [str(source / 'biometric_templates.c'),
                                str(source / 'biometric_workflow.c'), str(source / 'biometric_session.c'),
                                str(source / 'tests/templates_test.c'), '-o', str(binary), '-lm']
                    subprocess.run(command, check=True)
                    subprocess.run([str(binary)], check=True)

    def test_registry_storage_migration(self):
        compiler = shutil.which('gcc')
        self.assertIsNotNone(compiler)
        root = Path(__file__).resolve().parents[3]
        source = root / 'src/category/smart-door-lock'
        acomp = root / 'arcs-sdk/components/acomp'
        includes = [source / 'face', source / 'biometric/tests/storage_host',
                    acomp, acomp / 'fd', acomp / 'palm', acomp / 'comm/stream']
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, 'sysutils.h').write_text('#define __psram_bss__\n')
            for name in ('device', 'flash', 'mem', 'mutex', 'log'):
                Path(directory, f'lisa_{name}.h').write_text('#include "platform.h"\n')
            for dimension, split, paged, palm in ((384, False, False, 1), (512, False, False, 1),
                                                 (512, True, False, 1), (512, True, True, 1),
                                                 (512, True, True, 0)):
                with self.subTest(feature_dimension=dimension, split_slots=split, paged=paged, palm=palm):
                    binary = Path(directory) / 'storage_test'
                    command = [compiler, '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                               '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
                               f'-DCONFIG_ACOMP_PALM={palm}',
                               f'-DCONFIG_ACOMP_FD_IPC_FEATURE_DIM={dimension}',
                               '-DCONFIG_SMART_DOOR_LOCK_FACE_REGISTRY_CAPACITY=50',
                               f'-DCONFIG_SMART_DOOR_LOCK_FACE_REGISTRY_FLASH_OFFSET={0x3D8000 if split else 0}',
                               f'-DCONFIG_SMART_DOOR_LOCK_FACE_REGISTRY_FLASH_SIZE={0x28000 if split else 0x70000}',
                               f'-DCONFIG_SMART_DOOR_LOCK_FACE_REGISTRY_SLOT_SIZE={0x14000 if split else 0x38000}',
                               f'-DCONFIG_FACE_REGISTRY_TAIL_SIZE={0x8000 if split else 0}',
                               '-DCONFIG_FACE_REGISTRY_TAIL_OFFSET=0x3C6000',
                               '-I', directory]
                    for include in includes:
                        command += ['-I', str(include)]
                    if paged:
                        command += ['-DCONFIG_FACE_REGISTRY_PAGED=1', '-DCONFIG_FACE_REGISTRY_INDEX_OFFSET=0x3C3000',
                                    '-DCONFIG_ACOMP_PALM_MAX_REGISTERED_FEATURE_CNT=50',
                                    str(source / 'face/biometric_registry_pages.c')]
                    command += [str(source / 'face/biometric_registry_storage.c'),
                                str(source / 'biometric/tests/storage_test.c'), '-o', str(binary), '-lm']
                    subprocess.run(command, check=True)
                    subprocess.run([str(binary)], check=True)
