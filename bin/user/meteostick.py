#!/usr/bin/env python
# -*- coding: utf-8 -*-
# Meteostick driver for weewx
#
# Copyright 2016 Matthew Wall, Luc Heijst
#
# Thanks to Frank Bandle for testing during the development of this driver.
# Thanks to kobuki for validation, testing, and general sanity checks.
#
# This program is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free Software
# Foundation, either version 3 of the License, or any later version.
#
# This program is distributed in the hope that it will be useful, but WITHOUT
# ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
# FOR A PARTICULAR PURPOSE.
#
# See http://www.gnu.org/licenses/

"""Meteostick is a USB device that receives radio transmissions from Davis
weather stations.

The meteostick has a preset radio frequency (RF) treshold value which is twice
the RF sensity value in dB.  Valid values for RF sensity range from 0 to 125.
Both positive and negative parameter values will be treated as the
same actual (negative) dB values.

The default RF sensitivity value is 90 (-90 dB).  Values between 95 and 125
tend to give too much noise and false readings (the higher value the more
noise).  Values lower than 50 likely result in no readings at all.

A meteoRX (VPTools) receiver can also be told how to follow the frequency
drift of the transmitters with the afc option: 0 turns AFC off, 1..50 enables
the receiver's software AFC with the correction limited to that many kHz, and
h selects the radio's own automatic AFC.  When the option is not set, nothing
is sent and the firmware default applies.  The frequency offset measured by
the software AFC is shown in the RF summary (debug_rf_sensitivity).

The meteostick outputs data in one of 3 formats: human-readable, machine, and
raw.  The machine format is, in fact, human-readable as well.  This driver
supports the machine and raw formats.  The raw format provides more data and
seems to result in higher quality readings, so it is the default.
"""

import logging
import math
import os
import re
import string
import time
import traceback

import serial

import weewx
import weewx.drivers
import weewx.engine
import weewx.wxformulas
from weewx.crc16 import crc16

DRIVER_NAME = 'Meteostick'
DRIVER_VERSION = '2026112401'

# minimum weewx version this driver supports
REQUIRED_WEEWX = "5.0"

DEBUG_SERIAL = 0
DEBUG_RAIN = 0
DEBUG_PARSE = 0
DEBUG_RFS = 0

MPH_TO_MPS = 1609.34 / 3600.0  # meter/mile * hour/second

ENCODING = 'ascii'

log = logging.getLogger(__name__)

weewx.require_weewx_version(DRIVER_NAME, REQUIRED_WEEWX)


def loader(config_dict, engine):
    return MeteostickDriver(engine, config_dict)


def confeditor_loader():
    return MeteostickConfEditor()


def configurator_loader(config_dict):
    return MeteostickConfigurator()


def logdbg(msg):
    log.debug(msg)


def loginf(msg):
    log.info(msg)


def logerr(msg):
    log.error(msg)


def dbg_serial(verbosity, msg):
    if DEBUG_SERIAL >= verbosity:
        logdbg(msg)


def dbg_parse(verbosity, msg):
    if DEBUG_PARSE >= verbosity:
        logdbg(msg)


def _fmt(data):
    """Hex dump of a string or a bytes-like object."""
    if not data:
        return ''
    if isinstance(data, str):
        data = data.encode(ENCODING, 'replace')
    return ' '.join(['%02x' % x for x in data])


# default temperature for soil moisture and leaf wetness sensors that
# do not have a temperature sensor.
# Also used to normalize raw values for a standard temperature.
DEFAULT_SOIL_TEMP = 24  # C

RAW = 0  # indices of table with raw values
POT = 1  # indices of table with potentials

# Lookup table for soil_moisture_raw values to get a soil_moisture value based
# upon a linear formula.  Correction factor = 0.009
SM_MAP = {RAW: (99.2, 140.1, 218.7, 226.9, 266.8, 391.7, 475.6, 538.2, 596.1, 673.7, 720.1),
          POT: (0.0,  1.0,   9.0,   10.0,  15.0,  35.0,  55.0,  75.0,  100.0, 150.0, 200.0)}

# Lookup table for leaf_wetness_raw values to get a leaf_wetness value based
# upon a linear formula.  Correction factor = 0.0
LW_MAP = {RAW: (857.0, 864.0, 895.0, 911.0, 940.0, 952.0, 991.0, 1013.0),
          POT: (15.0,  14.0,  5.0,   4.0,   3.0,   2.0,   1.0,   0.0)}

RAW_CHANNEL = 0  # unused channel for the receiver stats in raw format


