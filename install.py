# Installer for the meteoRX / meteostick driver
# Copyright 2016 Matthew Wall and the contributors
# Distributed under the terms of the GNU Public License (GPLv3)

import weewx

from weecfg.extension import ExtensionInstaller

REQUIRED_WEEWX = "5.0"

weewx.require_weewx_version("meteostick", REQUIRED_WEEWX)


def loader():
    return MeteostickInstaller()


class MeteostickInstaller(ExtensionInstaller):
    def __init__(self):
        super(MeteostickInstaller, self).__init__(
            version="2026120701",
            name='meteostick',
            description='Collect data from meteostick-like devices via serial port',
            files=[('bin/user', ['bin/user/meteostick.py'])]
            )
