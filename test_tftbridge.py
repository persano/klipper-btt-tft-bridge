# Self-check for fan/M117 reporting: python test_tftbridge.py
import os, sys, tempfile, time, types, unittest
sys.modules['serial'] = types.ModuleType('serial')
import tftbridge

class Obj:
    def __init__(self, st): self.st = st
    def get_status(self, t): return self.st

b = tftbridge.TftBridge.__new__(tftbridge.TftBridge)
sent = []
b._send = sent.append
b.reactor = types.SimpleNamespace(monotonic=lambda: 0.)
fan, ds = Obj({'speed': 0.5}), Obj({'message': 'Hello'})
b.printer = types.SimpleNamespace(
    lookup_object=lambda n, d=None: {'fan': fan, 'display_status': ds}.get(n, d))
b.fan_sent, b.msg_sent = None, ''
b._report_fan_and_message()
b._report_fan_and_message()  # unchanged -> nothing new
assert sent == ['M106 P0 S128\r\n', 'echo:Hello\r\n'], sent
fan.st['speed'] = 0
b._report_fan_and_message()
assert sent[-1] == 'M106 P0 S0\r\n', sent
print('ok')

# progress: 50% of the file after 600 s printing -> 600 s (10 min) left
ps = Obj({'print_duration': 600.})
b.printer.lookup_object = lambda n, d=None: {'print_stats': ps}.get(n, d)
b.progress_sent = None
sent.clear()
b._report_progress('printing', 50, 100)
b._report_progress('printing', 50, 100)  # unchanged -> no resend
assert sent == ['//action:notification Data Left 50/100\r\n'
                '//action:notification Time Left 00h10m00s\r\n'], sent
b._report_progress('paused', 50, 100)
assert b.progress_sent is None
print('ok progress')

# Marlin -> Klipper translations of commands the TFT menus emit
t = tftbridge.TftBridge.__new__(tftbridge.TftBridge)
t.selected_vsd_file = None
t.reactor = types.SimpleNamespace(monotonic=lambda: 0.)
t.expect = {}
t.printer = types.SimpleNamespace(
    lookup_object=lambda n, d=None: {'print_stats': Obj({'state': 'standby'})}.get(n, d))
for line, want in [
        ('M290 Z0.05', 'SET_GCODE_OFFSET Z_ADJUST=0.050 MOVE=1'),
        ('M280 P0 S10', 'BLTOUCH_DEBUG COMMAND=pin_down'),
        ('M280 P0 S90', 'BLTOUCH_DEBUG COMMAND=pin_up'),
        ('M280 P1 S90', ''), ('M401', 'BLTOUCH_DEBUG COMMAND=pin_down'),
        ('M401 H', ''), ('M48', 'PROBE_ACCURACY'),
        ('M303 E-1 S60 C8', 'PID_CALIBRATE HEATER=heater_bed TARGET=60'),
        ('M303 E0 S200', 'PID_CALIBRATE HEATER=extruder TARGET=200'),
        ('M900 K0.05', 'SET_PRESSURE_ADVANCE ADVANCE=0.0500'),
        ('M204 P1500', 'SET_VELOCITY_LIMIT ACCEL=1500'),
        ('M204 S2000', 'SET_VELOCITY_LIMIT ACCEL=2000'),
        ('M205 X8', 'SET_VELOCITY_LIMIT SQUARE_CORNER_VELOCITY=8.00'),
        ('M207 S0.8 F1800 Z0.2', 'SET_RETRACTION RETRACT_LENGTH=0.80 RETRACT_SPEED=30.00 Z_HOP=0.20'),
        ('M500', 'SAVE_CONFIG'),
        ('RESTART', 'RESTART'),
        ('FIRMWARE_RESTART', 'FIRMWARE_RESTART'),
        ('M24', 'M24'),
        ('M104 S200', None)]:
    got = t._translate(line.split()[0], line)
    assert got == want, (line, got)
t.printer = types.SimpleNamespace(
    lookup_object=lambda n, d=None: {'print_stats': Obj({'state': 'paused'})}.get(n, d))
assert t._translate('M24', 'M24') == 'RESUME'
t.printer = types.SimpleNamespace(
    lookup_object=lambda n, d=None: {'print_stats': Obj({'state': 'standby'})}.get(n, d))
