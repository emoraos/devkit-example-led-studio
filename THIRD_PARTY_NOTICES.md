# Third-party notices

LED Studio application source, tests and documentation use the [MIT License](LICENSE). The source distribution and wheel contain Studio's own code and notice. Dependencies are installed separately and retain their license terms.

| Component | Use | License |
| --- | --- | --- |
| Finnox SDK | Device interface | MIT, see the `LICENSE` in the SDK distribution |
| [Eclipse Paho MQTT for Python](https://github.com/eclipse-paho/paho.mqtt.python/blob/master/LICENSE.txt) | Finnox SDK dependency | Eclipse Public License 2.0 or Eclipse Distribution License 1.0 |
| [packaging](https://github.com/pypa/packaging/blob/main/LICENSE) | Version checks | Apache-2.0 or BSD-2-Clause |
| [setuptools](https://github.com/pypa/setuptools/blob/main/LICENSE) | Build backend | MIT |
| [pytest](https://github.com/pytest-dev/pytest/blob/main/LICENSE) | Optional testing | MIT |
| [Playwright for Python](https://github.com/microsoft/playwright-python/blob/main/LICENSE) | Optional browser tests | Apache-2.0. Browser binaries retain the notices supplied by their distributor. |

The browser code uses browser APIs and has no npm dependency. The current Finnox example does not use the historical browser MQTT.js build or Qt client. Neither is distributed in this project.