class MeteostickDriver(weewx.drivers.AbstractDevice, weewx.engine.StdService):
    NUM_CHAN = 10  # 8 channels, one fake channel (9), one unused channel (0)
    DEFAULT_RAIN_BUCKET_TYPE = 1
    DEFAULT_SENSOR_MAP = {
        'pressure': 'pressure',
        'inTemp': 'temp_in',  # temperature inside meteostick
        'windSpeed': 'wind_speed',
        'windDir': 'wind_dir',
        'outTemp': 'temperature',
        'outHumidity': 'humidity',
        'inHumidity': 'humidity_in',
        # To use a rainRate calculation from this driver that closely matches
        # that of a Davis station, uncomment the rainRate field then specify
        # rainRate = hardware in section [StdWXCalculate] of weewx.conf
        'rainRate': 'rain_rate',
        'radiation': 'solar_radiation',
        'UV': 'uv',
        'rxCheckPercent': 'pct_good',
        'soilTemp1': 'soil_temp_1',
        'soilTemp2': 'soil_temp_2',
        'soilTemp3': 'soil_temp_3',
        'soilTemp4': 'soil_temp_4',
        'soilMoist1': 'soil_moisture_1',
        'soilMoist2': 'soil_moisture_2',
        'soilMoist3': 'soil_moisture_3',
        'soilMoist4': 'soil_moisture_4',
        'leafWet1': 'leaf_wetness_1',
        'leafWet2': 'leaf_wetness_2',
        'leafTemp1': 'leaf_temp_1',
        'leafTemp2': 'leaf_temp_2',
        'extraTemp1': 'temp_1',
        'extraTemp2': 'temp_2',
        'extraHumid1': 'humid_1',
        'extraHumid2': 'humid_2',
        'txBatteryStatus': 'bat_iss',
        'windBatteryStatus': 'bat_anemometer',
        'rainBatteryStatus': 'bat_leaf_soil',
        'outTempBatteryStatus': 'bat_th_1',
        'inTempBatteryStatus': 'bat_th_2',
        'referenceVoltage': 'solar_power',
        'supplyVoltage': 'supercap_volt'}

    def __init__(self, engine, config_dict):
        loginf('driver version is %s' % DRIVER_VERSION)
        if engine:
            weewx.engine.StdService.__init__(self, engine, config_dict)
        stn_dict = config_dict.get(DRIVER_NAME, {})

        global DEBUG_PARSE
        DEBUG_PARSE = int(stn_dict.get('debug_parse', DEBUG_PARSE))
        global DEBUG_SERIAL
        DEBUG_SERIAL = int(stn_dict.get('debug_serial', DEBUG_SERIAL))
        global DEBUG_RAIN
        DEBUG_RAIN = int(stn_dict.get('debug_rain', DEBUG_RAIN))
        global DEBUG_RFS
        DEBUG_RFS = int(stn_dict.get('debug_rf_sensitivity', DEBUG_RFS))

        bucket_type = int(stn_dict.get('rain_bucket_type',
                                       self.DEFAULT_RAIN_BUCKET_TYPE))
        if bucket_type not in [0, 1]:
            raise ValueError("unsupported rain bucket type %s" % bucket_type)
        self.rain_per_tip = 0.254 if bucket_type == 0 else 0.2  # mm
        loginf('using rain_bucket_type %s' % bucket_type)
        self.sensor_map = dict(self.DEFAULT_SENSOR_MAP)
        if 'sensor_map' in stn_dict:
            self.sensor_map.update(stn_dict['sensor_map'])
        loginf('sensor map is: %s' % self.sensor_map)
        self.max_tries = int(stn_dict.get('max_tries', 10))
        self.retry_wait = int(stn_dict.get('retry_wait', 10))
        self.last_rain_count = None
        self.first_rf_stats = True
        self._init_rf_stats()

        self.station = Meteostick(**stn_dict)
        self.station.open()
        self.station.reset()
        self.station.configure()

        # bind to new archive record events so that we can update the rf
        # stats on each archive record.
        if engine:
            self.bind(weewx.NEW_ARCHIVE_RECORD, self.new_archive_record)

    def closePort(self):
        if self.station is not None:
            self.station.close()
            self.station = None

    @property
    def hardware_name(self):
        return 'Meteostick'

    def genLoopPackets(self):
        while True:
            readings = self.station.get_readings_with_retry(self.max_tries, self.retry_wait)
            data = self.station.parse_readings(readings, self.rain_per_tip)
            if data:
                self._update_rf_stats(data['channel'], data['rf_signal'], data['rf_missed'], data.get('rf_fei'))
                dbg_parse(2, "data: %s" % data)
                packet = self._data_to_packet(data)
                if packet is not None:
                    dbg_parse(2, "packet: %s" % packet)
                    yield packet

    def _data_to_packet(self, data):
        packet = dict()
        # map sensor observations to database field names
        for k in self.sensor_map:
            if self.sensor_map[k] in data:
                packet[k] = data[self.sensor_map[k]]
        # convert the rain count to a rain delta measure
        if 'rain_count' in data:
            if self.last_rain_count is not None:
                rain_count = data['rain_count'] - self.last_rain_count
            else:
                rain_count = 0
            # handle rain counter wrap around from 127 to 0
            if rain_count < 0:
                loginf("rain counter wraparound detected rain_count=%s" % rain_count)
                rain_count += 128
            self.last_rain_count = data['rain_count']
            packet['rain'] = float(rain_count) * self.rain_per_tip
            if DEBUG_RAIN:
                logdbg("rain=%s rain_count=%s last_rain_count=%s" % (packet['rain'], rain_count, self.last_rain_count))
        elif len(packet) <= 1:
            # No data found
            dbg_parse(2, "skip packet for data: %s" % data)
            return None
        packet['dateTime'] = int(time.time() + 0.5)
        packet['usUnits'] = weewx.METRICWX
        return packet

    def _init_rf_stats(self):
        self.rf_stats = {
            'min': [0] * self.NUM_CHAN,  # rf sensitivity has negative values
            'max': [-125] * self.NUM_CHAN,
            'sum': [0] * self.NUM_CHAN,
            'cnt': [0] * self.NUM_CHAN,
            'last': [0] * self.NUM_CHAN,
            'avg': [0] * self.NUM_CHAN,
            'missed': [0] * self.NUM_CHAN,
            'fei_sum': [0] * self.NUM_CHAN,
            'fei_cnt': [0] * self.NUM_CHAN,
            'pctgood': [None] * self.NUM_CHAN,
            'pctgood_total': None,
            'ts': int(time.time())}

    def _update_rf_stats(self, ch, signal, missed, fei=None):
        # update the rf statistics
        self.rf_stats['min'][ch] = min(signal, self.rf_stats['min'][ch])
        self.rf_stats['max'][ch] = max(signal, self.rf_stats['max'][ch])
        self.rf_stats['sum'][ch] += signal
        self.rf_stats['cnt'][ch] += 1
        self.rf_stats['last'][ch] = signal
        self.rf_stats['missed'][ch] += missed
        if fei is not None:
            self.rf_stats['fei_sum'][ch] += fei
            self.rf_stats['fei_cnt'][ch] += 1

    def _update_rf_summaries(self):
        # Update the summary stats, skip channels that do not matter.
        #
        # The pctgood is a measure of rf quality.  The way it is calculated
        # depends on the output format.
        #
        # For raw format, the values of pctgood will be calculated per active
        # channel when the summaries are calculated, based upon the number of
        # received good packets and number of missed packets.

        for ch in self.station.idmap:
            if self.rf_stats['cnt'][ch] > 0:
                self.rf_stats['avg'][ch] = int(self.rf_stats['sum'][ch] / self.rf_stats['cnt'][ch])  # chan RSSI average

        # raw format
        received_total = 0
        missed_total = 0
        for ch in self.station.idmap:
            if self.rf_stats['cnt'][ch] + self.rf_stats['missed'][ch] > 0:
                self.rf_stats['pctgood'][ch] = \
                    int(float(self.rf_stats['cnt'][ch]) / (self.rf_stats['cnt'][ch] + self.rf_stats['missed'][ch])
                        * 100.0 + 0.5)
                received_total += self.rf_stats['cnt'][ch]
                missed_total += self.rf_stats['missed'][ch]
                if -self.rf_stats['min'][ch] >= self.station.rfs and self.rf_stats['missed'][ch] > 0:
                    loginf('WARNING: rf_sensitivity (%s) might be too low for channel %s (%s signals missed)'
                           % (self.station.rfs, ch, self.rf_stats['missed'][ch]))
            else:
                self.rf_stats['pctgood'][ch] = None
                loginf('WARNING: no data reveived for channel number %s' % ch)

        self.rf_stats['pctgood_total'] = int(float(received_total) / (received_total + missed_total) * 100.0 + 0.5) \
            if received_total + missed_total > 0 else 0
        dbg_parse(3, "received_total: %s, missed_total: %s, pctgood_total: %s"
                  % (received_total, missed_total, self.rf_stats['pctgood_total']))

    def _report_rf_stats(self):
        # one row per channel id; several station types can share a channel
        names = dict()
        for name, chid in self.station.channels.items():
            if chid > 0:
                names.setdefault(chid, []).append(name)
        logdbg("RF summary: rf_sensitivity=%s" % self.station.rfs)
        logdbg("ch    max    min    avg   last  count  missed  good  fei_avg  stations")
        for ch in sorted(names):
            self._report_channel(ch, names[ch])

    def _report_channel(self, ch, names):
        if self.rf_stats['pctgood'][ch] is None \
                or (-self.rf_stats['min'][ch] >= self.station.rfs and self.rf_stats['pctgood'][ch] < 85):
            msg = "  WARNING: rf_sensitivity might be too low for this channel"
        else:
            msg = ""
        pctgood = self.rf_stats['pctgood'][ch]
        if self.rf_stats['fei_cnt'][ch] > 0:
            fei = "%.1f" % (float(self.rf_stats['fei_sum'][ch]) / self.rf_stats['fei_cnt'][ch])
        else:
            fei = "-"
        logdbg("%2d  %5d  %5d  %5d  %5d  %5d  %6d  %4s  %7s  %s%s" %
               (ch,
                self.rf_stats['max'][ch],
                self.rf_stats['min'][ch],
                self.rf_stats['avg'][ch],
                self.rf_stats['last'][ch],
                self.rf_stats['cnt'][ch],
                self.rf_stats['missed'][ch],
                pctgood if pctgood is not None else "-",
                fei,
                ", ".join(names),
                msg))

    def new_archive_record(self, event):
        self._update_rf_summaries()  # calculate rf summaries
        # Don't store the firsts results after startup; the data is not complete
        if not self.first_rf_stats:
            # using ISS as rxCheckPercent reference
            # event.record['rxCheckPercent'] = self.rf_stats['pctgood'][self.station.channels['iss']]

            # using totals for all channels as rxCheckPercent reference
            event.record['rxCheckPercent'] = self.rf_stats['pctgood_total']

            logdbg("data['rxCheckPercent']: %s" % event.record['rxCheckPercent'])

        self.first_rf_stats = False
        if DEBUG_RFS:
            self._report_rf_stats()
        self._init_rf_stats()  # flush rf statistics


