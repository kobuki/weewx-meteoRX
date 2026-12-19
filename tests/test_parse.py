#!/usr/bin/env python3
"""Offline exercise of the meteoRX parser.  Requires weewx on the PYTHONPATH.

Builds CRC-valid Davis packets, wraps them in the receiver's 10-byte raw line
format, and runs them through Meteostick.parse_readings.  No hardware needed.

    PYTHONPATH=~/weewx-data/bin python3 test_parse.py
"""

import sys

from weewx.crc16 import crc16
from user.meteostick import Meteostick, MeteostickDriver

FAILURES = []


def check(label, cond, detail=''):
    if cond:
        print("  ok   %s %s" % (label, detail))
    else:
        print("  FAIL %s %s" % (label, detail))
        FAILURES.append(label)


def make_line(body6, channel, rssi=-65, ts_last=2562444, repeater=False, fei=None):
    """body6: the 6 payload bytes; byte 0 carries the message type in its high
    nibble.  Returns a raw 10-byte-format 'I' line with a valid Davis CRC."""
    data = bytearray(body6)
    assert len(data) == 6
    data[0] = (data[0] & 0xF0) | ((channel - 1) & 0x7)
    if repeater:
        # wire layout: 6 data bytes, crc, then the repeater id.  the crc is
        # computed over data + repeater id, which is why the driver swaps
        # [6:8] with [8:10] before checking it.
        rpt_id = bytearray([0x51, 0x52])
        crc = crc16(data + rpt_id)
        full = data + bytearray([(crc >> 8) & 0xff, crc & 0xff]) + rpt_id
    else:
        crc = crc16(data)
        full = data + bytearray([(crc >> 8) & 0xff, crc & 0xff]) + bytearray([0xff, 0xff])
    fields = ['I', '100'] + ['%02X' % b for b in full] + ['0', str(rssi), str(ts_last)]
    if fei is not None:
        fields.append(str(fei))
    return ' '.join(fields)


