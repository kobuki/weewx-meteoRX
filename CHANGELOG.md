# Changelog

The entries follow the driver version logged at startup (`driver version is YYYYMMDDNN`).

## 2026121901, 2026-12-19

- Fixed: with `station_type = vue`, the Vue's message type 6 (it has no solar sensor) gave a constant solar radiation of 1.76 W/m²; message types 4 and 6 are ignored for the Vue.
- Changed: the Vue wind direction is decoded from 9 bits (byte 2 and bit 1 of byte 4) and rounded to whole degrees 1-360, with 360 for north (was 8 bits, unrounded, 0.3-358.9).

## 2026120701, 2026-12-07

Many conversion routines have been enhanced to align better with original receivers and consoles.

- Fixed: the rain counter restarting at 0x80 after a transmitter reset was counted as up to 127 tips; the tips since the restart are counted now. A jump of 81 tips or more is ignored and logged.
- Fixed: soil moisture was temperature-compensated too weakly: up to 57 cb low at 5 °C and 23 cb high at 35 °C. It is the console's formula now, 0-200 cb in whole numbers.
- Fixed: negative digital outside temperatures were 0.1 °F too high, and -0.1 °F and -0.4 °F were dropped as no-sensor values.
- Fixed: a rain rate packet with a zero time between tips is ignored; it failed with a division by zero and was logged as a parse error.
- Fixed: typo in the log warning for a channel without data ("reveived").
- Added: optional `rain_channel` setting for a standalone rain station; the rain rate and rain counter are read from that channel only, and its battery is reported as `bat_rain`. The default is the ISS channel, 0 = no rain gauge.
- Added: a shorted thermistor input (above 117 °C) gives no value and is logged at most hourly per input.
- Changed: thermistor temperatures (leaf/soil, analog ISS and temperature stations) are calculated with the Steinhart-Hart equation of the 10 kOhm Type II thermistor with a 20 kOhm pull-up. Analog ISS temperatures use all 12 bits, solar radiation too.
- Changed: UV index is raw / 51.125 as on the console (was raw / 50, 2.2 % higher).
- Changed: leaf wetness is the console's 0-15 in whole steps; raw values below 100 are no sensor.
- Changed: no-sensor and range limits as on the console: UV from raw 1015, solar from raw 4060, humidity from raw 1001 on current sensors.
- Changed: message type 3, which the Vantage Vue ISS sends in every 60th slot, is logged at debug level and ignored as on the console.
- Changed: the wind speed correction is calculated in the driver from 16 direction points and its low-speed term; windcal.dat is no longer installed or read (the corrected speeds are the same). A windcal.dat left from an earlier version is not used and can be deleted.

## 2026112401, 2026-11-24

- Changed: the wind direction is decoded from 9 bits (byte 2 and bit 1 of byte 4) and converted to whole degrees as the console does: 5-355, and 360 for north. Resolution is about 0.7 degrees instead of 1.35.
- Changed: the wind speed correction is the console's, for all speeds (it covered 3-150 mph only). windcal.dat holds the corrected mph for raw 0-255 mph and 0-360 degrees; a windcal.dat in the old format stops the driver at startup.
- Fixed: the corrected wind speed differed from the console's by 1-3 mph for winds from about 165-175 degrees, and the direction by up to 1.5 degrees.
- Fixed: packets flagged as having no anemometer (byte 4, bit 2) no longer give wind data.

## 2026110701, 2026-11-07

- Reset sends a bare line end before the reset command, and sends the reset again if the receiver answers it with an error: line noise from the host booting could sit in the receiver's command buffer, turn the reset into a bad command, and make startup fail after 30 s with "No 'ready' response".

## 2026110601, 2026-11-06

- Reset waits for the receiver's banner after the reset command: a receiver reset again when its port was opened (DTR over a network serial bridge) used to process the configuration only after its second boot, and the replies were logged against the wrong commands.
- Configure checks the settings in a final '?' status line and sends the configuration again if any differ (up to 3 times, then fails).

## 2026110201, 2026-11-02