class Meteostick:
    DEFAULT_PORT = '/dev/ttyUSB0'
    DEFAULT_STATION_TYPE = 'vp2'
    DEFAULT_BAUDRATE = 115200
    DEFAULT_FREQUENCY = 'EU'
    DEFAULT_RF_SENSITIVITY = 90
    MAX_RF_SENSITIVITY = 125
    MAX_AFC = 50
    SPIKE_THRESHOLD = 10
    # VP2 packet types whose byte 4 carries wind bits: bit 1 is the lowest bit of the 9-bit wind direction,
    # bit 2 means no anemometer
    WIND_BYTE4_TYPES = (0x4, 0x5, 0x6, 0x8, 0x9, 0xA, 0xC, 0xE)
    WINDCAL_DIRS = 361  # windcal.dat: corrected mph for raw mph 0..255 x direction 0..360 degrees
    SPIKE_DIFFERENCE = 40  # currently unused
    SPIKE_RATIO = 3.0

    def __init__(self, **cfg):
        self.port = cfg.get('port', self.DEFAULT_PORT)
        loginf('using serial port %s' % self.port)

        self.station_type = cfg.get('station_type', self.DEFAULT_STATION_TYPE)
        loginf('using station type %s' % self.station_type)

        self.baudrate = cfg.get('baudrate', self.DEFAULT_BAUDRATE)
        loginf('using baudrate %s' % self.baudrate)

        freq = cfg.get('transceiver_frequency', self.DEFAULT_FREQUENCY)
        if freq not in ['EU', 'US', 'AU']:
            raise ValueError("invalid frequency %s" % freq)
        self.frequency = freq
        loginf('using frequency %s' % self.frequency)

        rfs = int(cfg.get('rf_sensitivity', self.DEFAULT_RF_SENSITIVITY))
        absrfs = abs(rfs)
        if absrfs > self.MAX_RF_SENSITIVITY:
            raise ValueError("invalid RF sensitivity %s" % rfs)
        self.rfs = absrfs
        self.rf_threshold = absrfs * 2
        loginf('using rf sensitivity %s (-%s dB)' % (rfs, absrfs))

        afc = cfg.get('afc')
        if afc is not None:
            afc = str(afc).strip().lower()
            if afc != 'h' and not (afc.isdigit() and 0 <= int(afc) <= self.MAX_AFC):
                raise ValueError("invalid afc %s" % afc)
            loginf('using afc %s' % afc)
        self.afc = afc

        self.intemp_corr = float(cfg.get('intemp_corr', 0))
        loginf('using intemp_corr %f' % self.intemp_corr)

        windcal_filename = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'windcal.dat')
        windcal_file = open(windcal_filename, 'rb')
        self.windcal_tab = bytearray(windcal_file.read())
        windcal_file.close()
        if len(self.windcal_tab) != 256 * self.WINDCAL_DIRS:
            raise weewx.ViolatedPrecondition("wind calibration file %s has %d bytes instead of %d" %
                                             (windcal_filename, len(self.windcal_tab), 256 * self.WINDCAL_DIRS))
        loginf('using wind calibration file %s' % windcal_filename)
        self.lastWindRaw = -1  # for wind gust spike filtering

        channels = dict()  # channel name -> channel id mapping
        channels['iss'] = int(cfg.get('iss_channel', 1))
        channels['anemometer'] = int(cfg.get('anemometer_channel', 0))
        channels['leaf_soil'] = int(cfg.get('leaf_soil_channel', 0))
        channels['temp_hum_1'] = int(cfg.get('temp_hum_1_channel', 0))
        channels['temp_hum_2'] = int(cfg.get('temp_hum_2_channel', 0))
        channels['solar'] = int(cfg.get('solar_channel', -1))
        channels['uv'] = int(cfg.get('uv_channel', -1))
        self.channels = channels
        idmap = dict()  # channel id -> channel name mapping
        for name, chid in channels.items():
            if chid != 0:
                idmap[chid] = name
        self.idmap = idmap
        loginf('using iss_channel %s' % channels['iss'])
        loginf('using anemometer_channel %s' % channels['anemometer'])
        loginf('using leaf_soil_channel %s' % channels['leaf_soil'])
        loginf('using temp_hum_1_channel %s' % channels['temp_hum_1'])
        loginf('using temp_hum_2_channel %s' % channels['temp_hum_2'])
        loginf('using solar_channel %s' % channels['solar'])
        loginf('using uv_channel %s' % channels['uv'])

        self.transmitters = Meteostick.ch_to_xmit(
            channels['iss'], channels['anemometer'], channels['leaf_soil'],
            channels['temp_hum_1'], channels['temp_hum_2'])
        loginf('using transmitters %02x' % self.transmitters)

        self.timeout = 3  # seconds
        self.serial_port = None

    @staticmethod
    def ch_to_xmit(iss_channel, anemometer_channel, leaf_soil_channel,
                   temp_hum_1_channel, temp_hum_2_channel):
        # 0 means not present, the ISS included: any single station type can be used on its own
        transmitters = 0
        for ch in (iss_channel, anemometer_channel, leaf_soil_channel,
                   temp_hum_1_channel, temp_hum_2_channel):
            if not 0 <= ch <= 8:
                raise ValueError("invalid transmitter channel %s, use 1-8 or 0 for none" % ch)
            if ch != 0:
                transmitters |= 1 << (ch - 1)
        if transmitters == 0:
            raise ValueError("no transmitter configured: set at least one of iss_channel, "
                             "anemometer_channel, leaf_soil_channel, temp_hum_1_channel, temp_hum_2_channel")
        return transmitters

    @staticmethod
    def _check_crc(msg):
        if crc16(msg) != 0:
            raise ValueError("CRC error")

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, _, value, _traceback):
        self.close()

    def open(self):
        dbg_serial(1, "open serial port %s" % self.port)
        self.serial_port = serial.Serial(self.port, self.baudrate, timeout=self.timeout)

    def close(self):
        if self.serial_port is not None:
            dbg_serial(1, "close serial port %s" % self.port)
            self.serial_port.close()
            self.serial_port = None

    def get_readings(self):
        raw = self.serial_port.readline()
        # rf noise and hot-plugging can yield bytes that are not valid ascii.
        # replace them rather than raise - parse_readings rejects the line.
        buf = raw.decode(ENCODING, 'replace').strip()
        if len(buf) > 0:
            dbg_serial(2, "station said: %s" % _fmt(raw))
        return buf

    def get_readings_with_retry(self, max_tries=5, retry_wait=10):
        for ntries in range(0, max_tries):
            try:
                return self.get_readings()
            except serial.serialutil.SerialException as e:
                loginf("Failed attempt %d of %d to get readings: %s" % (ntries + 1, max_tries, e))
                time.sleep(retry_wait)
        else:
            msg = "Max retries (%d) exceeded for readings" % max_tries
            logerr(msg)
            raise weewx.RetriesExceeded(msg)

    def reset(self, max_wait=30, settle=3.0, max_resends=2):
        """Reset the device, leaving it in a state that we can talk to it.

        A receiver can boot twice: opening the port over a network serial
        bridge resets it by DTR, then it executes the 'r' as well. Commands sent
        after the first boot's banner would be processed only after the second
        boot, so wait for the banner that follows the receiver's reset reply,
        or for a quiet period after a banner if no reset reply comes (firmware
        without one, or an 'r' swallowed by the bootloader).

        Line noise, e.g. from the host booting, can sit in the receiver's
        command buffer and turn the 'r' into a bad command. A bare line end
        first ends any such partial command, and an error reply before the
        reset is acknowledged sends the 'r' again."""
        loginf("establish communication with the meteostick")

        # end a partial command in the receiver's buffer, then drop its reply
        self.serial_port.reset_input_buffer()
        self.serial_port.write('\r'.encode(ENCODING))
        time.sleep(0.3)
        self.serial_port.reset_input_buffer()
        self.serial_port.write('r\r'.encode(ENCODING))
        dbg_serial(1, "cmd: 'r'")
        resends = 0

        start_ts = time.time()
        last_rx = start_ts
        buf = ''
        lines = []          # banner lines of the current boot
        resetting = False   # the receiver acknowledged the reset
        prompt_ts = None    # when the current boot's '?' prompt was seen
        while True:
            time.sleep(0.1)
            now = time.time()
            n = self.serial_port.in_waiting
            if n > 0:
                buf += self.serial_port.read(n).decode(ENCODING, 'replace')
                buf = buf.replace('\r', '\n')
                parts = buf.split('\n')
                buf = parts.pop()
                if buf.strip() == '?':
                    parts.append(buf)  # the prompt may come without a line end
                    buf = ''
                for line in parts:
                    line = ''.join(c for c in line if c in string.printable).strip()
                    if not line:
                        continue
                    if line.startswith('?'):
                        line = '?'  # a prompt without line end runs into the first data line
                    if line != '?' and not line.startswith('#'):
                        continue  # data from a receiver already running, not part of a boot
                    dbg_serial(2, "reset: station said: %s" % line)
                    last_rx = now  # quiet means no further boot or reset messages
                    if line.startswith('# ERR') and not resetting and resends < max_resends:
                        resends += 1
                        loginf("reset: receiver replied '%s', sending reset again (%d of %d)"
                               % (line, resends, max_resends))
                        self.serial_port.write('r\r'.encode(ENCODING))
                        dbg_serial(1, "cmd: 'r'")
                        continue
                    if line == '?':
                        prompt_ts = now
                        if resetting:
                            break
                    elif 'resetting' in line:
                        resetting = True
                        lines = []
                        prompt_ts = None
                    else:
                        if prompt_ts is not None:
                            lines = []  # a new boot after a complete banner
                            prompt_ts = None
                        lines.append(line)
                if resetting and prompt_ts is not None:
                    break
            if prompt_ts is not None and now - last_rx >= settle:
                break
            if now - start_ts > max_wait:
                raise weewx.WakeupError("No 'ready' response from meteostick after %s seconds" % max_wait)
        response = '\n'.join(lines)
        loginf("reset: %s" % (lines[0] if lines else ''))
        dbg_serial(2, "full response to reset: %s" % response)
        # Discard any serial input from the device
        time.sleep(0.2)
        self.serial_port.reset_input_buffer()
        return response

    def configure(self, max_tries=3):
        """Configure the device to send data continuously."""
        loginf("configure meteostick to logger mode")

        # Show default settings (they might change with a new firmware version)
        self.send_command('?')

        for ntries in range(1, max_tries + 1):
            self._send_configuration()
            status = self.send_command('?')
            mismatch = self.check_status(status)
            if mismatch is None:
                loginf("receiver status not verifiable: %s" % status.strip())
                return
            if not mismatch:
                loginf("receiver configured: %s" % status.strip())
                return
            loginf("receiver configuration mismatch (%s), attempt %d of %d: %s"
                   % (', '.join(mismatch), ntries, max_tries, status.strip()))
        raise weewx.WakeupError("receiver did not accept the configuration after %d attempts" % max_tries)

    def _send_configuration(self):
        # Set RF threshold
        self.send_command('x' + str(self.rf_threshold))

        # Listen to configured transmitters
        self.send_command('t' + str(self.transmitters))

        # Filter transmissions from anything other than configured transmitters
        self.send_command('f1')

        # Enable repeater pass-through to be able to capture repeater packets
        self.send_command('r1')

        # Set device to produce 10-byte raw data
        self.send_command('o3')

        # Set AFC mode (meteoRX only)
        if self.afc is not None:
            response = self.send_command('a' + self.afc)
            if '# OK' not in response:
                loginf('WARNING: receiver did not accept afc setting: %s' % response.strip())

        # Set the frequency. Valid frequencies are US, EU and AU
        self.send_command('m' + self.band_code())

        # From now on the device will produce lines with received data

    def band_code(self):
        return {'AU': '2', 'EU': '1'}.get(self.frequency, '0')  # default to US

    def expected_status(self):
        """The settings a '?' status line should show after configure()."""
        expected = {'t': str(self.transmitters), 'o': '3', 'm': self.band_code(),
                    'x': str(self.rf_threshold), 'r': '1'}
        if self.afc is not None:
            expected['a'] = self.afc if self.afc == 'h' else str(int(self.afc))
        return expected

    def check_status(self, status):
        """Compare a '?' status line like '# OK t3 f1 o3 m1 x200 r1 a12 running'
        with the configuration. Returns the mismatching settings, or None if
        the response has no such line (firmware that reports otherwise)."""
        for line in status.splitlines():
            line = line.strip()
            if not line.startswith('# OK '):
                continue
            tokens = line[5:].split()
            seen = dict((m.group(1), m.group(2)) for m in
                        (re.match(r'^([a-z])(\d+|h)$', tok) for tok in tokens) if m)
            if 't' not in seen:
                continue
            mismatch = ['%s%s, expected %s%s' % (k, seen.get(k, '?'), k, v)
                        for k, v in sorted(self.expected_status().items()) if seen.get(k) != v]
            if 'stopped' in tokens:
                mismatch.append('receiver stopped')
            return mismatch
        return None

    def send_command(self, cmd):
        self.serial_port.write((cmd + '\r').encode(ENCODING))
        time.sleep(0.2)
        response = self.serial_port.read(
            self.serial_port.in_waiting).decode(ENCODING, 'replace')
        dbg_serial(1, "cmd: '%s': %s" % (cmd, response.strip()))
        self.serial_port.reset_input_buffer()
        return response

    @staticmethod
    def get_parts(raw):
        dbg_parse(2, "readings: %s" % raw)
        parts = raw.split(' ')
        dbg_parse(3, "parts: %s (%s)" % (parts, len(parts)))
        if len(parts) < 2:
            raise ValueError("not enough parts in '%s'" % raw)
        return parts

    def parse_readings(self, raw, rain_per_tip):
        data = dict()
        if not raw:
            return data
        printable = set(string.printable)
        fdata = "".join(filter(lambda x: x in printable, raw))
        if fdata != raw:
            logerr("unprintable characters in readings: %s" % _fmt(raw))
            return data
        try:
            data = self.parse_raw(raw,
                                  self.channels['iss'],
                                  self.channels['anemometer'],
                                  self.channels['leaf_soil'],
                                  self.channels['temp_hum_1'],
                                  self.channels['temp_hum_2'],
                                  rain_per_tip,
                                  self.station_type)
        except (ValueError, IndexError) as e:
            logerr("parse failed for '%s': %s" % (raw, e))
            logdbg(traceback.format_exc())
        return data

    def parse_raw(self, raw, iss_ch, wind_ch, ls_ch, th1_ch, th2_ch, rain_per_tip, station_type):
        data = dict()
        parts = Meteostick.get_parts(raw)
        n = len(parts)

        if parts[0] == 'B':
            # receiver-provided data, like temperature, barometric pressure, stats, RH (optional)
            # message example:
            # B 29530 338141 366 101094 60 37
            data['channel'] = RAW_CHANNEL  # rf_signal data will not be used
            data['rf_signal'] = 0  # not available
            data['rf_missed'] = 0  # not available
            if n >= 6:
                data['temp_in'] = float(parts[3]) / 10.0  # C
                data['pressure'] = float(parts[4]) / 100.0  # millibar (hectopascal)
                if n > 7:
                    data['humidity_in'] = float(parts[7])  # only with custom receiver
            else:
                logerr("B: not enough parts (%s) in '%s'" % (n, raw))

            if self.intemp_corr != 0:
                if 'humidity_in' in data:
                    data['humidity_in'] = self.correct_rh_in(data['humidity_in'], data['temp_in'])
                if 'temp_in' in data:
                    data['temp_in'] = self.correct_temp_in(data['temp_in'])

        elif parts[0] == 'I':
            # raw Davis sensor message in the receiver's 10-byte format ('o3'),
            # incl header and additional info.  field layout:
            #
            #   parts[2:12]  the 10 raw bytes: 6 data bytes, the 2 crc bytes,
            #                then either ff ff or, when the packet came via a
            #                repeater, the repeater id (in which case the crc
            #                moves out to bytes 8/9 - see the swap below)
            #   parts[13]    rf signal strength in dB (negative)
            #   parts[14]    microseconds since the previous packet
            #   parts[15]    frequency offset in kHz (meteoRX, when present)
            #
            # message example:
            #        --------- raw message --------- .. rfs ts_last
            # I 102 51 00 DB FF 73 00 11 41 FF FF  0 -65 5249944
            pkt = bytearray(10)
            for i in range(0, 10):
                value = int(parts[i + 2], 16)
                if not 0 <= value <= 0xff:
                    raise ValueError("byte %d out of range: %s" % (i, parts[i + 2]))
                pkt[i] = value

            crc_msg = bytearray(pkt)
            if crc_msg[8] != 0xff and crc_msg[9] != 0xff:
                # repeater present, swap bytes for crc processing
                crc_msg[6:8], crc_msg[8:10] = crc_msg[8:10], crc_msg[6:8]
                Meteostick._check_crc(crc_msg)
            else:
                Meteostick._check_crc(crc_msg[:8])

            data['channel'] = (pkt[0] & 0x7) + 1
            battery_low = (pkt[0] >> 3) & 0x1
            data['rf_signal'] = int(parts[13])
            time_since_last = int(parts[14])
            if n > 15:
                data['rf_fei'] = int(parts[15])
            packet_delay = (41 + data['channel'] - 1) / 16.0 * 1000000
            rf_missed = int(time_since_last / packet_delay + 0.5) - 1
            data['rf_missed'] = rf_missed if rf_missed >= 0 else 0  # startup packet delays can be small causing -1 here
            if data['rf_missed'] != 0:
                dbg_parse(3, "channel %s missed %s" % (data['channel'], data['rf_missed']))

            if data['channel'] == iss_ch or data['channel'] == wind_ch \
                    or data['channel'] == th1_ch or data['channel'] == th2_ch:
                if data['channel'] == iss_ch:
                    data['bat_iss'] = battery_low
                elif data['channel'] == wind_ch:
                    data['bat_anemometer'] = battery_low
                elif data['channel'] == th1_ch:
                    data['bat_th_1'] = battery_low
                else:
                    data['bat_th_2'] = battery_low
                # Each data packet of iss or anemometer contains wind info,
                # but it is only valid when received from the channel with
                # the anemometer connected
                # message examples:
                # I 101 51 6 B2 FF 73 0 76 61  -69 2624964 59
                # I 101 E0 0 0 4E 5 0 72 61  -68 2562440 68 (no sensor)
                wind_speed_raw = pkt[1]
                wind_dir_raw = pkt[2]
                wind_byte4 = pkt[4] if (pkt[0] >> 4) in self.WIND_BYTE4_TYPES else 0
                no_anemometer = station_type == 'vp2' and wind_byte4 & 0x04
                if not no_anemometer and not (wind_speed_raw == 0 and wind_dir_raw == 0):
                    """ The Vantage Pro and Pro2 stations measure
                    the wind direction with a potentiometer. This type has
                    a fairly big dead band around North. The Vantage
                    Vue station uses a hall effect sensor to measure the
                    wind direction. This type has no dead band,
                    so there are two different formulas for calculating
                    the wind direction.
                    """
                    dbg_parse(2, "wind_speed_raw=%03x wind_dir_raw=0x%03x" %
                              (wind_speed_raw, wind_dir_raw))

                    # filter occasional raw wind speed spikes
                    if self.lastWindRaw != -1 \
                            and wind_speed_raw > self.SPIKE_THRESHOLD \
                            and wind_speed_raw > self.lastWindRaw * self.SPIKE_RATIO:
                        loginf("wind speed spiked over limit, ignoring wind data: %s/%s" %
                               (wind_speed_raw, self.lastWindRaw))
                        self.lastWindRaw = -1
                    else:
                        self.lastWindRaw = wind_speed_raw

                        # Vantage Pro and Pro2: 9-bit direction, as the console converts it
                        wind_dir_raw9 = wind_dir_raw * 2 + ((wind_byte4 >> 1) & 1)
                        wind_dir_pro = self.calc_wind_dir_pro(wind_dir_raw9)

                        # Vantage Vue
                        wind_dir_vue = wind_dir_raw * 1.40625 + 0.3

                        # wind speed correction by raw speed and direction
                        wind_speed_ec = self.calc_wind_speed_ec(wind_speed_raw, wind_dir_pro)

                        data['wind_speed_ec'] = wind_speed_ec
                        data['wind_speed_raw'] = wind_speed_raw

                        if station_type == 'vp2':
                            data['wind_dir'] = wind_dir_pro
                            data['wind_speed'] = wind_speed_ec * MPH_TO_MPS
                        else:
                            data['wind_dir'] = wind_dir_vue
                            data['wind_speed'] = wind_speed_raw * MPH_TO_MPS

                        dbg_parse(2, "WS=%s WD=%s WS_raw=%s WS_ec=%s WD_raw=%s WD_raw9=%s WD_pro=%s WD_vue=%s" %
                                  (data['wind_speed'], data['wind_dir'], wind_speed_raw, wind_speed_ec,
                                   wind_dir_raw, wind_dir_raw9, wind_dir_pro, wind_dir_vue))

                # data from both iss sensors and extra sensors on
                # Anemometer Transport Kit
                message_type = (pkt[0] >> 4 & 0xF)
                if message_type == 2:
                    # supercap voltage (Vue only) max: 0x3FF (1023)
                    # message example:
                    # I 103 20 4 C3 D4 C1 81 89 EE  -77 2562520 -70
                    """When the raw values are divided by 300 the maximum
                    voltage of the super capacitor will be about 2.8 V. This
                    is close to its maximum operating voltage of 2.7 V
                    """
                    supercap_volt_raw = ((pkt[3] << 2) + (pkt[4] >> 6)) & 0x3FF
                    if supercap_volt_raw != 0x3FF:
                        data['supercap_volt'] = supercap_volt_raw / 300.0
                        dbg_parse(2, "supercap_volt_raw=0x%03x value=%s" %
                                  (supercap_volt_raw, data['supercap_volt']))
                elif message_type == 4:
                    # uv
                    # message examples:
                    # I 103 40 00 00 12 45 00 B5 2A  -78 2562444 -24
                    # I 103 41 0 DE FF C3 0 A9 8D  -65 2624976 -38 (no sensor)
                    if data['channel'] == self.channels['uv'] or self.channels['uv'] == -1:
                        uv_raw = ((pkt[3] << 2) + (pkt[4] >> 6)) & 0x3FF
                        if uv_raw != 0x3FF:
                            data['uv'] = uv_raw / 50.0
                            dbg_parse(2, "uv_raw=%04x value=%s" % (uv_raw, data['uv']))
                elif message_type == 5:
                    # rain rate
                    # message examples:
                    # I 104 50 0 0 FF 75 0 48 5B  -77 2562452 140 (no rain)
                    # I 101 50 0 0 FE 75 0 7F 6B  -66 2562464 68 (light_rain)
                    # I 100 50 0 0 1B 15 0 3F 80  -67 2562448 -95 (heavy_rain)
                    # I 102 51 0 DB FF 73 0 11 41  -65 5249944 202 (no sensor)
                    """ The published rain_rate formulas differ from each
                    other. For both light and heavy rain we like to know a
                    'time between tips' in s. The rain_rate then would be:
                    3600 [s/h] / time_between_tips [s] * 0.2 [mm] = xxx [mm/h]
                    """
                    time_between_tips_raw = ((pkt[4] & 0x30) << 4) + pkt[3]  # typical: 64-1022
                    dbg_parse(2, "time_between_tips_raw=%03x (%s)" %
                              (time_between_tips_raw, time_between_tips_raw))
                    if data['channel'] == iss_ch:  # rain sensor is present
                        if time_between_tips_raw == 0x3FF:
                            # no rain
                            rain_rate = 0
                            dbg_parse(3, "no_rain=%s mm/h" % rain_rate)
                        elif pkt[4] & 0x40 == 0:
                            # heavy rain. typical value:
                            # 64/16 - 1020/16 = 4 - 63.8 (180.0 - 11.1 mm/h)
                            time_between_tips = time_between_tips_raw / 16.0
                            rain_rate = 3600.0 / time_between_tips * rain_per_tip
                            dbg_parse(2, "heavy_rain=%s mm/h, time_between_tips=%s s" %
                                      (rain_rate, time_between_tips))
                        else:
                            # light rain. typical value:
                            # 64 - 1022 (11.1 - 0.8 mm/h)
                            time_between_tips = time_between_tips_raw
                            rain_rate = 3600.0 / time_between_tips * rain_per_tip
                            dbg_parse(2, "light_rain=%s mm/h, time_between_tips=%s s" %
                                      (rain_rate, time_between_tips))
                        data['rain_rate'] = rain_rate
                elif message_type == 6:
                    # solar radiation
                    # message examples
                    # I 104 61 0 DB 0 43 0 F4 3B  -66 2624972 121
                    # I 104 60 0 0 FF C5 0 79 DA  -77 2562444 137 (no sensor)
                    if data['channel'] == self.channels['solar'] or self.channels['solar'] == -1:
                        sr_raw = ((pkt[3] << 2) + (pkt[4] >> 6)) & 0x3FF
                        if sr_raw < 0x3FE:
                            data['solar_radiation'] = sr_raw * 1.757936
                            dbg_parse(2, "solar_radiation_raw=0x%04x value=%s"
                                      % (sr_raw, data['solar_radiation']))
                elif message_type == 7:
                    # solar cell output / solar power (Vue only)
                    # message example:
                    # I 102 70 1 F5 CE 43 86 58 E2  -77 2562532 173
                    """When the raw values are divided by 300 the voltage comes
                    in the range of 2.8-3.3 V measured by the machine readable
                    format
                    """
                    solar_power_raw = ((pkt[3] << 2) + (pkt[4] >> 6)) & 0x3FF
                    if solar_power_raw != 0x3FF:
                        data['solar_power'] = solar_power_raw / 300.0
                        dbg_parse(2, "solar_power_raw=0x%03x solar_power=%s"
                                  % (solar_power_raw, data['solar_power']))
                elif message_type == 8:
                    # outside temperature
                    # message examples:
                    # I 103 80 00 00 33 8D 00 25 11  -78 2562444 -25 (digital temp)

                    # I 100 81 00 00 59 45 00 A3 E6  -89 2624956 -42 (analog temp)
                    # I 104 81 00 DB FF C3 00 AB F8  -66 2624980 125 (no sensor)
                    # I 100 87 00 00 FF F5 00 3F 36  -36 2999560 -5 (no sensor - 2024 transmitter)
                    temp_raw = (pkt[3] << 4) + (pkt[4] >> 4)  # 12-bits temp value
                    if temp_raw != 0xFFC and temp_raw != 0xFFF:
                        if pkt[4] & 0x8:
                            # digital temp sensor - value is twos-complement
                            temp_raw = -(temp_raw ^ 0xFFF) if pkt[3] & 0x80 else temp_raw
                            temp_f = temp_raw / 10.0
                            temp_c = weewx.wxformulas.FtoC(temp_f)  # C
                            dbg_parse(2, "digital temp_raw=0x%03x temp_f=%s temp_c=%s"
                                      % (temp_raw, temp_f, temp_c))
                        else:
                            # analog sensor (thermistor)
                            temp_raw >>= 2  # 10-bits temp value
                            temp_c = Meteostick.calculate_thermistor_temp(temp_raw)
                            dbg_parse(2, "thermistor temp_raw=0x%03x temp_c=%s" % (temp_raw, temp_c))
                        if data['channel'] == th1_ch:
                            data['temp_1'] = temp_c
                        elif data['channel'] == th2_ch:
                            data['temp_2'] = temp_c
                        else:
                            data['temperature'] = temp_c
                elif message_type == 9:
                    # 10-min wind gust
                    # message examples:
                    # I 102 91 0 DB 0 3 E 89 85  -66 2624972 204
                    # I 102 90 0 0 0 5 0 31 51  -75 2562456 223 (no sensor)
                    gust_raw = pkt[3]  # mph
                    gust_index_raw = pkt[5] >> 4
                    if not (gust_raw == 0 and gust_index_raw == 0):
                        dbg_parse(2, "W10=%s gust_index_raw=%s" %
                                  (gust_raw, gust_index_raw))
                        # don't store the 10-min gust data because there is no
                        # field for it reserved in the standard wview schema
                elif message_type == 0xA:
                    # outside humidity
                    # message examples:
                    # I 101 A0 00 00 C9 3D 00 2A 87  -76 2562432 54
                    # I 100 A1 00 DB 00 03 00 47 C7  -67 5249932 -130 (no sensor)
                    humidity_raw = ((pkt[4] >> 4) << 8) + pkt[3]
                    if humidity_raw != 0:
                        humidity = humidity_raw / 10.0
                        if data['channel'] == th1_ch:
                            data['humid_1'] = humidity
                        elif data['channel'] == th2_ch:
                            data['humid_2'] = humidity
                        else:
                            data['humidity'] = humidity
                        dbg_parse(2, "humidity_raw=0x%03x value=%s" % (humidity_raw, humidity))
                elif message_type == 0xC:
                    # unknown message
                    # message example:
                    # I 101 C1 4 D0 0 1 0 E9 A4  -69 2624968 56
                    # As we have seen after one day of received data
                    # pkt[3] and pkt[5] are always zero;
                    # pckt[4] has values 0-3 (ATK) or 5 (temp/hum)
                    dbg_parse(3, "unknown pkt[3]=0x%02x pkt[4]=0x%02x pkt[5]=0x%02x" %
                              (pkt[3], pkt[4], pkt[5]))
                elif message_type == 0xE:
                    # rain
                    # message examples:
                    # I 103 E0 0 0 5 5 0 9F 3D  -78 2562416 -28
                    # I 101 E1 0 DB 80 3 0 16 8D  -67 5249956 37 (no sensor)
                    rain_count_raw = pkt[3]
                    """We have seen rain counters wrap around at 127 and
                    others wrap around at 255.  When we filter the highest
                    bit, both counter types will wrap at 127.
                    pkt[5] == 0 is an extra check for bogus packets that pass CRC checks
                    """
                    if rain_count_raw != 0x80 and pkt[5] == 0:
                        rain_count = rain_count_raw & 0x7F  # skip high bit
                        data['rain_count'] = rain_count
                        dbg_parse(2, "rain_count_raw=0x%02x value=%s" %
                                  (rain_count_raw, rain_count))
                else:
                    # unknown message type
                    logerr("unknown message type 0x%01x" % message_type)

            elif data['channel'] == ls_ch:
                # leaf and soil station
                data['bat_leaf_soil'] = battery_low
                data_type = pkt[0] >> 4
                if data_type == 0xF:
                    data_subtype = pkt[1] & 0x3
                    sensor_num = ((pkt[1] & 0xe0) >> 5) + 1
                    temp_c = DEFAULT_SOIL_TEMP
                    temp_raw = ((pkt[3] << 2) + (pkt[5] >> 6)) & 0x3FF
                    potential_raw = ((pkt[2] << 2) + (pkt[4] >> 6)) & 0x3FF

                    if data_subtype == 1:
                        # soil moisture
                        # message examples:
                        # I 102 F2 9 1A 55 C0 0 62 E6  -51 2687524 207
                        # I 104 F2 29 FF FF C0 C0 F1 EC  -52 2687408 124 (no sensor)
                        if pkt[3] != 0xFF:
                            # soil temperature
                            temp_c = Meteostick.calculate_thermistor_temp(temp_raw)
                            data['soil_temp_%s' % sensor_num] = temp_c
                            dbg_parse(2, "soil_temp_%s=%s 0x%03x" %
                                      (sensor_num, temp_c, temp_raw))
                        if pkt[2] != 0xFF:
                            # soil moisture potential
                            # Lookup soil moisture potential in SM_MAP
                            norm_fact = 0.009  # Normalize potential_raw
                            soil_moisture = Meteostick.lookup_potential(
                                "soil_moisture", norm_fact,
                                potential_raw, temp_c, SM_MAP)
                            data['soil_moisture_%s' % sensor_num] = soil_moisture
                            dbg_parse(2, "soil_moisture_%s=%s 0x%03x" %
                                      (sensor_num, soil_moisture, potential_raw))
                    elif data_subtype == 2:
                        # leaf wetness
                        # message examples:
                        # I 100 F2 A D4 55 80 0 90 6  -53 2687516 -121
                        # I 101 F2 2A 0 FF 40 C0 4F 5  -52 2687404 43 (no sensor)
                        if pkt[3] != 0xFF:
                            # leaf temperature
                            temp_c = Meteostick.calculate_thermistor_temp(temp_raw)
                            data['leaf_temp_%s' % sensor_num] = temp_c
                            dbg_parse(2, "leaf_temp_%s=%s 0x%03x" %
                                      (sensor_num, temp_c, temp_raw))
                        if pkt[2] != 0:
                            # leaf wetness potential
                            # Lookup leaf wetness potential in LW_MAP
                            norm_fact = 0.0  # Do not normalize potential_raw
                            leaf_wetness = Meteostick.lookup_potential(
                                "leaf_wetness", norm_fact,
                                potential_raw, temp_c, LW_MAP)
                            data['leaf_wetness_%s' % sensor_num] = leaf_wetness
                            dbg_parse(2, "leaf_wetness_%s=%s 0x%03x" %
                                      (sensor_num, leaf_wetness, potential_raw))
                    else:
                        logerr("unknown subtype '%s' in '%s'" % (data_subtype, raw))

            else:
                logerr("unknown station with channel: %s, raw message: %s" %
                       (data['channel'], raw))
        elif parts[0] == '#':
            loginf("raw: %s" % raw)
        else:
            logerr("unknown sensor identifier '%s' in %s" % (parts[0], raw))
        return data

    def correct_temp_in(self, temp):
        new_temp = temp + self.intemp_corr
        logdbg("correct_temp_in: old_temp: %f, new_temp: %f" % (temp, new_temp))
        return new_temp

    def correct_rh_in(self, rh, temp):
        dp = 243.04 * (math.log(rh / 100.0) + ((17.625 * temp) / (243.04 + temp))) /\
             (17.625 - math.log(rh / 100.0) - ((17.625 * temp) / (243.04 + temp)))
        new_temp = temp + self.intemp_corr
        new_rh = 100 * (math.exp((17.625 * dp) / (243.04 + dp)) / math.exp((17.625 * new_temp) / (243.04 + new_temp)))
        logdbg("correct_rh_in: old_temp: %f, new_temp: %f, old_rh: %f, new_rh: %f" % (temp, new_temp, rh, new_rh))
        return new_rh

    # Wind direction in degrees from the 9-bit raw value of a Vantage Pro/Pro2 ISS: 360 at the potentiometer's
    # dead band (0), 5..355 otherwise
    @staticmethod
    def calc_wind_dir_pro(raw9):
        if raw9 == 0:
            return 360
        if raw9 == 1:
            return 5
        if raw9 >= 510:
            return 355
        return int((raw9 - 1) / 509.4 * 344.0 + 8.0 + 0.5)

    # Corrected wind speed in mph from the lookup table, by raw mph and direction in degrees
    def calc_wind_speed_ec(self, raw_mph, wind_dir):
        return self.windcal_tab[raw_mph * self.WINDCAL_DIRS + int(wind_dir)]

    @staticmethod
    def calculate_thermistor_temp(temp_raw):
        """ Decode the raw thermistor temperature, then calculate the actual
        thermistor temperature and the leaf_soil potential, using Davis' formulas.
        see: https://github.com/cmatteri/CC1101-Weather-Receiver/wiki/Soil-Moisture-Station-Protocol
        :param temp_raw: raw value from sensor for leaf wetness and soil moisture
        """

        # Convert temp_raw to a resistance (R) in kiloOhms
        a = 18.81099
        b = 0.0009988027
        r = a / (1.0 / temp_raw - b) / 1000  # k ohms

        # Steinhart-Hart parameters
        s1 = 0.002783573
        s2 = 0.0002509406
        try:
            thermistor_temp = 1 / (s1 + s2 * math.log(r)) - 273
            dbg_parse(3, 'r (k ohm) %s temp_raw %s thermistor_temp %s' %
                      (r, temp_raw, thermistor_temp))
            return thermistor_temp
        except (ValueError, TypeError) as e:
            logerr('thermistor_temp failed for temp_raw %s r (k ohm) %s, error: %s' % (temp_raw, r, e))
        return DEFAULT_SOIL_TEMP

    @staticmethod
    def lookup_potential(sensor_name, norm_fact, sensor_raw, sensor_temp, lookup):
        """Look up potential based upon a normalized raw value (i.e. temp corrected
        for DEFAULT_SOIL_TEMP) and a linear function between two points in the
        lookup table.
        :param lookup: a table with both sensor_raw_norm values and corresponding
                       potential values. the table is composed for a specific
                       norm-factor.
        :param sensor_temp: sensor temp in C
        :param sensor_raw: sensor raw potential value
        :param norm_fact: temp correction factor for normalizing sensor-raw values
        :param sensor_name: string used in debug messages
        """

        # normalize raw value for standard temperature (DEFAULT_SOIL_TEMP)
        sensor_raw_norm = sensor_raw * (1 + norm_fact * (sensor_temp - DEFAULT_SOIL_TEMP))

        numcols = len(lookup[RAW])
        if sensor_raw_norm >= lookup[RAW][numcols - 1]:
            potential = lookup[POT][numcols - 1]  # preset potential to last value
            dbg_parse(2, "%s: temp=%s fact=%s raw=%s norm=%s potential=%s >= RAW=%s" %
                      (sensor_name, sensor_temp, norm_fact, sensor_raw,
                       sensor_raw_norm, potential, lookup[RAW][numcols - 1]))
        else:
            potential = lookup[POT][0]  # preset potential to first value
            # lookup sensor_raw_norm value in table
            for x in range(0, numcols):
                if sensor_raw_norm < lookup[RAW][x]:
                    if x == 0:
                        # 'pre zero' phase; potential = first value
                        dbg_parse(2, "%s: temp=%s fact=%s raw=%s norm=%s potential=%s < RAW=%s" %
                                  (sensor_name, sensor_temp, norm_fact, sensor_raw,
                                   sensor_raw_norm, potential, lookup[RAW][0]))
                        break
                    else:
                        # determine the potential value
                        potential_per_raw = \
                            (lookup[POT][x] - lookup[POT][x - 1]) / (lookup[RAW][x] - lookup[RAW][x - 1])
                        potential_offset = (sensor_raw_norm - lookup[RAW][x - 1]) * potential_per_raw
                        potential = lookup[POT][x - 1] + potential_offset
                        dbg_parse(2, "%s: temp=%s fact=%s raw=%s norm=%s potential=%s RAW=%s to %s POT=%s to %s " %
                                  (sensor_name, sensor_temp, norm_fact, sensor_raw,
                                   sensor_raw_norm, potential,
                                   lookup[RAW][x - 1], lookup[RAW][x],
                                   lookup[POT][x - 1], lookup[POT][x]))
                        break
        return potential


