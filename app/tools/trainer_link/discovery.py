"""Advertise the trainer to Shows on the local network."""

from __future__ import annotations

import logging
import socket
from . import protocol as p

_LOGGER = logging.getLogger(__name__)
SERVICE_TYPE = p.MDNS_SERVICE + ".local."
RECORD_VERSION = "1"


def properties(fingerprint: str, pairing_port: int, bridge_name: str) -> dict[str, str]:
    """What goes in the TXT record.

    `fp` is the 64 hexadecimal characters without the `sha256:` prefix the rest
    of this code carries, because a TXT record is read by `avahi-browse` on a
    device with busybox and no `sed`.
    """
    return {
        "v": RECORD_VERSION,
        "proto": f"{p.PROTOCOL_VERSION_MIN}-{p.PROTOCOL_VERSION_MAX}",
        "fp": fingerprint.split(":", 1)[-1],
        "pair": str(pairing_port),
        "name": bridge_name,
    }


def instance_name(bridge_name: str) -> str:
    """The service instance name, which is what a person choosing sees.

    Dots are replaced because an mDNS instance name that contains them is read
    as several labels, and a bridge on a machine called `homeassistant.local`
    would advertise itself into a subdomain nobody browses.
    """
    cleaned = (bridge_name or socket.gethostname()).replace(".", "-").strip()
    return f"{cleaned or 'bridge'}.{SERVICE_TYPE}"


def local_addresses() -> list[str]:
    """The addresses of this host a unit on the same network could reach.

    Found by asking the kernel which source address it would use to reach a
    routable address. No packet is sent -- a connected UDP socket only fixes
    the route -- and it is what makes the answer the address on the household
    network rather than the 127.0.1.1 that `gethostbyname` returns on a Debian
    machine.
    """
    found: list[str] = []
    for probe in ("192.168.255.255", "8.8.8.8"):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect((probe, 9))
            address = sock.getsockname()[0]
            if address and not address.startswith("127.") and address not in found:
                found.append(address)
        except OSError:
            continue
        finally:
            sock.close()
    return found


class Advertisement:
    """Register the service after opening the listener and unregister it before shutdown."""

    def __init__(self, config, fingerprint: str) -> None:
        self._config = config
        self._fingerprint = fingerprint
        self._zeroconf = None
        self._info = None

    def describe(self) -> str:
        name = self._info.name if self._info else instance_name(self._config.pairing.bridge_name)
        return (f"{name} on port "
                f"{self._config.listen_port}, fp={self._fingerprint.split(':')[-1][:16]}...")

    def service_info(self):
        from zeroconf import ServiceInfo

        addresses = local_addresses()
        return ServiceInfo(
            SERVICE_TYPE,
            instance_name(self._config.pairing.bridge_name),
            port=self._config.listen_port,
            properties=properties(self._fingerprint,
                                  self._config.pairing.listen_port,
                                  self._config.pairing.bridge_name),
            parsed_addresses=addresses or None,
            server=f"{socket.gethostname().split('.')[0]}.local.",
        )

    async def start(self) -> bool:
        try:
            from zeroconf.asyncio import AsyncZeroconf
        except ImportError:
            _LOGGER.error("the zeroconf package is not installed, so this bridge "
                          "will not advertise itself; units already adopted "
                          "reconnect to the address they cached, and a new one "
                          "needs its address typed on the setup page")
            return False
        try:
            self._zeroconf = AsyncZeroconf()
            self._info = self.service_info()
            # Without the change of name, a second one with the same name on the
            # network, such as the trainer on another computer, isn't announced.
            # Nothing finds it by that name: units go by the fingerprint.
            await self._zeroconf.async_register_service(self._info, allow_name_change=True)
        except Exception as error:                 # noqa: BLE001
            _LOGGER.error("this bridge could not advertise itself (%s); the rooms "
                          "are unaffected and an adopted unit still reconnects to "
                          "the address it cached", error)
            await self.close()
            return False
        _LOGGER.info("advertising %s", self.describe())
        return True

    async def close(self) -> None:
        zeroconf, self._zeroconf = self._zeroconf, None
        if zeroconf is None:
            return
        try:
            if self._info is not None:
                await zeroconf.async_unregister_service(self._info)
        except Exception:                          # noqa: BLE001
            _LOGGER.warning("could not withdraw the mDNS advertisement cleanly")
        finally:
            self._info = None
            await zeroconf.async_close()