t.selected_vsd_file = 'test.gcode'
assert t._translate('M24', 'M24') == 'SDCARD_PRINT_FILE FILENAME="test.gcode"'
assert 'M203' in tftbridge.QUIET_ACK
assert 'M204' not in tftbridge.QUIET_ACK
assert 'M205' not in tftbridge.QUIET_ACK
assert 'M207' not in tftbridge.QUIET_ACK
assert 'M500' not in tftbridge.QUIET_ACK
print('ok translate')


class _FakeReactor:
    NEVER = 9999999999.

    def __init__(self):
        self.now = 1000.

    def monotonic(self):
        return self.now

    def register_timer(self, cb):
        return cb

    def update_timer(self, timer, when):
        pass


class _FakeGcode:
    def __init__(self):
        self.ready_gcode_handlers = {}
        self.output_handlers = []
        self.scripts = []

    def register_command(self, cmd, func, desc=None):
        if cmd in self.ready_gcode_handlers:
            raise Exception("gcode command %s already registered" % cmd)
        self.ready_gcode_handlers[cmd] = func

    def register_output_handler(self, cb):
        self.output_handlers.append(cb)

    def respond(self, msg):
        for cb in self.output_handlers:
            cb(msg)

    def run_script(self, script):
        self.scripts.append(script)
        if script.startswith('SDCARD_PRINT_FILE'):
            self.respond('File opened:x.gcode Size:10')
            self.respond('File selected')
        self.respond('ok')


class _FakeStatus:
    def __init__(self, **st):
        self.st = st

    def get_status(self, eventtime):
        return self.st


class _FakeVsd(_FakeStatus):
    def __init__(self, dirname):
        _FakeStatus.__init__(self, file_position=0, file_size=0)
        self.sdcard_dirname = dirname


class _FakePrinter:
    def __init__(self, reactor, gcode):
        self.reactor = reactor
        self.objects = {'gcode': gcode}

    def get_reactor(self):
        return self.reactor

    def lookup_object(self, name, default=None):
        return self.objects.get(name, default)

    def register_event_handler(self, event, cb):
        pass


class _FakeConfig:
    def __init__(self, printer, **opts):
        self.printer = printer
        self.opts = dict(tft_device='/dev/null', **opts)

    def get_printer(self):
        return self.printer

    def get(self, key, default=None):
        return self.opts.get(key, default)

    def getint(self, key, default=None, minval=None):
        return int(self.opts.get(key, default))

    def getfloat(self, key, default=None, above=None):
        return float(self.opts.get(key, default))

    def getboolean(self, key, default=None):
        return bool(self.opts.get(key, default))


class _FakeSerial:
    def __init__(self):
        self.out = b''

    def write(self, data):
        self.out += data

    def flush(self):
        pass


