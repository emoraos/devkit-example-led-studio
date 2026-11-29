# File version: 0.3.37
# SPDX-License-Identifier: MIT
"""A successful explicit refresh retires the STALE_SERVICE instruction."""

from aibox_led.lighting.controller import FinnoxProducer

UID = "112233445566778899AABBCC"


class Client:
    sdk_version, active_control_api, closed, service_instance = "0.2.19", True, False, "s1"

    def __init__(self):
        self.generation, self.connected, self.catalogs = 1, True, 0

    def summary(self):
        return dict(generation=self.generation, service_instance="s1", connected=self.connected, online=self.connected)

    def reconnect(self):
        self.generation, self.connected = self.generation + 1, True

    @staticmethod
    def device():
        return dict(id="led_" + UID, uid=UID, instance_id="i1", fixture=True, enabled=True,
                    connection={"state": "connected"}, operations=[])

    def catalog(self):
        self.catalogs += 1
        return [self.device()]

    def refresh_device(self, target):
        return self.device()

    def led(self, target):
        return object()

    def forget(self, device_id):
        pass

    def observed(self, *args, **kwargs):
        return None

    def close(self):
        self.closed = True


def test_refresh_after_broker_restart_clears_stale_service_but_keeps_selection_cleared():
    client = Client()
    producer = FinnoxProducer(client, "led_" + UID)
    try:
        client.generation = 2   # new Finnox service instance; SDK 0.3 keeps generation across reconnects
        assert producer.snapshot(poll=False)["error"]["code"] == "STALE_SERVICE"
        state = producer.refresh()
        assert client.catalogs == 2
        assert state["error"] is None
        assert state["selected"] is None              # the lamp must still be chosen again
        assert [d["uid"] for d in state["devices"]] == [UID]
    finally:
        producer.close()