def main():
    stick = Meteostick(port='/dev/null', iss_channel=1, anemometer_channel=2,
                       leaf_soil_channel=3, temp_hum_1_channel=4,
                       solar_channel=-1, uv_channel=-1)
    rpt = 0.2

    print("wind + rain-rate (msg type 5), iss channel 1")
    line = make_line([0x50, 0x20, 0x30, 0xFF, 0x71, 0x00], channel=1)
    d = stick.parse_readings(line, rpt)
    check('channel', d.get('channel') == 1, d.get('channel'))
    check('wind_speed present', 'wind_speed' in d, d.get('wind_speed'))
    check('wind_dir present', 'wind_dir' in d, d.get('wind_dir'))
    check('rain_rate present', 'rain_rate' in d, d.get('rain_rate'))
    check('rf_signal', d.get('rf_signal') == -65, d.get('rf_signal'))

    print("wind speed correction (raw mph, degrees -> mph)")
    ec = Meteostick.calc_wind_speed_ec
    for raw_mph, deg, want in ((30, 0, 31), (100, 167, 116), (40, 196, 36), (20, 175, 22), (200, 183, 184),
                               (79, 92, 81), (80, 92, 82), (0, 167, 0), (255, 0, 255), (255, 167, 255)):
        check('%d mph at %d deg -> %d' % (raw_mph, deg, want), ec(raw_mph, deg) == want, ec(raw_mph, deg))

    print("Vantage Vue (station_type vue), payloads from a Vue ISS")
    vue = Meteostick(port='/dev/null', iss_channel=1, station_type='vue', solar_channel=-1, uv_channel=-1)
    dv = Meteostick.calc_wind_dir_vue
    for raw9, want in ((0, 360), (1, 1), (256, 180), (511, 359), (190, 134)):
        check('vue raw9 %d -> %d deg' % (raw9, want), dv(raw9) == want, dv(raw9))
    d = vue.parse_readings(make_line([0x24, 0x01, 0x5F, 0xCE, 0x83, 0x08], channel=1), rpt)
    check('vue wind uses byte 4 bit 1 (raw9 191)', d.get('wind_dir') == 134, d.get('wind_dir'))
    check('vue wind speed uncorrected', abs(d.get('wind_speed', 0) - 0.44704) < 1e-4, d.get('wind_speed'))
    check('vue supercap 826 / 300', abs(d.get('supercap_volt', 0) - 826 / 300.0) < 1e-9, d.get('supercap_volt'))
    d = vue.parse_readings(make_line([0x74, 0x00, 0xB4, 0x5C, 0x43, 0x00], channel=1), rpt)
    check('vue solar cell 369 / 300', abs(d.get('solar_power', 0) - 369 / 300.0) < 1e-9, d.get('solar_power'))
    d = vue.parse_readings(make_line([0x64, 0x01, 0x3C, 0x00, 0x43, 0x01], channel=1), rpt)
    check('vue type 6 (00 43) gives no solar radiation', 'solar_radiation' not in d, d.get('solar_radiation'))
    d = stick.parse_readings(make_line([0x64, 0x01, 0x3C, 0x00, 0x43, 0x01], channel=1), rpt)
    check('vp2 type 6 (00 43) still decoded', 'solar_radiation' in d, d.get('solar_radiation'))
    d = vue.parse_readings(make_line([0x44, 0x01, 0x3C, 0x12, 0x45, 0x00], channel=1), rpt)
    check('vue type 4 gives no uv', 'uv' not in d, d.get('uv'))

    print("outside temperature (msg type 8), digital sensor")
    line = make_line([0x80, 0x00, 0x00, 0x33, 0x8D, 0x00], channel=1)
    d = stick.parse_readings(line, rpt)
    check('temperature present', 'temperature' in d, d.get('temperature'))
    check('temperature sane', 'temperature' in d and -60 < d['temperature'] < 70,
          d.get('temperature'))
    for b3, b4, want_f in ((0xFF, 0x08, -1.6), (0xFF, 0xF8, -0.1), (0xFF, 0xC8, -0.4)):
        line = make_line([0x80, 0x00, 0x00, b3, b4, 0x00], channel=1)
        d = stick.parse_readings(line, rpt)
        check('digital %.1f F (two\'s complement)' % want_f,
              abs(d.get('temperature', 99) - (want_f - 32) * 5 / 9) < 1e-9, d.get('temperature'))
    line = make_line([0x81, 0x00, 0x00, 0xFF, 0xC3, 0x00], channel=1)
    d = stick.parse_readings(line, rpt)
    check('analog no sensor (FF C3) gives no temperature', 'temperature' not in d, d.get('temperature'))
    line = make_line([0x81, 0x00, 0x00, 0x59, 0x45, 0x00], channel=1)
    d = stick.parse_readings(line, rpt)
    check('analog 0x594 = 23.45 C', abs(d.get('temperature', 99) - 23.45) < 0.01,
          d.get('temperature'))
    line = make_line([0x81, 0x00, 0x00, 0x55, 0x51, 0x00], channel=1)
    d = stick.parse_readings(line, rpt)
    check('analog 0x555 (10 kOhm) = 25.00 C', abs(d.get('temperature', 99) - 25.0) < 0.01, d.get('temperature'))
    line = make_line([0x81, 0x00, 0x00, 0x01, 0x05, 0x00], channel=1)
    d = stick.parse_readings(line, rpt)
    check('analog shorted (raw 0x010) gives no temperature', 'temperature' not in d, d.get('temperature'))
    tt = Meteostick.thermistor_temp
    check('12-bit limits: 83 short, 84 ~117 C, 4086 ~-82 C, 4087 open',
          tt(83, 0xFFF) is None and 116 < tt(84, 0xFFF) < 118 and -83 < tt(4086, 0xFFF) < -81
          and tt(4087, 0xFFF) is None, (tt(84, 0xFFF), tt(4086, 0xFFF)))
    check('10-bit limits: 20 short, 21 ~117 C, 1014 ~-66 C, 1015 open',
          tt(20, 0x3FF) is None and 116 < tt(21, 0x3FF) < 118 and -67 < tt(1014, 0x3FF) < -65
          and tt(1015, 0x3FF) is None, (tt(21, 0x3FF), tt(1014, 0x3FF)))

    print("outside humidity (msg type A)")
    line = make_line([0xA0, 0x00, 0x00, 0xC9, 0x3D, 0x00], channel=1)
    d = stick.parse_readings(line, rpt)
    check('humidity present', 'humidity' in d, d.get('humidity'))
    check('humidity sane', 'humidity' in d and 0 <= d['humidity'] <= 100,
          d.get('humidity'))

    print("rain counter (msg type E)")
    line = make_line([0xE0, 0x00, 0x00, 0x05, 0x05, 0x00], channel=1)
    d = stick.parse_readings(line, rpt)
    check('rain_count', d.get('rain_count') == 5, d.get('rain_count'))
    line = make_line([0xE1, 0x00, 0xDB, 0x80, 0x03, 0x00], channel=2)
    d = stick.parse_readings(line, rpt)
    check('no rain_count from the anemometer station', 'rain_count' not in d, d)

    print("rain_channel: standalone rain station on channel 6, none, transmitter mask")
    check('rain_channel defaults to the ISS', stick.channels['rain'] == 1, stick.channels['rain'])
    rs = Meteostick(port='/dev/null', iss_channel=1, rain_channel=6)
    check('rain station channel listened to', rs.transmitters == 0x21, '%02x' % rs.transmitters)
    d = rs.parse_readings(make_line([0xE5, 0x00, 0x00, 0x07, 0x05, 0x00], channel=6), rpt)
    check('rain_count from the rain station', d.get('rain_count') == 7, d)
    check('rain station battery', d.get('bat_rain') == 0 and 'bat_iss' not in d, d)
    d = rs.parse_readings(make_line([0x55, 0x00, 0x00, 0xFF, 0x75, 0x00], channel=6), rpt)
    check('rain_rate from the rain station', d.get('rain_rate') == 0, d)
    d = rs.parse_readings(make_line([0xE0, 0x00, 0x00, 0x05, 0x05, 0x00], channel=1), rpt)
    check('no rain_count from the ISS then', 'rain_count' not in d, d)
    d = rs.parse_readings(make_line([0x50, 0x20, 0x30, 0xFF, 0x71, 0x00], channel=1), rpt)
    check('no rain_rate from the ISS then', 'rain_rate' not in d and 'wind_speed' in d, d)
    rn = Meteostick(port='/dev/null', iss_channel=1, rain_channel=0)
    d = rn.parse_readings(make_line([0xE0, 0x00, 0x00, 0x05, 0x05, 0x00], channel=1), rpt)
    check('rain_channel 0: no rain', 'rain_count' not in d, d)
    try:
        Meteostick(port='/dev/null', rain_channel=9)
        check('rain_channel 9 rejected', False)
    except ValueError:
        check('rain_channel 9 rejected', True)

    print("solar radiation (msg type 6)")
    line = make_line([0x60, 0x00, 0x00, 0xDB, 0x00, 0x43], channel=1)
    d = stick.parse_readings(line, rpt)
    check('solar_radiation present', 'solar_radiation' in d, d.get('solar_radiation'))

    print("uv (msg type 4)")
    line = make_line([0x40, 0x00, 0x00, 0x12, 0x45, 0x00], channel=1)
    d = stick.parse_readings(line, rpt)
    check('uv present', 'uv' in d, d.get('uv'))
    check('uv raw 73 / 51.125', abs(d.get('uv', 0) - 73 / 51.125) < 1e-9, d.get('uv'))

    print("leaf/soil station (msg type F, soil moisture) on channel 3")
    line = make_line([0xF2, 0x09, 0x1A, 0x55, 0xC0, 0x00], channel=3)
    d = stick.parse_readings(line, rpt)
    check('soil_temp_1', 'soil_temp_1' in d, d.get('soil_temp_1'))
    check('soil_moisture_1', 'soil_moisture_1' in d, d.get('soil_moisture_1'))
    line = make_line([0xF2, 0x09, 0x7D, 0xFF, 0x00, 0xC0], channel=3)
    d = stick.parse_readings(line, rpt)
    check('soil raw 500 without temperature = 63 cb', d.get('soil_moisture_1') == 63, d.get('soil_moisture_1'))
    check('no soil_temp_1 for an open input', 'soil_temp_1' not in d, d.get('soil_temp_1'))
    line = make_line([0xF2, 0x0A, 0xE1, 0xFF, 0x00, 0xC0], channel=3)
    d = stick.parse_readings(line, rpt)
    check('leaf wetness raw 900 = 4', d.get('leaf_wetness_1') == 4, d.get('leaf_wetness_1'))
    line = make_line([0xF2, 0x2A, 0x00, 0xFF, 0x40, 0xC0], channel=3)
    d = stick.parse_readings(line, rpt)
    check('leaf wetness no sensor', 'leaf_wetness_2' not in d, d)

    print("repeater packet (crc bytes swapped out to positions 8/9)")
    line = make_line([0xE0, 0x00, 0x00, 0x07, 0x05, 0x00], channel=1, repeater=True)
    d = stick.parse_readings(line, rpt)
    check('rain_count via repeater', d.get('rain_count') == 7, d.get('rain_count'))

    print("receiver 'B' line, with and without inside humidity")
    d = stick.parse_readings('B 29530 338141 366 101094 60 37', rpt)
    check('temp_in', abs(d.get('temp_in', 0) - 36.6) < 0.01, d.get('temp_in'))
    check('pressure', abs(d.get('pressure', 0) - 1010.94) < 0.01, d.get('pressure'))
    d = stick.parse_readings('B 29530 338141 366 101094 60 37 45', rpt)
    check('humidity_in', d.get('humidity_in') == 45.0, d.get('humidity_in'))

    print("extra temp/hum station on channel 4, with debug parsing on")
    import user.meteostick as ms
    ms.DEBUG_PARSE = 3
    ms.DEBUG_SERIAL = 3
    ms.DEBUG_RAIN = 1
    try:
        line = make_line([0xA0, 0x00, 0x00, 0xC9, 0x3D, 0x00], channel=4)
        d = stick.parse_readings(line, rpt)
        check('humid_1 present', 'humid_1' in d, d.get('humid_1'))
        check('no outHumidity for th1', 'humidity' not in d, d)
        line = make_line([0x80, 0x00, 0x00, 0x33, 0x8D, 0x00], channel=4)
        d = stick.parse_readings(line, rpt)
        check('temp_1 present', 'temp_1' in d, d.get('temp_1'))
        # every message type, with debug on, must not blow up
        for mtype in range(0, 16):
            line = make_line([mtype << 4, 0x10, 0x20, 0x30, 0x40, 0x00], channel=1)
            try:
                stick.parse_readings(line, rpt)
                check('msg type 0x%X with debug on' % mtype, True)
            except Exception as e:
                check('msg type 0x%X with debug on' % mtype, False,
                      '%s: %s' % (type(e).__name__, e))
    finally:
        ms.DEBUG_PARSE = ms.DEBUG_SERIAL = ms.DEBUG_RAIN = 0

    print("malformed input must not raise")
    for bad in ['I 100 ZZ', 'I', 'X 1 2 3', '# hello', '',
                'I 100 FF FF FF FF FF FF FF FF FF FF 0 -65 100',
                'I 100 1FF 00 00 00 00 00 00 00 FF FF 0 -65 100']:
        try:
            stick.parse_readings(bad, rpt)
            check('survived %r' % bad, True)
        except Exception as e:
            check('survived %r' % bad, False, '%s: %s' % (type(e).__name__, e))

    print("frequency offset (meteoRX) is parsed when present")
    line = make_line([0x50, 0x20, 0x30, 0xFF, 0x71, 0x00], channel=1, fei=-3)
    d = stick.parse_readings(line, rpt)
    check('rf_fei', d.get('rf_fei') == -3, d.get('rf_fei'))
    check('rf_signal with fei', d.get('rf_signal') == -65, d.get('rf_signal'))
    line = make_line([0x50, 0x20, 0x30, 0xFF, 0x71, 0x00], channel=1)
    d = stick.parse_readings(line, rpt)
    check('no rf_fei without the field', 'rf_fei' not in d, d.get('rf_fei'))

    print("afc option")
    for good, want in [(None, None), ('12', '12'), (0, '0'), ('H', 'h'), (' 50 ', '50')]:
        st = Meteostick(port='/dev/null', afc=good) if good is not None else Meteostick(port='/dev/null')
        check('afc %r' % (good,), st.afc == want, st.afc)
    for bad in ['51', '-1', 'x', '1.5', '']:
        try:
            Meteostick(port='/dev/null', afc=bad)
            check('afc %r rejected' % bad, False)
        except ValueError:
            check('afc %r rejected' % bad, True)

    print("rf stats keep the frequency offset")
    drv = MeteostickDriver.__new__(MeteostickDriver)
    drv._init_rf_stats()
    drv._update_rf_stats(1, -70, 0, -2)
    drv._update_rf_stats(1, -71, 1, 1)
    drv._update_rf_stats(1, -72, 0)
    check('fei count', drv.rf_stats['fei_cnt'][1] == 2, drv.rf_stats['fei_cnt'][1])
    check('fei sum', drv.rf_stats['fei_sum'][1] == -1, drv.rf_stats['fei_sum'][1])

    print("bad crc is rejected without a crash")
    line = make_line([0xE0, 0x00, 0x00, 0x05, 0x05, 0x00], channel=1)
    fields = line.split(' ')
    fields[9] = '%02X' % ((int(fields[9], 16) ^ 0xFF) & 0xFF)
    d = stick.parse_readings(' '.join(fields), rpt)
    check('crc failure yields no data', 'rain_count' not in d, d)

    print("non-ascii noise is rejected")
    d = stick.parse_readings('I 100 ��', rpt)
    check('noise rejected', d == {} or 'channel' not in d, d)

    print("_data_to_packet / rain delta and wraparound")
    drv = MeteostickDriver.__new__(MeteostickDriver)
    drv.sensor_map = dict(MeteostickDriver.DEFAULT_SENSOR_MAP)
    drv.rain_per_tip = rpt
    drv.last_rain_count = None
    p = drv._data_to_packet({'rain_count': 10, 'temperature': 20.0})
    check('first packet rain is 0', p['rain'] == 0.0, p['rain'])
    p = drv._data_to_packet({'rain_count': 12, 'temperature': 20.0})
    check('rain delta', abs(p['rain'] - 0.4) < 1e-9, p['rain'])
    for count, tips, label in ((126, 0, 'jump of 114 ignored'), (2, 4, 'wraparound 0x7E -> 0x02'),
                               (0x80, 0, 'transmitter restart (0x80)'), (0x81, 1, 'first tip after restart'),
                               (0xFE, 0, 'jump of 125 ignored'), (0x01, 3, '0xFE -> 0x01'),
                               (0x83, 3, 'restart with 3 tips')):
        p = drv._data_to_packet({'rain_count': count, 'temperature': 20.0})
        check(label, abs(p['rain'] - tips * rpt) < 1e-9, (p['rain'], tips * rpt))
    check('usUnits set', 'usUnits' in p and 'dateTime' in p)

    print("_fmt handles str and bytes")
    check('_fmt bytes', __import__('user.meteostick', fromlist=['_fmt'])._fmt(b'\x00\xff') == '00 ff')
    check('_fmt str', __import__('user.meteostick', fromlist=['_fmt'])._fmt('AB') == '41 42')

    print()
    if FAILURES:
        print("%d FAILURES: %s" % (len(FAILURES), FAILURES))
        return 1
    print("all checks passed")
    return 0


if __name__ == '__main__':
    sys.exit(main())
