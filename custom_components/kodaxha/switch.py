"""Switch platform for KodaxHA cameras."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_CAMERA_IP, DOMAIN
from .coordinator import KodaxHACoordinator
from .sensor import _device_info

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=False)
class KodaxHASwitchDescription(SwitchEntityDescription):
    key: str = ""
    is_on_fn: Callable[[dict[str, Any]], bool] | None = None
    command: str = ""
    # (camera data, turning on) -> command params
    params_fn: Callable[[dict[str, Any], bool], dict[str, Any]] | None = None


def _md_is_on(data: dict) -> bool:
    """Motion detection is active when the first colon-separated part is '1'."""
    return data.get("md", "0:0:3:0").split(":")[0] == "1"


def _sd_is_on(data: dict) -> bool:
    """Sound detection is active when the first colon-separated part is '1'."""
    return data.get("sd", "0:2:3:0").split(":")[0] == "1"


def _field(data: dict, key: str, index: int, default: int) -> int:
    """One number out of an ``enabled:x:sensitivity:y`` detection string."""
    try:
        return int(data.get(key, "").split(":")[index])
    except (ValueError, IndexError):
        return default


# These setters take several values at once, so keep the ones not being changed.
def _motion_params(data: dict, on: bool) -> dict[str, Any]:
    return {"value": int(on), "schedule": _field(data, "md", 1, 0)}


def _sound_params(data: dict, on: bool) -> dict[str, Any]:
    return {
        "value": int(on),
        "sensitivity": _field(data, "sd", 2, 0) or 3,
        "schedule": _field(data, "sd", 1, 0),
    }


def _led_params(data: dict, on: bool) -> dict[str, Any]:
    return {"enable": int(on), "on_time": 180, "red_led_affect": 0}


def _auto_remove_params(data: dict, on: bool) -> dict[str, Any]:
    return {"value": int(on), "clips": data.get("sdnoclips") or 10}


def _value_params(data: dict, on: bool) -> dict[str, Any]:
    return {"value": int(on)}


SWITCH_DESCRIPTIONS: tuple[KodaxHASwitchDescription, ...] = (
    KodaxHASwitchDescription(
        key="motion_detection",
        name="Motion Detection",
        icon="mdi:motion-sensor",
        is_on_fn=_md_is_on,
        command="set_motion_source",
        params_fn=_motion_params,
    ),
    KodaxHASwitchDescription(
        key="sound_detection",
        name="Sound Detection",
        icon="mdi:microphone",
        is_on_fn=_sd_is_on,
        command="set_sound_detection",
        params_fn=_sound_params,
    ),
    KodaxHASwitchDescription(
        key="blue_led",
        name="Blue LED",
        icon="mdi:led-on",
        is_on_fn=lambda d: d.get("blue_led_en") == "1",
        command="set_blue_led",
        params_fn=_led_params,
    ),
    KodaxHASwitchDescription(
        key="sdatrm",
        name="Auto-Remove Old Clips",
        icon="mdi:delete-clock",
        is_on_fn=lambda d: d.get("sdatrm") == "1",
        command="auto_rm_clip",
        params_fn=_auto_remove_params,
    ),
    KodaxHASwitchDescription(
        key="storage",
        name="Save Motion Clips to SD",
        icon="mdi:filmstrip",
        is_on_fn=lambda d: d.get("storage") == "1",
        command="set_motion_storage",
        params_fn=_value_params,
    ),
    KodaxHASwitchDescription(
        key="snapshot_storage",
        name="Save Motion Snapshots to SD",
        icon="mdi:image",
        is_on_fn=lambda d: d.get("snapshot_storage") == "1",
        command="set_motion_snapshot_storage",
        params_fn=_value_params,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: KodaxHACoordinator = hass.data[DOMAIN][entry.entry_id]
    camera_ip: str = entry.data[CONF_CAMERA_IP]

    async_add_entities(
        KodaxHASwitchEntity(coordinator, desc, camera_ip)
        for desc in SWITCH_DESCRIPTIONS
    )


class KodaxHASwitchEntity(CoordinatorEntity[KodaxHACoordinator], SwitchEntity):
    """A toggleable switch backed by the KodaxHA coordinator."""

    entity_description: KodaxHASwitchDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: KodaxHACoordinator,
        description: KodaxHASwitchDescription,
        camera_ip: str,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = (
            f"kodaxha_{camera_ip.replace('.', '_')}_{description.key}"
        )
        self._attr_device_info = _device_info(camera_ip)

    @property
    def is_on(self) -> bool | None:
        if not self.coordinator.data:
            return None
        try:
            return self.entity_description.is_on_fn(self.coordinator.data)  # type: ignore[misc]
        except (ValueError, TypeError, KeyError):
            return None

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set(False)

    async def _async_set(self, on: bool) -> None:
        desc = self.entity_description
        await self.coordinator.async_send_command(
            desc.command, desc.params_fn(self.coordinator.data or {}, on)  # type: ignore[misc]
        )
        await self.coordinator.async_request_refresh()