class MeteostickConfEditor(weewx.drivers.AbstractConfEditor):
    @property
    def default_stanza(self):
        return """
[Meteostick]
    # This section is for the Meteostick USB receiver.

    # The serial port to which the meteostick is attached, e.g., /dev/ttyS0
    port = /dev/ttyUSB0

    # Radio frequency to use between USB transceiver and console: US, EU or AU
    # US uses 915 MHz
    # EU uses 868.3 MHz
    # AU uses 915 MHz but has different frequency hopping values than US
    transceiver_frequency = EU

    # A channel has value 0-8 where 0 indicates not present
    # The channel of the Vantage Vue, Pro, or Pro2 ISS
    iss_channel = 1
    # Additional channels apply only to Vantage Pro or Pro2
    anemometer_channel = 0
    leaf_soil_channel = 0
    temp_hum_1_channel = 0
    temp_hum_2_channel = 0
    
    # these are optional and mainly for bogus data filtering
    # -1 means autodetect from data packets (default); 0 means no sensor at all; 1..8 sets the station
    solar_channel = 0
    uv_channel = 0

    # Rain bucket type: 0 is 0.01 inch per tip, 1 is 0.2 mm per tip
    rain_bucket_type = 1

    # meteoRX (VPTools) receivers only: AFC mode, 0 = off, 1..50 = software
    # AFC limited to that many kHz, h = the radio's own AFC.  Not sent if unset.
    # afc = 12

    # The driver to use
    driver = user.meteostick
"""

    def prompt_for_settings(self):
        settings = dict()
        print("Specify the serial port on which the meteostick is connected,")
        print("for example /dev/ttyUSB0 or /dev/ttyS0")
        settings['port'] = self._prompt('port', Meteostick.DEFAULT_PORT)
        print("Specify the frequency between the station and the meteostick,")
        print("one of US (915 MHz), EU (868.3 MHz), or AU (915 MHz)")
        settings['transceiver_frequency'] = self._prompt('frequency', 'EU', ['US', 'EU', 'AU'])
        print("Specify the type of the station (vp2 or vue)")
        settings['station_type'] = self._prompt('station_type', Meteostick.DEFAULT_STATION_TYPE, ['vp2', 'vue'])
        print("Specify the type of the rain bucket,")
        print("either 0 (0.01 inches per tip) or 1 (0.2 mm per tip)")
        settings['rain_bucket_type'] = self._prompt('rain_bucket_type', MeteostickDriver.DEFAULT_RAIN_BUCKET_TYPE)
        print("Specify the channel of the ISS (1-8)")
        settings['iss_channel'] = self._prompt('iss_channel', 1)
        print("Specify the channel of the Anemometer Transmitter Kit (0=none; 1-8)")
        settings['anemometer_channel'] = self._prompt('anemometer_channel', 0)
        print("Specify the channel of the Leaf & Soil station (0=none; 1-8)")
        settings['leaf_soil_channel'] = self._prompt('leaf_soil_channel', 0)
        print("Specify the channel of the first Temp/Humidity station (0=none; 1-8)")
        settings['temp_hum_1_channel'] = self._prompt('temp_hum_1_channel', 0)
        print("Specify the channel of the second Temp/Humidity station (0=none; 1-8)")
        settings['temp_hum_2_channel'] = self._prompt('temp_hum_2_channel', 0)
        print("Specify the channel of the station with solar sensor (0=none; 1-8)")
        settings['solar_channel'] = self._prompt('solar_channel', 0)
        print("Specify the channel of the station with UV sensor (0=none; 1-8)")
        settings['uv_channel'] = self._prompt('uv_channel', 0)
        return settings


