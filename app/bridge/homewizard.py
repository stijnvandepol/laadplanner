"""Make a token for a HomeWizard device (local API v2): ``python -m bridge.homewizard <address>``.

Press the button of the device when asked. The token is printed once; fill it in on the Start tab.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

from .drivers import TIMEOUT_S, DriverError
from .drivers.homewizard_tls import opener

SCHEME = 'https'
TRIES = 30


def main(argv: list[str] | None = None, pause: float = 2) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or any(c in argv[0] for c in '/?#@ '):
        print('usage: python -m bridge.homewizard <address of the device>')
        return 2
    url = f'{SCHEME}://{argv[0]}/api/user'
    request = urllib.request.Request(
        url,
        data=json.dumps({'name': 'local/laadplanner'}).encode(),
        headers={'Content-Type': 'application/json', 'X-Api-Version': '2'},
    )
    print('Press the button on the device (a kWh meter: hold the Wi-Fi button for 1 to 3 seconds).')
    for _ in range(TRIES):
        try:
            with opener(url).open(request, timeout=TIMEOUT_S) as answer:
                print('Token:', json.load(answer)['token'])
                return 0
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            if code != 403:  # 403: the button was not pressed yet
                print(f'The device answered with HTTP {code}.')
                return 1
        except (OSError, ValueError, KeyError, DriverError) as exc:
            print(f'Not reachable: {exc}')
            return 1
        time.sleep(pause)
    print('The button was not pressed in time.')
    return 1


if __name__ == '__main__':
    sys.exit(main())