- `iss_channel = 0` is accepted, so any station type can be configured without an ISS (it used to fail at startup with "negative shift count"); a channel outside 0-8, or no transmitter at all, now stops with a clear error.

## 2026102901, 2026-10-29

- RF summary: one row per channel, listing every station type configured on it, instead of one row per station type with duplicated numbers; solar and uv set to any channel (-1) no longer print the fake channel's stats.
- RF summary: right-aligned columns without brackets, and only the average frequency offset (fei_avg) instead of average and last.

## 2026102701, 2026-10-27

- New afc option for meteoRX (VPTools) receivers: 0 = off, 1..50 = software AFC limited to that many kHz, h = the radio's own AFC; sent as the 'a' command before the band is set, and only when configured.
- Parse the frequency offset that meteoRX appends to raw packets, and show its average and last value per channel in the RF summary.

## 2026081601, 2026-08-16

- Require weewx 5.0 or newer; drop the weewx 3/4 compatibility shims.
- Log through the standard logging module only; syslog is no longer imported.
- Replaced optparse with argparse in the standalone entry point.
- Use the pyserial 3.x API (in_waiting, reset_input_buffer) instead of the deprecated camelCase aliases.
- Decode serial input with errors='replace' so line noise cannot raise UnicodeDecodeError out of the loop packet generator.
- Parse raw packets as bytes and range-check them, instead of round-tripping through chr() and relying on an OverflowError that python 3 never raises.
- Fixed the configurator: --set-* options built a command by concatenating a str and an int (TypeError), --set-<x>=0 was silently ignored, --set-debug collided with the base configurator's --debug, and 'o' referenced an option that was never defined (AttributeError on every invocation).
- Fixed a KeyError in the debug log for humidity readings from a temp/hum station on channel temp_hum_1 or temp_hum_2.
- Parse failures log their traceback at debug level rather than printing it to stderr.
- Added tests/test_parse.py and tests/fakestick.py for hardware-free testing.

## 0.49, 2017-03-20

- Fix rain counter bug.

## 0.48, 2017-03-18

- Deal with bogus characters in readings.

## 0.47, 2017-01-22

- User-specified map augments the default instead of replacing it.

## 0.46, 2016-11-07

- Use the database_field = hardware_name pattern for sensor map.

## 0.45, 2016-09-29

- Eliminate unecessary unit conversions.
- Simplify some code.

## 0.44, 2016-09-29

- Fixed: output machine readable values in US format.
- Added: automatic selection of digital and analog temp sensors.
- Fixed: logic for analog temp sensors.

## 0.43, 2016-09-17

- Fixed: logic for outside temperature readings.

## 0.42, 2016-08-31

- Fixed: logic for raw signals of temp/hum stations.
- Changed: formula for wind_dir_raw.
- Changed: pct_good not sent to weewx at first (not full) archive period.
- Added: rf_sensitivity too low warnings.

## 0.41, 2016-07-08

- Added: custom receiver inHumidity support and other small fixes.
- Added: wind error correction code and associated metric system change.
- Fixed: Solar "sensor missing" fix by Luc.

## 0.40, 2016-06-09

- Added: routine new_archive_record.
- Changed: handling of rf_stats moved to new_archive_record.
- Changed: SM-MAP and LW_map settings.
- Changed: all debug levels from 1 to 2.
- Changed: removed rainRate from DEFAULT_SENSOR_MAP.
- Changed: packets with only a battery status are now skipped.
- Changed: made handling of rain_count more robust.
- Changed: pctgood is now rounded to the nearest integer value.
- Added: Raw rainrate value checked for no sensor.
- Fixed: battery status for leaf-soil station was missing.
- Changed: Removed debug code in leaf-soil section.

## 0.39, 2016-05-31

- Change: replaced calculate_soil_moisture by lookup_potential.
- Change: replaced calculate_leaf_wetness by lookup_potential.
- Change: no debug message if rain_count=128 (128=no sensor).
- Change: set wind_dir to None when wind_speed == 0 (or < 0.001).
- Added: set leaf_temp = soil_temp in machine format for channels 1 and 2.
- Change: soil moisture potential calulated with norm factor 0.009.
- Change: leaf wetness potential calulated with norm factor 0.0.