class MeteostickConfigurator(weewx.drivers.AbstractConfigurator):
    def add_options(self, _parser):
        super(MeteostickConfigurator, self).add_options(_parser)
        _parser.add_option(
            "--info", dest="info", action="store_true",
            help="display meteostick configuration")
        _parser.add_option(
            "--show-options", dest="opts", action="store_true",
            help="display meteostick command options")
        _parser.add_option(
            "--set-verbose", dest="verbose", metavar="X", type=int,
            help="set verbose: 0=off, 1=on; default off")
        # note: dest cannot be 'debug' - the base configurator already uses
        # that for its own --debug flag
        _parser.add_option(
            "--set-debug", dest="set_debug", metavar="X", type=int,
            help="set debug: 0=off, 1=on; default off")
        # bug in meteostick: according to docs, 0=high, 1=low
        _parser.add_option(
            "--set-ledmode", dest="led", metavar="X", type=int,
            help="set led mode: 1=high 0=low; default low")
        _parser.add_option(
            "--set-bandwidth", dest="bandwidth", metavar="X", type=int,
            help="set bandwidth: "
                 "0=narrow: best for Davis sensors, "
                 "1=normal: for reading retransmitted packets, "
                 "2=wide: for Ambient stations); default narrow")
        _parser.add_option(
            "--set-probe", dest="probe", metavar="X", type=int,
            help="set probe: 0=off, 1=on; default off")
        _parser.add_option(
            "--set-repeater", dest="repeater", metavar="X", type=int,
            help="set repeater: 0-255; default 255")
        _parser.add_option(
            "--set-channel", dest="channel", metavar="X", type=int,
            help="set channel: 0-255; default 255")

    def do_options(self, options, _parser, config_dict, prompt):
        driver = MeteostickDriver(None, config_dict)
        info = driver.station.reset()
        if options.info:
            print(info)
        cfg = {
            'v': options.verbose,
            'd': options.set_debug,
            'l': options.led,
            'b': options.bandwidth,
            'p': options.probe,
            'r': options.repeater,
            'c': options.channel}
        for opt in cfg:
            if cfg[opt] is not None:
                cmd = '%s%d' % (opt, cfg[opt])
                print("set station parameter %s" % cmd)
                driver.station.send_command(cmd)
        if options.opts:
            response = driver.station.send_command('?')
            print(response)
        driver.closePort()

