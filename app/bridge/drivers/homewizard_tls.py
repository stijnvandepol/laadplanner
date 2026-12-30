"""HTTPS to HomeWizard devices (local API v2): their certificate is checked against HomeWizard's CA.

The CA certificate is HomeWizard's own file (api-documentation.homewizard.com, downloaded 25 Dec 2026, valid to
Dec 2031), ``homewizard_ca.pem`` next to this module. The name in a device's
certificate is ``appliance/<kind>/<serial>`` and not its address, so the name is not checked: any genuine HomeWizard
device passes.
"""

from __future__ import annotations

import ssl
import urllib.request
from pathlib import Path

from . import OPENER, DriverError, _NoRedirect

CA_FILE = Path(__file__).with_name('homewizard_ca.pem')


def opener(url: str) -> urllib.request.OpenerDirector:
    if not url.startswith('https:'):
        return OPENER
    if not CA_FILE.is_file():
        raise DriverError('the certificate of HomeWizard is not installed (homewizard_ca.pem)')
    context = ssl.create_default_context(cafile=str(CA_FILE))
    context.check_hostname = False
    # as HomeWizard's own library does (python-homewizard-energy): without Python's strict checks, which refuse a CA
    # of the old kind (X.509 v1) as theirs is
    context.verify_flags = ssl.VERIFY_X509_PARTIAL_CHAIN
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context), _NoRedirect
    )