## 0.38, 2016-05-31

- Make the initialization process more robust.

## 0.37, 2016-05-25

- Changed: calculate_soil_moisture.
- Changed: calculate_leaf_wetness.
- Changed: tag for solar_power.
- Added: tag for supercap_volt.
- Fixed: formula for supercap voltage raw value (Vue only).
- Fixed: formula for uv raw value.
- Fixed: typo with light rain.
- Fixed: accuracy rain rate formula's.
- Fixed: formula for solar cell output raw value.
- Changed: explanation of unknown ATK message (0xC).
- Changed: the value of not connected soil temperature sensors.
- Changed: the value of not connected soil moisture sensors.
- Changed: the value of not connected leaf wetness sensors.

## 0.36, 2016-05-12

- Changed: logic for soil moisture.
- Changed: logic for leaf wetness.
- Fixed: formula for outtemp.
- Added: message examples.
- Fixed: handle TypeError when pctgood is None.
- Fixed: data of not-present leaf wetness sensors can have values 001 or 002.
- Changed: some logdbg messages into log_parse messages.
- Changed: some texts.

## 0.35, 2016-05-07

- Changed the way pct_good and pctgood are handled and calculated.
- Instead of METEOSTICK_CHANNEL we now use RAW_CHANNEL and MACHINE_CHANNEL.
- Changed the time when update_rf_summaries is run.
- Fixed self.output_format = fmt.lower().
- Fixed missing 'else' in parse.
- Added battery low stati for output raw.
- Changed dbg_parse levels.
- Unused leaf wetness sensor has raw value 0x002 where most others have 0x3FF.
- Changed coding in leaf-soil section.

## 0.34, 2016-05-06

- Default to 'raw' format not 'machine' format.
- RF stats are recorded only if `debug_rf` is enabled.
- Push parameters down to meteostick class.
- Keep wx calculations out of the driver and hardware code.
- Incorporated luc's transitional soil calculations.
- `rain_rate` is now in loop packets, but intentionally not in the sensor map.

## 0.33, 2016-04-29

- Default to raw format.

## 0.32, 2016-04-27

- Fixed bug in decode_soil.
- Checks to see if raw data not present.
- Change soil moisture formula.
- Added raw values of leaf_wetness to observations.
- Added leaf_temp formula.
- Minor log formatting changes.

## 0.31, 2016-04-26

- Added parsing of raw output.
- Added soil calculations.

## 0.15, 2016-04-24

- Ignore (and log) invalid rain count values.
- Track pct_good stats with rf stats.
- Fix log level of parsing messages.
- Added configurator for setting/getting meteostick parameters.
- Consolidate rf stat calculations.
- Eliminate redundant cmd sequences.

## 0.14, 2016-04-23

- Added RF signal tracking.

## 0.13, 2016-04-20

- Default rain bucket is 1 to match default frequency of EU.
- Added flag for debugging RF sensitivity.

## 0.12, 2016-04-20

- Added option to set RF sensitivity.
- Added support for australian frequencies.

## 0.11, 2016-04-13

- Use int for rain_count.

## 0.10, 2016-04-12

- Rain counter wraparound is 128 not 256.
- Prevent failure when empty sentence from meteostick.
- Catch parsing exceptions so that failures will not cause weewx to quit.
- Adjust log messages during startup.

## 0.9, 2016-04-11

- Always provide details about meteostick state.

## 0.8, 2016-04-09

- Minor code refactoring.
- Make default config stanza consistent.
- Individual indicators for each battery status.
- Remove wview-isms from sensor observation names.
- Make rain variables consistent.

## 0.6, 2016-03-23

- Added parameters for bucket type, transceiver frequency, and channels.
- Added support for soil moisture, extra temp, extra humid.

## 0.4, 2016-02-19

- Added mapping for rf_signal_1 to rxCheckPercent.

## 0.3, 2016-02-18

- No log of field rf_signal_*.
- No log for blank lines.
- Lines starting with # will be logged as info message.
- Changed format of B.

## 0.1, 2016-02-10

- Initial release.
