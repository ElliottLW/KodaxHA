"""Select platform for KodaxHA cameras."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoredExtraData, RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CMD_SET_VIDEO_BITRATE,
    CONF_CAMERA_IP,
    DOMAIN,
    FLICKER_OPTIONS,
    FLICKER_VALUES,
    FLIP_OPTIONS,
    FLIP_VALUES,
    IMAGE_PROFILE_OPTIONS,
    IMAGE_PROFILE_VALUES,
    NIGHT_VISION_OPTIONS,
    NIGHT_VISION_VALUES,
    RESOLUTION_OPTIONS,
    RESOLUTION_VALUES,
    SENSITIVITY_OPTIONS,
    SENSITIVITY_VALUES,
    VIDEO_QUALITY_OPTIONS,
    VIDEO_QUALITY_VALUES,
)
from .coordinator import KodaxHACoordinator
from .sensor import _device_info

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: KodaxHACoordinator = hass.data[DOMAIN][entry.entry_id]
    camera_ip: str = entry.data[CONF_CAMERA_IP]

    async_add_entities(
        [
            KodaxHANightVisionSelect(coordinator, camera_ip),
            KodaxHAResolutionSelect(coordinator, camera_ip),
            KodaxHAMotionSensitivitySelect(coordinator, camera_ip),
            KodaxHAOrientationSelect(coordinator, camera_ip),
            KodaxHAVideoQualitySelect(coordinator, camera_ip),
            KodaxHAFlickerSelect(coordinator, camera_ip),
            KodaxHAImageProfileSelect(coordinator, camera_ip),
            KodaxHASoundSensitivitySelect(coordinator, camera_ip),
        ]
    )


# ── Base class ──────────────────────────────────────────────────────────────

class _KodaxHASelectBase(CoordinatorEntity[KodaxHACoordinator], SelectEntity):
    """Shared behaviour for all KodaxHA select entities."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: KodaxHACoordinator, camera_ip: str) -> None:
        super().__init__(coordinator)
        self._camera_ip = camera_ip
        self._attr_device_info = _device_info(camera_ip)


# ── Night vision ────────────────────────────────────────────────────────────

class KodaxHANightVisionSelect(_KodaxHASelectBase):
    _attr_name = "Night Vision"
    _attr_icon = "mdi:weather-night"
    _attr_options = list(NIGHT_VISION_OPTIONS)

    def __init__(self, coordinator: KodaxHACoordinator, camera_ip: str) -> None:
        super().__init__(coordinator, camera_ip)
        self._attr_unique_id = f"kodaxha_{camera_ip.replace('.', '_')}_night_vision"

    @property
    def current_option(self) -> str | None:
        if not self.coordinator.data:
            return None
        raw = self.coordinator.data.get("ir")
        if raw is None:
            return None
        return NIGHT_VISION_VALUES.get(int(raw))

    async def async_select_option(self, option: str) -> None:
        value = NIGHT_VISION_OPTIONS.get(option)
        if value is not None:
            await self.coordinator.async_send_command(
                "set_night_vision", {"value": value}
            )
            await self.coordinator.async_request_refresh()


# ── Video resolution ────────────────────────────────────────────────────────

class KodaxHAResolutionSelect(_KodaxHASelectBase):
    _attr_name = "Video Resolution"
    _attr_icon = "mdi:video-high-definition"
    _attr_options = list(RESOLUTION_OPTIONS)

    def __init__(self, coordinator: KodaxHACoordinator, camera_ip: str) -> None:
        super().__init__(coordinator, camera_ip)
        self._attr_unique_id = f"kodaxha_{camera_ip.replace('.', '_')}_resolution"

    @property
    def current_option(self) -> str | None:
        if not self.coordinator.data:
            return None
        raw = self.coordinator.data.get("res")
        if raw is None:
            return None
        return RESOLUTION_VALUES.get(int(raw))

    async def async_select_option(self, option: str) -> None:
        value = RESOLUTION_OPTIONS.get(option)
        if value is not None:
            await self.coordinator.async_send_command(
                "set_resolution", {"value": value}
            )
            await self.coordinator.async_request_refresh()


# ── Motion sensitivity ──────────────────────────────────────────────────────

class KodaxHAMotionSensitivitySelect(_KodaxHASelectBase):
    _attr_name = "Motion Sensitivity"
    _attr_icon = "mdi:tune"
    _attr_options = list(SENSITIVITY_OPTIONS)

    def __init__(self, coordinator: KodaxHACoordinator, camera_ip: str) -> None:
        super().__init__(coordinator, camera_ip)
        self._attr_unique_id = (
            f"kodaxha_{camera_ip.replace('.', '_')}_motion_sensitivity"
        )

    @property
    def current_option(self) -> str | None:
        if not self.coordinator.data:
            return None
        # md format:  "enabled:schedule:sensitivity:unknown"  e.g. "1:0:3:0"
        md = self.coordinator.data.get("md", "")
        parts = md.split(":")
        if len(parts) >= 3:
            try:
                return SENSITIVITY_VALUES.get(int(parts[2]))
            except (ValueError, IndexError):
                pass
        return None

    async def async_select_option(self, option: str) -> None:
        value = SENSITIVITY_OPTIONS.get(option)
        if value is not None:
            await self.coordinator.async_send_command(
                "set_motion_sensitivity", {"value": value}
            )
            await self.coordinator.async_request_refresh()


# ── Camera orientation ──────────────────────────────────────────────────────

