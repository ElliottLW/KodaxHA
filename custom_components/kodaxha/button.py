"""Button platform for KodaxHA cameras."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_CAMERA_IP, DOMAIN, PAN_TILT_MODELS, PTZ_DIRECTIONS
from .coordinator import KodaxHACoordinator
from .sensor import _device_info

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=False)
class KodaxHAButtonDescription(ButtonEntityDescription):
    key: str = ""
    command: str = ""
    params: dict[str, Any] | None = None


BUTTON_DESCRIPTIONS: tuple[KodaxHAButtonDescription, ...] = (
    # ── System ─────────────────────────────────────────────────────────────
    KodaxHAButtonDescription(
        key="restart",
        name="Restart Camera",
        icon="mdi:restart",
        command="restart_system",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: KodaxHACoordinator = hass.data[DOMAIN][entry.entry_id]
    camera_ip: str = entry.data[CONF_CAMERA_IP]

    entities: list[ButtonEntity] = [
        KodaxHAButtonEntity(coordinator, desc, camera_ip)
        for desc in BUTTON_DESCRIPTIONS
    ]
    udid = await coordinator.async_get_value("get_udid") or ""
    if udid[3:6] in PAN_TILT_MODELS:
        entities += [
            KodaxHAPanTiltButton(coordinator, camera_ip, action)
            for action in (*PTZ_DIRECTIONS, "calibrate")
        ]
    async_add_entities(entities)


class KodaxHAPanTiltButton(CoordinatorEntity[KodaxHACoordinator], ButtonEntity):
    """One short pan/tilt move per press, or motor calibration."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: KodaxHACoordinator, camera_ip: str, action: str
    ) -> None:
        super().__init__(coordinator)
        self._action = action
        calibrate = action == "calibrate"
        self._attr_name = "Calibrate Pan/Tilt" if calibrate else f"Move {action.title()}"
        self._attr_icon = "mdi:crosshairs" if calibrate else f"mdi:arrow-{action}-bold"
        self._attr_unique_id = f"kodaxha_{camera_ip.replace('.', '_')}_ptz_{action}"
        self._attr_device_info = _device_info(camera_ip)

    async def async_press(self) -> None:
        bridge = self.coordinator.bridge
        if bridge is None:
            raise HomeAssistantError(
                "Pan/tilt needs the built-in live view (no manual stream URL)"
            )
        try:
            if self._action != "calibrate":
                await bridge.nudge(self._action)
                return
            value = await bridge.calibrate()
        except OSError as err:  # includes ConnectionError
            raise HomeAssistantError(str(err)) from err
        if value != "0":
            raise HomeAssistantError(
                f"This camera refused to calibrate ({value}). Pan and tilt still work."
            )


class KodaxHAButtonEntity(CoordinatorEntity[KodaxHACoordinator], ButtonEntity):
    """A press-only action backed by the KodaxHA coordinator."""

    entity_description: KodaxHAButtonDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: KodaxHACoordinator,
        description: KodaxHAButtonDescription,
        camera_ip: str,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = (
            f"kodaxha_{camera_ip.replace('.', '_')}_{description.key}"
        )
        self._attr_device_info = _device_info(camera_ip)

    async def async_press(self) -> None:
        success = await self.coordinator.async_send_command(
            self.entity_description.command,
            self.entity_description.params,
        )
        if not success:
            _LOGGER.warning(
                "Command %s failed for camera %s",
                self.entity_description.command,
                self.coordinator.camera_ip,
            )
