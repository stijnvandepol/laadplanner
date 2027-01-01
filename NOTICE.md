# Notices

Laadplanner is licensed under the [MIT licence](LICENSE). This file lists third-party material that is in the
repository or the container image, what the code was written from, and which outside services it uses. It is not
legal advice. Checked 28 December 2026; "not verified" marks what was not checked.

## Files from others

### HomeWizard CA certificate (`app/bridge/drivers/homewizard_ca.pem`)

The certificate authority of HomeWizard B.V., used to check that the bridge talks to a real HomeWizard device.
Downloaded from the [HomeWizard API documentation](https://api-documentation.homewizard.com/docs/v2/authorization),
which states no redistribution licence. The same certificate is shipped in HomeWizard's own library
[python-homewizard-energy](https://github.com/homewizard/python-homewizard-energy)
(`homewizard_energy/v2/cacert.py`), licensed under the
[Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0). It is included here unchanged. How the bridge
checks the certificate (`homewizard_tls.py`) follows the same library.

Using HomeWizard's local API is subject to
[HomeWizard's own terms](https://api-documentation.homewizard.com/docs/introduction): personal, non-commercial use, and
no revenue from a product, system or software that uses the API.

### Recorded price answer (`tests/fixtures/sources/energyzero_2026-12-09.json`)

One day of hourly electricity prices as answered by the EnergyZero API, kept as a test fixture. It is not covered by the
MIT licence of this project. No licence for this data was found (not verified).

## In the container image only

| Component | Licence |
|---|---|
| [`python:3.12-slim`](https://hub.docker.com/_/python) base image: CPython, pip and Debian packages | PSF licence, pip MIT; each Debian package has its own, under `/usr/share/doc/*/copyright` in the image |
| [tzdata](https://pypi.org/project/tzdata/) 2025.2 | Apache License 2.0 |

The application itself uses only the Python standard library. The icons in `app/static/icons/` are a simple battery
drawing made for this project (not verified with the author), and no web fonts are shipped.

## Written from documentation of others

The device drivers implement protocols described in the sources below. They use facts from them (addresses, field
names, register numbers, frame layout); no source file was copied as far as is known (not compared line by line).

| Driver | Source | Licence of the source |
|---|---|---|
| `marstek_ct` | [AstraMeter](https://github.com/tomquist/AstraMeter), `docs/ct002-ct003-protocol.md`; the driver marks itself with the prefix `02a57e`, which AstraMeter's imitation meter does not answer | GPL-3.0 |
| `marstek_udp` | "Marstek Device Local API" (Marstek; an older revision was published in the `ha_marstek` repository, not verified) and field reports, such as [has-marstek-local-api](https://github.com/taurgis/has-marstek-local-api) (MIT), [ha-marstek-local-api](https://github.com/jaapp/ha-marstek-local-api) and [home-power](https://github.com/o-e-lytvynskyi/home-power) (no licence stated) | as listed |
| `anker_solix` | [ha-anker-solix-official](https://github.com/anker-charging/ha-anker-solix-official) | MIT |
| `indevolt` | [homeassistant-indevolt](https://github.com/INDEVOLT/homeassistant-indevolt) | none stated |
| `zendure` | [zenSDK](https://github.com/Zendure/zenSDK) | none stated |
| `sessy` | Sessy's API description (sessy.nl) | not verified |
| `homewizard_battery`, `homewizard_p1` | HomeWizard API documentation | see above |
| `homey_meter`, `homey_solar`, `homey_battery`, Homey scripts | Homey's Web API and HomeyScript documentation (Athom); for Marstek, the flow cards of the Homey app Marstek Venus Connector | not verified |
| `youless`, `shelly_em`, `esphome_p1`, `p1_telegram` | The makers' documentation, published integrations and the DSMR telegram format | not verified |

`generic_http`, the Modbus code and the loader for your own drivers implement no maker's protocol.

Supplier fees in `app/presets/leveranciers.json` were taken over from the comparison site salderingswijzer.nl, which
cites the suppliers' own pages; those pages are linked in the file. Battery figures in `app/presets/accus.json` come
from the maker's or seller's page named for each battery.

## Outside services

Your installation calls these itself, depending on your settings; none of the data is covered by this project's licence, and each provider can
change or stop its service.

| Service | Used for | Terms as found |
|---|---|---|
| [Open-Meteo](https://open-meteo.com/) | Sun and weather forecast | Weather data by Open-Meteo.com, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The free API is for [non-commercial use](https://open-meteo.com/en/terms), below 10,000 calls a day |
| [EpexPredictor](https://epexpredictor.batzill.com/) ([source](https://github.com/b3nn0/EpexPredictor), BSD-3-Clause) | Price forecast | Free on a fair-use basis, no guarantee. Price data CC BY 4.0 from [energy-charts.info](https://api.energy-charts.info/) and [ENTSO-E](https://transparency.entsoe.eu/); weather by Open-Meteo.com |
| Frank Energie (`graphql.frankenergie.nl`) | Quarter prices | Public endpoint; no API terms found (not verified) |
| EnergyZero (`api.energyzero.nl`) | Day-ahead prices | Public endpoint; no terms or rate limit found (not verified) |
| Anthropic API | Optional weekly review, with your own key | Your own agreement with Anthropic |

## Trademarks and affiliation

Laadplanner is an independent open-source project. It is not affiliated with, endorsed by or supported by Athom (Homey),
Marstek, HomeWizard, Zendure, Sessy, Anker, Indevolt, Shelly, YouLess, Frank Energie, EnergyZero or any other company
named in it. Product and company names are trademarks of their owners and are used only to say what Laadplanner works
with.

*Nederlands:* Laadplanner is een onafhankelijk opensourceproject en is niet verbonden aan, goedgekeurd door of
ondersteund door de genoemde merken en leveranciers. Merknamen zijn van hun eigenaren.