class KodaxHAOrientationSelect(_KodaxHASelectBase):
    _attr_name = "Camera Orientation"
    _attr_icon = "mdi:rotate-3d-variant"
    _attr_options = list(FLIP_OPTIONS)

    def __init__(self, coordinator: KodaxHACoordinator, camera_ip: str) -> None:
        super().__init__(coordinator, camera_ip)
        self._attr_unique_id = (
            f"kodaxha_{camera_ip.replace('.', '_')}_orientation"
        )

    @property
    def current_option(self) -> str | None:
        if not self.coordinator.data:
            return None
        raw = self.coordinator.data.get("flipup")
        if raw is None:
            return None
        return FLIP_VALUES.get(int(raw))

    async def async_select_option(self, option: str) -> None:
        value = FLIP_OPTIONS.get(option)
        if value is not None:
            await self.coordinator.async_send_command(
                "set_flipup", {"value": value}
            )
            await self.coordinator.async_request_refresh()


# ── Video quality (bitrate) ─────────────────────────────────────────────────

class KodaxHAVideoQualitySelect(_KodaxHASelectBase, RestoreEntity):
    """Encoder bitrate. 550 kbps is recommended (see const.VIDEO_QUALITY_OPTIONS).

    The camera falls back to 550 by itself after power cuts and when its flow
    control backs off, so the quality picked here is put back when that happens.
    """

    _attr_name = "Video Quality"
    _attr_icon = "mdi:high-definition-box"
    _attr_options = list(VIDEO_QUALITY_OPTIONS)

    def __init__(self, coordinator: KodaxHACoordinator, camera_ip: str) -> None:
        super().__init__(coordinator, camera_ip)
        self._attr_unique_id = f"kodaxha_{camera_ip.replace('.', '_')}_video_quality"
        self._wanted: int | None = None  # None until the user picks one

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (stored := await self.async_get_last_extra_data()) is not None:
            self._wanted = stored.as_dict().get("wanted")

    @property
    def extra_restore_state_data(self) -> ExtraStoredData:
        return RestoredExtraData({"wanted": self._wanted})

    def _handle_coordinator_update(self) -> None:
        super()._handle_coordinator_update()
        current = (self.coordinator.data or {}).get("brate")
        if self._wanted and current and current != str(self._wanted):
            self.hass.async_create_task(
                self.coordinator.async_send_command(
                    CMD_SET_VIDEO_BITRATE, {"value": self._wanted}
                )
            )

    @property
    def current_option(self) -> str | None:
        if not self.coordinator.data:
            return None
        try:
            return VIDEO_QUALITY_VALUES.get(int(self.coordinator.data.get("brate", "")))
        except ValueError:
            return None

    async def async_select_option(self, option: str) -> None:
        value = VIDEO_QUALITY_OPTIONS.get(option)
        if value is not None:
            self._wanted = value
            await self.coordinator.async_send_command(
                CMD_SET_VIDEO_BITRATE, {"value": value}
            )
            await self.coordinator.async_request_refresh()


# ── Anti-flicker ────────────────────────────────────────────────────────────

class _KodaxHASimpleSelect(_KodaxHASelectBase):
    """A select that maps one get_caminfo value to one setter."""

    _key: str
    _command: str
    _values: dict[str, int]
    _names: dict[int, str]

    def __init__(self, coordinator: KodaxHACoordinator, camera_ip: str) -> None:
        super().__init__(coordinator, camera_ip)
        self._attr_unique_id = f"kodaxha_{camera_ip.replace('.', '_')}_{self._key}"
        self._attr_options = list(self._values)

    @property
    def current_option(self) -> str | None:
        try:
            return self._names.get(int((self.coordinator.data or {}).get(self._key, "")))
        except ValueError:
            return None

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_send_command(
            self._command, {"value": self._values[option]}
        )
        await self.coordinator.async_request_refresh()


class KodaxHAFlickerSelect(_KodaxHASimpleSelect):
    _attr_name = "Anti-Flicker"
    _attr_icon = "mdi:sine-wave"
    _key = "flicker"
    _command = "set_flicker"
    _values = FLICKER_OPTIONS
    _names = FLICKER_VALUES


class KodaxHAImageProfileSelect(_KodaxHASimpleSelect):
    _attr_name = "Image Profile"
    _attr_icon = "mdi:image-filter-hdr"
    _key = "isp_idx"
    _command = "set_isp_idx"
    _values = IMAGE_PROFILE_OPTIONS
    _names = IMAGE_PROFILE_VALUES


# ── Sound sensitivity ───────────────────────────────────────────────────────

class KodaxHASoundSensitivitySelect(_KodaxHASelectBase):
    _attr_name = "Sound Sensitivity"
    _attr_icon = "mdi:ear-hearing"
    _attr_options = list(SENSITIVITY_OPTIONS)

    def __init__(self, coordinator: KodaxHACoordinator, camera_ip: str) -> None:
        super().__init__(coordinator, camera_ip)
        self._attr_unique_id = f"kodaxha_{camera_ip.replace('.', '_')}_sound_sensitivity"

    def _sd(self) -> list[str]:
        """``enabled:schedule:sensitivity:unknown``"""
        return (self.coordinator.data or {}).get("sd", "").split(":")

    @property
    def current_option(self) -> str | None:
        try:
            return SENSITIVITY_VALUES.get(int(self._sd()[2]))
        except (ValueError, IndexError):
            return None

    async def async_select_option(self, option: str) -> None:
        sd = self._sd()
        if len(sd) < 2:
            return
        await self.coordinator.async_send_command(
            "set_sound_detection",
            {"value": sd[0], "sensitivity": SENSITIVITY_OPTIONS[option], "schedule": sd[1]},
        )
        await self.coordinator.async_request_refresh()