class SdBrowserTests(unittest.TestCase):
    def setUp(self):
        self.reactor = _FakeReactor()
        self.gcode = _FakeGcode()
        self.printer = _FakePrinter(self.reactor, self.gcode)
        self.ps = _FakeStatus(state='standby', filename='', info={})
        self.printer.objects.update({
            'print_stats': self.ps,
            'extruder': _FakeStatus(temperature=210.04, target=210.),
            'heater_bed': _FakeStatus(temperature=60.0, target=60.),
            'toolhead': _FakeStatus(extruder='extruder'),
            'gcode_move': _FakeStatus(
                gcode_position=[1., 2., 3., 4.],
                speed_factor=1., extrude_factor=1.),
        })
        self.tmp = tempfile.TemporaryDirectory()
        self.printer.objects['virtual_sdcard'] = _FakeVsd(self.tmp.name)
        self.bridge = tftbridge.TftBridge(_FakeConfig(self.printer))
        self.gcode.register_output_handler(self.bridge._relay_klipper_output)
        self.bridge.tft = _FakeSerial()
        self.bridge.fan_sent = None
        self.bridge.msg_sent = ''
        self.bridge.progress_sent = None

    def tearDown(self):
        self.tmp.cleanup()

    def make_file(self, rel, size=10, age=0):
        path = os.path.join(self.tmp.name, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as f:
            f.write(b'G1\n' * size)
        t = time.time() - age
        os.utime(path, (t, t))

    def send(self, *lines):
        self.bridge.tft.out = b''
        for line in lines:
            self.bridge._classify(line.encode())
        self.bridge._pump()
        return self.bridge.tft.out.decode()

    def tick(self, state=None):
        if state is not None:
            self.ps.st['state'] = state
        self.bridge.tft.out = b''
        self.reactor.now += 1.
        self.bridge._printwatch_event(self.reactor.now)
        return self.bridge.tft.out.decode()

    def test_list_newest_first_with_subdirs_and_spaces(self):
        self.make_file('old.gcode', age=300)
        self.make_file('sub/My Part.gcode', age=100)
        self.make_file('newest.gco', age=0)
        out = self.send('M20')
        body = out.split('\r\n')
        self.assertEqual(body[0], 'Begin file list')
        lines = body[1:-3]
        self.assertEqual(
            [line.rsplit(' /', 1)[1] for line in lines],
            ['newest.gco', 'sub/My Part.gcode', 'old.gcode'])
        self.assertTrue(any('sub/MYPA' in line for line in lines))
        self.assertTrue(out.endswith('End file list\r\nok\r\n'))
        self.assertEqual(out.count('\r\nok\r\n'), 1)

    def test_list_long_names(self):
        self.make_file('sub/My Part.gcode')
        out = self.send('M20 L')
        self.assertIn(' /sub/My Part.gcode\r\n', out)

    def test_list_skips_unopenable_names(self):
        self.make_file('ok.gcode')
        self.make_file('upper.GCODE')
        self.make_file('semi;colon.gcode')
        self.make_file('.hidden/x.gcode')
        self.make_file('notes.txt')
        self.make_file('caf\u00e9.gcode')
        if os.name != 'nt':
            self.make_file('star*.gcode')
        out = self.send('M20')
        self.assertIn(' /ok.gcode\r\n', out)
        for bad in ('upper', 'semi', 'star', 'hidden', 'notes', 'caf'):
            self.assertNotIn(bad, out)

    def test_list_stays_under_tft_buffer(self):
        for i in range(400):
            self.make_file('file_with_a_fairly_long_name_%03d.gcode' % i,
                           size=1)
        out = self.send('M20')
        self.assertLessEqual(len(out), tftbridge._M20_MAX_BYTES)
        self.assertTrue(out.endswith('End file list\r\nok\r\n'))

    def test_select_and_start_single_ok_each(self):
        self.make_file('sub/My Part.gcode')
        self.send('M20')
        out = self.send('M23 sub/MYPA0001.GCO')
        self.assertEqual(out, 'File opened: sub/My Part.gcode Size: 30\r\n'
                              'File selected\r\nok\r\n')
        self.assertEqual(self.gcode.scripts, [])
        out = self.send('M24')
        self.assertEqual(
            self.gcode.scripts,
            ['SDCARD_PRINT_FILE FILENAME="sub/My Part.gcode"'])
        self.assertEqual(out, 'ok\r\n')

    def test_select_without_prior_list(self):
        self.make_file('a b.gcode')
        out = self.send('M23 /a_b.gcode')
        self.assertTrue(out.startswith('File opened: a b.gcode Size: 30'))

    def test_select_missing_file(self):
        out = self.send('M23 nope.gcode')
        self.assertEqual(out, 'open failed, File: nope.gcode.\r\nok\r\n')
        self.send('M24')
        self.assertEqual(self.gcode.scripts, ['M24'])

    def test_select_refused_while_printing(self):
        self.make_file('a.gcode')
        self.ps.st['state'] = 'printing'
        self.assertTrue(self.send('M23 a.gcode').startswith('open failed'))

    def test_select_rejects_path_outside_list(self):
        out = self.send('M23 ../outside.gcode')
        self.assertTrue(out.startswith('open failed'))

    def test_tft_started_print_not_announced_again(self):
        self.make_file('a.gcode')
        self.send('M23 a.gcode', 'M24')
        out = self.tick('printing')
        self.assertNotIn('File opened', out)
        self.assertNotIn('print_file', out)

    def test_host_started_print_prefetches_thumbnail(self):
        self.ps.st['filename'] = 'host print.gcode'
        out = self.tick('printing')
        self.assertIn('File opened: host print.gcode Size: 0\r\n', out)
        self.assertIn('//bridge:print_file:%s\r\n'
                      % 'host print.gcode'.encode('utf-8').hex(), out)

    def test_m21_m22(self):
        self.assertEqual(self.send('M21'), 'echo:SD card ok\r\nok\r\n')
        self.assertEqual(self.send('M22'), 'ok\r\n')
        del self.printer.objects['virtual_sdcard']
        self.assertEqual(self.send('M21'), 'echo:No SD card\r\nok\r\n')


if __name__ == '__main__':
    unittest.main()