# define a main entry point for basic testing of the station without weewx
# engine and service overhead.  invoke this as follows:
#
# PYTHONPATH=/etc/weewx/bin python3 /etc/weewx/bin/user/meteostick.py


if __name__ == '__main__':
    import argparse

    logging.basicConfig(level=logging.DEBUG,
                        format='%(asctime)s meteostick: %(levelname)s %(message)s')

    parser = argparse.ArgumentParser(description='meteoRX/meteostick driver test harness')
    parser.add_argument('--version', dest='version', action='store_true',
                        help='display driver version')
    parser.add_argument('--station-type', dest='station_type', metavar='STATION_TYPE',
                        help='station type, either vp2 or vue',
                        default=Meteostick.DEFAULT_STATION_TYPE)
    parser.add_argument('--port', dest='port', metavar='PORT',
                        help='serial port to which the station is connected',
                        default=Meteostick.DEFAULT_PORT)
    parser.add_argument('--baud', dest='baud', metavar='BAUDRATE', type=int,
                        help='serial port baud rate',
                        default=Meteostick.DEFAULT_BAUDRATE)
    parser.add_argument('--freq', dest='freq', metavar='FREQUENCY',
                        help='comm frequency, either US (915MHz) or EU (868MHz)',
                        default=Meteostick.DEFAULT_FREQUENCY)
    parser.add_argument('--rfs', dest='rfs', metavar='RF_SENSITIVITY', type=int,
                        help='RF sensitivity in dB',
                        default=Meteostick.DEFAULT_RF_SENSITIVITY)
    parser.add_argument('--afc', dest='afc', metavar='AFC',
                        help='meteoRX AFC mode: 0=off, 1..50=software AFC limit in kHz, h=radio AFC')
    parser.add_argument('--iss-channel', dest='c_iss', metavar='ISS_CHANNEL',
                        type=int, help='channel for ISS', default=1)
    parser.add_argument('--anemometer-channel', dest='c_a',
                        metavar='ANEMOMETER_CHANNEL', type=int,
                        help='channel for anemometer', default=0)
    parser.add_argument('--leaf-soil-channel', dest='c_ls',
                        metavar='LEAF_SOIL_CHANNEL', type=int,
                        help='channel for leaf-soil', default=0)
    parser.add_argument('--th1-channel', dest='c_th1', metavar='TH1_CHANNEL',
                        type=int, help='channel for T/H sensor 1', default=0)
    parser.add_argument('--th2-channel', dest='c_th2', metavar='TH2_CHANNEL',
                        type=int, help='channel for T/H sensor 2', default=0)
    parser.add_argument('--solar-channel', dest='c_solar', metavar='SOLAR_CHANNEL',
                        type=int, help='channel for solar sensor', default=-1)
    parser.add_argument('--uv-channel', dest='c_uv', metavar='UV_CHANNEL',
                        type=int, help='channel for UV sensor', default=-1)
    opts = parser.parse_args()

    if opts.version:
        print("meteostick driver version %s" % DRIVER_VERSION)
        exit(0)

    with Meteostick(port=opts.port, baudrate=opts.baud,
                    transceiver_frequency=opts.freq,
                    iss_channel=int(opts.c_iss),
                    anemometer_channel=int(opts.c_a),
                    leaf_soil_channel=int(opts.c_ls),
                    temp_hum_1_channel=int(opts.c_th1),
                    temp_hum_2_channel=int(opts.c_th2),
                    solar_channel=int(opts.c_solar),
                    uv_channel=int(opts.c_uv),
                    rf_sensitivity=int(opts.rfs),
                    afc=opts.afc,
                    station_type=opts.station_type) as s:
        while True:
            print(time.time(), s.get_readings())
