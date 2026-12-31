"""Execute the changed camera operations against a failing SCCB transport."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]


def function(source, name):
    import re
    match = re.search(r'^(?:static )?(?:inline )?[\w *]+\b' + name + r'\([^;]*?\)\s*\{', source, re.M)
    if not match:
        raise AssertionError(name)
    start = source.index('{', match.start())
    depth = 1
    end = start + 1
    while depth:
        depth += (source[end] == '{') - (source[end] == '}')
        end += 1
    return source[match.start():end]


class CameraNativeRegressions(unittest.TestCase):
    def test_metering_minimum_geometry_and_registers(self):
        source = (ROOT / 'src/category/smart-door-lock/camera/dl_camera.c').read_text()
        harness = r'''
#include <assert.h>
#include <limits.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include "camera_metering_rect.h"
#define DL_CAMERA_GC0328_MEASURE_WINDOW_COUNT 8
'''
        for name in ('dl_camera_u8_clamp', 'dl_camera_gc0328_rect_values'):
            harness += '\n' + function(source, name)
        harness += r'''
int main(void) {
    const int cases[][8] = {
        {290,220,60,40, 256,200,128,80},
        {240,220,160,40, 240,200,160,80},
        {300,180,40,120, 256,180,128,120},
        {256,200,128,80, 256,200,128,80},
        {240,180,160,120, 240,180,160,120},
        {300,220,61,41, 266,200,128,80},
        {0,200,8,8, 0,164,128,80},
        {632,200,8,8, 512,164,128,80},
        {300,0,8,8, 240,0,128,80},
        {300,472,8,8, 240,400,128,80},
        {0,0,1,1, 0,0,128,80},
        {639,0,1,1, 512,0,128,80},
        {0,479,1,1, 0,400,128,80},
        {639,479,1,1, 512,400,128,80},
        {-10,-20,30,40, 0,0,128,80},
        {-100,100,200,100, 0,100,200,100},
        {600,440,80,80, 512,400,128,80},
        {-10,-10,660,500, 0,0,640,480},
        {0,0,INT_MAX,INT_MAX, 0,0,640,480},
        {-INT_MAX+1,-INT_MAX+1,INT_MAX,INT_MAX, 0,0,640,480},
    };
    for (unsigned i=0; i<sizeof(cases)/sizeof(cases[0]); ++i) {
        int x=cases[i][0], y=cases[i][1], w=cases[i][2], h=cases[i][3];
        assert(demo_metering_rect(&x,&y,&w,&h,640,480));
        assert(x==cases[i][4] && y==cases[i][5] && w==cases[i][6] && h==cases[i][7]);
        uint8_t v[8];
        dl_camera_gc0328_rect_values(x,y,w,h,v);
        assert(v[0]*4<=x && v[1]*2<=y);
        assert(v[2]*4>=x+w && v[3]*2>=y+h);
        assert(v[2]*4<=640 && v[3]*2<=480);
        assert((v[2]-v[0])*4>=128 && (v[3]-v[1])*2>=80);
        assert(v[6]*4>=128 && v[7]*4>=80);
        if (i==0) {
            const uint8_t expected[]={56,90,104,150,16,10,32,20};
            assert(!memcmp(v,expected,8)); /* Center (320,240), big 192x120. */
        }
        if (i<6) {
            int dx=2*cases[i][0]+cases[i][2]-(2*x+w);
            int dy=2*cases[i][1]+cases[i][3]-(2*y+h);
            assert(dx>=0 && dx<=1 && dy>=0 && dy<=1);
        }
    }
    const int invalid[][4] = {
        {640,0,1,1}, {0,480,1,1}, {-1,0,1,1}, {0,-1,1,1},
        {0,0,0,1}, {0,0,1,0}, {0,0,-1,1}, {0,0,1,-1},
        {INT_MAX,0,INT_MAX,1}, {0,INT_MAX,1,INT_MAX},
        {INT_MIN,0,INT_MAX,1}, {0,INT_MIN,1,INT_MAX},
    };
    for (unsigned i=0; i<sizeof(invalid)/sizeof(invalid[0]); ++i) {
        int x=invalid[i][0],y=invalid[i][1],w=invalid[i][2],h=invalid[i][3];
        assert(!demo_metering_rect(&x,&y,&w,&h,640,480));
        assert(x==invalid[i][0] && y==invalid[i][1] && w==invalid[i][2] && h==invalid[i][3]);
    }
    int x=0,y=0,w=1,h=1;
    assert(!demo_metering_rect(NULL,&y,&w,&h,640,480));
    assert(!demo_metering_rect(&x,NULL,&w,&h,640,480));
    assert(!demo_metering_rect(&x,&y,NULL,&h,640,480));
    assert(!demo_metering_rect(&x,&y,&w,NULL,640,480));
    assert(!demo_metering_rect(&x,&y,&w,&h,0,480));
    assert(!demo_metering_rect(&x,&y,&w,&h,640,0));
    assert(!demo_metering_rect(&x,&y,&w,&h,UINT_MAX,480));
    assert(!demo_metering_rect(&x,&y,&w,&h,640,UINT_MAX));
    x=159;y=119;w=2;h=2;
    assert(demo_metering_rect(&x,&y,&w,&h,320,240));
    assert(x==96 && y==80 && w==128 && h==80);
    x=0;y=0;w=1;h=1;
    assert(demo_metering_rect(&x,&y,&w,&h,32,24));
    assert(x==0 && y==0 && w==32 && h==24); /* Physical image bounds win. */
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'rect.c'
            binary = Path(directory) / 'rect'
            path.write_text(harness)
            subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror',
                            '-fsanitize=address,undefined',
                            '-I', str(ROOT / 'apps/smart-door-lock-algo-demo/src'),
                            str(path), '-o', str(binary)], check=True, timeout=60)
            subprocess.run([str(binary)], check=True, timeout=10)

    def test_metering_lifecycle_and_failed_fps(self):
        cc = shutil.which('gcc') or shutil.which('cc')
        if not cc:
            self.skipTest('C compiler unavailable')
        source = (ROOT / 'src/category/smart-door-lock/camera/dl_camera.c').read_text()
        main = (ROOT / 'apps/smart-door-lock-algo-demo/src/main.c').read_text()
        harness = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include "camera_metering_rect.h"
#include "camera_metering_profile.h"
#include "dl_camera.h"
typedef void lisa_device_t;
#define LISA_LOGW(...) ((void)0)
#define DL_CAMERA_GC0328_CONTROLS_ENABLED 1
#define DL_CAMERA_SENSOR_PAGE_SELECT_REG 0xfe
#define DL_CAMERA_SENSOR_PAGE0 0
#define DL_CAMERA_GC0328_MEASURE_WINDOW_PAGE 1
#define DL_CAMERA_GC0328_MEASURE_WINDOW_FIRST 6
#define DL_CAMERA_GC0328_MEASURE_WINDOW_COUNT 8
#define CONFIG_SMART_DOOR_LOCK_FACE_CAMERA_XCLK_HZ 12000000
#define LISA_DEVICE_OK 0
#define BIO_PALM 2
#define DEMO_ERROR 6
#define DEMO_STOPPED 0
#define DEMO_STARTING 1
#define DEMO_RUNNING 2
#define DEMO_REGISTERING 3
#define DEMO_STATIC 4
#define DEMO_STOPPING 5
#define DEMO_IO 5
#define DEMO_OK 0
#define DEMO_UNSUPPORTED 3
#define DEMO_INVALID 1
#define DEMO_BUSY 4
#define DEMO_CANCELLED 11
#define DEMO_INTERNAL 8
#define CMD_SET_MEASURE_WINDOW 0x135
#define DEMO_CAMERA_MEASURE_WINDOW_SUPPORTED 1
#define DEMO_WIDTH 640
#define DEMO_HEIGHT 480
static struct {
    bool driver_ready, initialized, running, stop_requested, measure_window_enabled, measure_window_valid;
    bool fixed_exposure_enabled;
    uint16_t fixed_exposure_lines;
    void *camera_dev;
    uint8_t measure_window[8], gc0328_brightness, gc0328_target_y, gc0328_max_post_gain, gc0328_max_pre_gain;
    uint32_t frame_rate;
    int32_t controls[4];
    dl_camera_config_t config;
} s_dl_camera;
static const uint8_t s_gc0328_measure_window_default[8]={8,6,168,244,50,40,100,80};
static int regs[4][256], page, writes, fail_at, lock_depth;
static bool dl_camera_take_lifecycle_lock(void) { assert(lock_depth++==0); return true; }
static void dl_camera_give_lifecycle_lock(void) { assert(--lock_depth==0); }
static int lisa_camera_set_reg(void *dev,int reg,int mask,int value) {
    (void)dev; ++writes;
    if (writes==fail_at) return -1;
    if(reg==0xfe) page=value; else regs[page][reg]=(regs[page][reg]&~mask)|(value&mask);
    return 0;
}
static int lisa_camera_get_reg(void *dev,int reg,int mask) { (void)dev;return regs[page][reg]&mask; }
static int dl_camera_exposure_read_locked(dl_camera_exposure_state_t *out) { (void)out; return -1; }
static int dl_camera_exposure_apply_locked(bool enabled,uint16_t lines,uint16_t *applied) {
    (void)enabled; (void)lines; (void)applied; return -1;
}
static bool palm_ready, capturing, waiting, frame_credit, result_error;
static unsigned measure_window_lost_count;
static uint32_t candidate_frame, frame;
static void *results;
static int algorithm_mode, state;
static int palm_service_stop(void) { return 0; }
static void bio_templates_invalidate(int type) { (void)type; }
static void demo_camera_prefetch(bool enabled) { (void)enabled; }
static void xQueueReset(void *queue) { (void)queue; }
static void status_event(int error) { (void)error; }
static void demo_tuning_reset(void) {}
static uint32_t session=1;
static int demo_tuning_camera_started(uint32_t value) { assert(value==session); return 0; }
static void demo_tuning_suspend(void) {}
static bool session_ok=true;
static bool session_valid(void) { return session_ok; }
static unsigned light=100;
static int demo_light(unsigned value) { (void)value; return 0; }
static bool demo_has_light(void) { return true; }
static void camera_event(void) {}
static uint32_t demo_get32(const void *data) { uint32_t value; memcpy(&value,data,4); return value; }
static struct {
    uint32_t frame_index;
    int engine_error;
    bool has_face;
    struct { int x,y,w,h; } face_rect;
} result;
static struct {
    bool has_palm;
    struct { int x,y,w,h; } palm_rect;
} palm_result;
static int fd_service_wait_idle(unsigned timeout) { (void)timeout; return 0; }
typedef uint32_t TickType_t;
#define pdMS_TO_TICKS(x) (x)
#define LISA_LOGE(...) ((void)0)
static uint32_t tick=1;
static uint32_t xTaskGetTickCount(void) { return tick; }
static void vTaskDelay(uint32_t delay) { tick+=delay; }
#define portTICK_PERIOD_MS 1
static __attribute__((unused)) uint32_t pipeline_now_us(void) { return 1; }
'''
        begin = source.index('static const dl_camera_control_info_t s_control_defaults[]')
        harness += '\n' + source[begin:source.index('};', begin) + 2]
        harness += '\n' + source[source.index('static dl_camera_metering_state_t s_metering;'):source.index('static int dl_camera_gc0328_measure_window_write_locked')].replace('static void metering_lifecycle', 'static __attribute__((unused)) void metering_lifecycle')
        harness += '\n#endif\n'
        harness += '\ntypedef struct { uint32_t row_clocks, frame_rows, clock_div, min_vblank; } dl_camera_gc0328_timing_t;\n'
        harness += '\nstatic const uint32_t s_gc0328_fps_targets[]={24,20,15,12,10,8,6,5,4,3,2,1};\n'
        harness += '\ntypedef struct { uint16_t page, reg; uint32_t value; } linked_reg_t;\n'
        harness += '\nstatic int dl_camera_control_index(uint32_t id);\n'
        for name in ('exposure_limit', 'dl_camera_actual_xclk', 'dl_camera_gc0328_calc_timing',
                     'dl_camera_gc0328_timing_locked', 'dl_camera_gc0328_default_fps',
                     'dl_camera_get_actual_xclk',
                     'dl_camera_reg_read_locked', 'gc0328_linked_verify_locked', 'gc0328_linked_locked', 'dl_camera_set_frame_rate', 'dl_camera_gc0328_measure_window_write_locked',
                     'dl_camera_gc0328_measure_window_defaults',
                     'dl_camera_gc0328_measure_window_restore_locked', 'dl_camera_u8_clamp',
                     'dl_camera_gc0328_rect_values', 'measure_window_apply', 'dl_camera_measure_window_apply_values',
                     'dl_camera_measure_window_apply_rect', 'dl_camera_measure_window_enabled',
                     'dl_camera_reg_write_locked', 'dl_camera_measure_window_restore_default',
                     'dl_camera_measure_window_set_enabled',
                     'dl_camera_control_index', 'dl_camera_control_count',
                     'dl_camera_gc0328_set_control', 'dl_camera_set_control',
                     'dl_camera_reset_controls', 'dl_camera_apply_controls',
                     'dl_camera_gc0328_apply_tuning_locked'):
            harness += '\n' + function(source, name)
        harness += r'''
static int demo_camera_start(void) {
    if (s_dl_camera.running) return 0;
    s_dl_camera.running=true;
    return s_dl_camera.measure_window_enabled ? dl_camera_gc0328_measure_window_restore_locked() : 0;
}
static int demo_camera_stop(void) { s_dl_camera.running=false; return 0; }
'''
        for name in ('measure_window_reset', 'measure_window_restore_no_target',
                     'measure_window_update', 'discard_results', 'camera_stop',
                     'camera_start', 'stop_palm_algorithm'):
            harness += '\n' + function(main, name)
        begin = main.index('    case CMD_SET_MEASURE_WINDOW:')
        end = main.index('    case CMD_GET_CAMERA_FPS:', begin)
        harness += r'''
static unsigned set_measure_window(uint32_t enabled) {
    struct { uint32_t data[1]; } command={{enabled}}, *c=&command;
    unsigned ret=DEMO_OK;
    switch (CMD_SET_MEASURE_WINDOW) {
'''
        harness += main[begin:end] + '\n    }\n    return ret;\n}\n'
        harness += r'''
static int stop(unsigned reason) {
    (void)reason;
    measure_window_restore_no_target();
    state=DEMO_STOPPED;
    waiting=false;
    return 0;
}
'''
        # Execute the production result acceptance/measurement prefixes; USB,
        # brightness analysis and registration after profile_result are unrelated.
        harness += function(main, 'process_result').split('    profile_result(1);')[0] + '}\n'
        harness += function(main, 'process_palm_result').split('    profile_result(2);')[0] + '    (void)out;\n}\n'
        harness += r'''
int main(void) {
    int x=400,y=200,w=160,h=120;
    assert(demo_metering_rect(&x,&y,&w,&h,640,480));
    assert(x==400 && y==200 && w==160 && h==120);
    uint8_t a[8],b[8];
    dl_camera_gc0328_rect_values(x,y,w,h,a);
    dl_camera_gc0328_rect_values(400,200,160,120,b);
    assert(memcmp(a,b,8)==0);
    /* Big window: target center (480,260), 1.5x size (240,180). */
    assert(a[0]==90 && a[1]==85 && a[2]==150 && a[3]==175);
    assert(a[4]==20 && a[5]==15 && a[6]==40 && a[7]==30);
    dl_camera_gc0328_rect_values(0,0,640,480,b);
    assert(b[0]==0 && b[1]==0 && b[2]==160 && b[3]==240);
    assert(b[4]==80 && b[5]==60 && b[6]==160 && b[7]==120);
    dl_camera_gc0328_rect_values(600,450,40,30,b);
    assert(b[0]==147 && b[1]==221 && b[2]==160 && b[3]==240);
    dl_camera_gc0328_rect_values(101,101,5,5,b);
    assert(b[0]==24 && b[1]==49 && b[2]==27 && b[3]==54);
    assert(b[4]==0 && b[5]==0 && b[6]==1 && b[7]==1);
    /* Quantize dimensions before halving, including odd register values. */
    dl_camera_gc0328_rect_values(100,100,167,127,b);
    assert(b[4]==20 && b[5]==15 && b[6]==41 && b[7]==31);
    dl_camera_gc0328_rect_values(0,0,3,3,b);
    assert(b[4]==0 && b[5]==0 && b[6]==0 && b[7]==0);
    assert(dl_camera_measure_window_apply_rect(-1,0,10,10)!=0 && writes==0);
    assert(dl_camera_measure_window_apply_rect(639,479,2,2)!=0 && writes==0);
    assert(dl_camera_measure_window_apply_rect(0,0,INT32_MAX,INT32_MAX)!=0 && writes==0);
    x=700;y=0;w=10;h=10;assert(!demo_metering_rect(&x,&y,&w,&h,640,480));
    s_dl_camera.initialized=true;s_dl_camera.running=true;
    s_dl_camera.camera_dev=&regs;s_dl_camera.measure_window_enabled=true;
    s_dl_camera.config.xclk_freq_hz=12000000;s_dl_camera.frame_rate=12;
    assert(dl_camera_gc0328_default_fps(8000000)==8);
    assert(dl_camera_gc0328_default_fps(12000000)==12);
    assert(dl_camera_gc0328_default_fps(24000000)==24);
    assert(dl_camera_set_frame_rate(24)!=0 && s_dl_camera.frame_rate==12 && writes==0);
    fail_at=3;assert(dl_camera_set_frame_rate(10)!=0 && s_dl_camera.frame_rate==12);
    fail_at=0;assert(dl_camera_set_frame_rate(10)==0 && s_dl_camera.frame_rate==10);
    assert(regs[0][7]==0 && regs[0][8]==112);
    /* Runtime HB, window and sensor clock-divider changes affect VB. */
    s_dl_camera.driver_ready=true;
    regs[0][5]=1;regs[0][6]=50;regs[0][0x11]=42;
    regs[0][0xf]=2;regs[0][0x10]=136;regs[0][0xd]=1;regs[0][0xe]=232;
    regs[0][0x12]=4;regs[0][0x13]=4;
    assert(dl_camera_set_frame_rate(10)==0 && regs[0][8]==112);
    regs[0][5]=2;regs[0][6]=250; /* HB=762; row=1456 */
    assert(dl_camera_set_frame_rate(10)!=0 && s_dl_camera.frame_rate==10);
    assert(dl_camera_set_frame_rate(6)==0);
    assert(((regs[0][7]<<8)|regs[0][8])==199);
    regs[0][5]=1;regs[0][6]=50;regs[0][0xfa]=0x11;
    assert(dl_camera_set_frame_rate(10)!=0);
    assert(dl_camera_set_frame_rate(6)==0 && regs[0][8]==12);
    regs[0][0xfa]=0;regs[0][0xe]=200; /* height=456 */
    assert(dl_camera_set_frame_rate(10)==0 && regs[0][8]==144);
    s_dl_camera.driver_ready=false;
    /* Unconfigured products retain the sensor default. The demo overrides it
     * before camera startup, using the same values as its no-target branch. */
    assert(dl_camera_gc0328_measure_window_restore_locked()==0);
    assert(memcmp(s_dl_camera.measure_window,s_gc0328_measure_window_default,8)==0);
    s_dl_camera.config.has_measure_window_default=true;
    memcpy(s_dl_camera.config.measure_window_default,s_no_target_window,8);
    s_dl_camera.measure_window_valid=false; /* Same invalidation as camera startup. */
    assert(dl_camera_gc0328_measure_window_restore_locked()==0);
    assert(memcmp(s_dl_camera.measure_window,s_no_target_window,8)==0);
    assert(s_metering.source==DL_METER_FIXED);
    for(int i=0;i<8;++i) assert(regs[1][6+i]==s_no_target_window[i]);
    assert(dl_camera_measure_window_apply_rect(40,40,80,80)==0);
    int n=writes;
    assert(dl_camera_measure_window_apply_rect(40,40,80,80)==0 && writes==n);
    uint32_t readback;
    assert(dl_camera_reg_write_locked(1,6,200,&readback)==0);
    assert(!s_dl_camera.measure_window_valid);
    assert(dl_camera_measure_window_apply_rect(40,40,80,80)==0 && regs[1][6]!=200);
    fail_at=writes+4;
    assert(dl_camera_measure_window_apply_rect(50,50,80,80)!=0);
    assert(!s_dl_camera.measure_window_valid);
    fail_at=0;n=writes;
    assert(dl_camera_measure_window_apply_rect(40,40,80,80)==0 && writes>n);
    /* Only the fifth consecutive accepted no-target result restores the window. */
    /* GC0328C datasheet p.30, P1:0x06..0x0d, not the old centered profile. */
    const uint8_t no_target[]={0x08,0x06,0xa8,0xf4,0x32,0x28,0x64,0x50};
    state=DEMO_RUNNING;capturing=true;n=writes;
    for(unsigned i=1;i<DEMO_METERING_LOST_LIMIT;++i) {
        measure_window_update(0,0,0,0,false);
        assert(measure_window_lost_count==i && writes==n);
    }
    measure_window_update(0,0,0,0,false);
    for(int i=0;i<8;++i) assert(regs[1][6+i]==no_target[i]);
    assert(page==0 && lock_depth==0 && measure_window_lost_count==5);
    n=writes;
    for(unsigned i=0;i<100000;++i) measure_window_update(0,0,0,0,false);
    assert(writes==n && measure_window_lost_count==5);
    assert(dl_camera_measure_window_apply_values(NULL,8)!=0 && writes==n);
    assert(dl_camera_measure_window_apply_values(no_target,7)!=0 && writes==n);
    measure_window_update(400,200,160,120,true);
    assert(memcmp(s_dl_camera.measure_window,a,8)==0 && !measure_window_lost_count);
    n=writes;
    for(unsigned round=0;round<2;++round) {
        for(unsigned i=0;i<4;++i) measure_window_update(0,0,0,0,false);
        measure_window_update(400,200,160,120,true);
        assert(!measure_window_lost_count && writes==n);
    }
    for(unsigned i=1;i<=5;++i) {
        measure_window_update(700,0,10,10,true); /* Invalid geometry also counts. */
        assert(measure_window_lost_count==i);
        if(i<5) assert(writes==n);
    }
    assert(memcmp(s_dl_camera.measure_window,no_target,8)==0);
    measure_window_update(290,220,60,40,true);
    const uint8_t minimum[]={56,90,104,150,16,10,32,20};
    assert(memcmp(s_dl_camera.measure_window,minimum,8)==0);
    for(unsigned i=0;i<4;++i) measure_window_update(0,0,0,0,false);
    assert(set_measure_window(0)==0 && !measure_window_lost_count);
    assert(dl_camera_reg_write_locked(1,6,0x33,&readback)==0);
    n=writes;
    for(unsigned i=0;i<10;++i) measure_window_update(0,0,0,0,false);
    measure_window_update(400,200,160,120,true);
    measure_window_restore_no_target();
    assert(writes==n && regs[1][6]==0x33 && !measure_window_lost_count);
    assert(set_measure_window(1)==0 && !measure_window_lost_count);
    assert(memcmp(s_dl_camera.measure_window,no_target,8)==0);
    measure_window_update(400,200,160,120,true);
    /* A default write failing on the fifth loss retries on the very next result. */
    for(unsigned i=0;i<4;++i) measure_window_update(0,0,0,0,false);
    fail_at=writes+4;measure_window_update(0,0,0,0,false);
    assert(!s_dl_camera.measure_window_valid && page==0 && lock_depth==0 && measure_window_lost_count==5);
    fail_at=0;measure_window_update(0,0,0,0,false);
    assert(memcmp(s_dl_camera.measure_window,no_target,8)==0);
    fail_at=writes+4;measure_window_update(290,220,60,40,true);
    assert(!s_dl_camera.measure_window_valid && !measure_window_lost_count);
    fail_at=0;measure_window_update(290,220,60,40,true);
    assert(memcmp(s_dl_camera.measure_window,minimum,8)==0);
    /* Static images and inactive capture neither write nor accumulate loss. */
    for(unsigned i=0;i<4;++i) measure_window_update(0,0,0,0,false);
    state=DEMO_STATIC;n=writes;
    for(unsigned i=0;i<10;++i) measure_window_update(0,0,0,0,false);
    measure_window_update(400,200,160,120,true);
    assert(!measure_window_lost_count && writes==n);
    state=DEMO_RUNNING;capturing=false;
    measure_window_update(0,0,0,0,false);
    measure_window_update(400,200,160,120,true);
    assert(!measure_window_lost_count && writes==n);
    capturing=true;
    /* Clearing a session, stopping or restarting a camera resets the count. */
    for(unsigned i=0;i<4;++i) measure_window_update(0,0,0,0,false);
    discard_results();
    assert(!measure_window_lost_count);
    measure_window_update(0,0,0,0,false);
    assert(measure_window_lost_count==1 && writes==n);
    assert(camera_stop()==0 && !measure_window_lost_count && !capturing);
    assert(memcmp(s_dl_camera.measure_window,no_target,8)==0);
    assert(camera_start()==0 && !measure_window_lost_count && capturing);
    measure_window_update(400,200,160,120,true);
    for(unsigned i=0;i<4;++i) measure_window_update(0,0,0,0,false);
    assert(camera_start()==0 && !measure_window_lost_count);
    /* Even a disable/re-enable pair with no result between them resets state. */
    for(unsigned i=0;i<4;++i) measure_window_update(0,0,0,0,false);
    assert(set_measure_window(0)==0 && set_measure_window(1)==0);
    assert(!measure_window_lost_count);
    /* Both real result entrypoints reject duplicate/stale callbacks. */
    algorithm_mode=1;frame=42;result.frame_index=frame;waiting=true;
    process_result();
    assert(!waiting && measure_window_lost_count==1);
    process_result();
    assert(measure_window_lost_count==1);
    waiting=true;result.frame_index=41;process_result();
    assert(waiting && measure_window_lost_count==1);
    result.frame_index=frame;session_ok=false;process_result();
    assert(waiting && measure_window_lost_count==1);
    session_ok=true;result.engine_error=-1;result.has_face=true;
    result.face_rect.x=400;result.face_rect.y=200;result.face_rect.w=160;result.face_rect.h=120;
    n=writes;process_result();
    assert(!measure_window_lost_count && state==DEMO_STOPPED && writes==n);
    result.engine_error=0;state=DEMO_REGISTERING;waiting=true;process_result();
    assert(!waiting && !measure_window_lost_count && !memcmp(s_dl_camera.measure_window,a,8));
    state=DEMO_RUNNING;algorithm_mode=2;waiting=true;process_palm_result();
    assert(!waiting && measure_window_lost_count==1);
    process_palm_result();
    assert(measure_window_lost_count==1);
    waiting=true;algorithm_mode=1;process_palm_result();
    assert(waiting && measure_window_lost_count==1);
    algorithm_mode=2;session_ok=false;process_palm_result();
    assert(waiting && measure_window_lost_count==1);
    session_ok=true;palm_result.has_palm=true;
    palm_result.palm_rect.x=290;palm_result.palm_rect.y=220;palm_result.palm_rect.w=60;palm_result.palm_rect.h=40;
    process_palm_result();
    assert(!waiting && !measure_window_lost_count && !memcmp(s_dl_camera.measure_window,minimum,8));
    for(unsigned i=0;i<4;++i) measure_window_update(0,0,0,0,false);
    algorithm_mode=2;
    assert(stop_palm_algorithm()==0 && state==DEMO_STOPPED && !measure_window_lost_count);
    for(int i=0;i<8;++i) assert(regs[1][6+i]==no_target[i]);
    n=writes;measure_window_restore_no_target();assert(writes==n);
    /* Disable leaves manual registers alone; re-enable restores product fallback. */
    assert(dl_camera_measure_window_set_enabled(false)==0);
    assert(dl_camera_reg_write_locked(1,6,0x33,&readback)==0);
    assert(dl_camera_measure_window_set_enabled(true)==0);
    for(int i=0;i<8;++i) assert(regs[1][6+i]==no_target[i]);
    assert(s_metering.source==DL_METER_FIXED);
    /* Offline restore and a subsequent camera restart use the same fallback. */
    s_dl_camera.running=false;n=writes;
    assert(dl_camera_measure_window_restore_default()==0 && writes==n);
    assert(memcmp(s_dl_camera.measure_window,no_target,8)==0);
    s_dl_camera.running=true;s_dl_camera.measure_window_valid=false;
    assert(dl_camera_gc0328_measure_window_restore_locked()==0);
    for(int i=0;i<8;++i) assert(regs[1][6+i]==no_target[i]);
    assert(dl_camera_set_control(DL_CAMERA_CONTROL_BRIGHTNESS,1)==0);
    assert(s_dl_camera.gc0328_brightness==0x20);
    assert(dl_camera_apply_controls(s_dl_camera.camera_dev)==0);
    assert(dl_camera_gc0328_apply_tuning_locked()==0 && regs[0][0xd5]==0x20);
    assert(dl_camera_reg_write_locked(0,0xd5,0x17,&readback)==0);
    assert(dl_camera_apply_controls(s_dl_camera.camera_dev)==0);
    assert(dl_camera_gc0328_apply_tuning_locked()==0 && regs[0][0xd5]==0x17);
    assert(dl_camera_reset_controls()==0 && s_dl_camera.gc0328_brightness==0);
    assert(dl_camera_apply_controls(s_dl_camera.camera_dev)==0);
    assert(dl_camera_gc0328_apply_tuning_locked()==0 && regs[0][0xd5]==0);
    fail_at=writes+2;
    assert(dl_camera_set_control(DL_CAMERA_CONTROL_BRIGHTNESS,1)!=0);
    assert(s_dl_camera.gc0328_brightness==0);
    assert(lock_depth==0);
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as directory:
            c = Path(directory) / 'camera.c'
            exe = Path(directory) / 'camera.exe'
            c.write_text(harness)
            subprocess.run([cc, '-std=c11', '-Wall', '-Wextra', '-Werror',
                            '-fsanitize=address,undefined',
                            '-I', str(ROOT / 'apps/smart-door-lock-algo-demo/src'),
                            '-I', str(ROOT / 'src/category/smart-door-lock/camera'),
                            str(c), '-o', str(exe)], check=True)
            subprocess.run([str(exe)], check=True, timeout=10)
