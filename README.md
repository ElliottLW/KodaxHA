<p align="center">
  <img src="https://raw.githubusercontent.com/ElliottLW/KodaxHA/main/custom_components/kodaxha/brand/icon@2x.png" alt="KodaxHA logo" width="160">
</p>

<h1 align="center">KodaxHA</h1>

<p align="center">
  Keep your Kodak Smart Home cameras working in Home Assistant after Kodak's cloud shut down.<br>
  Local network only. No account, no subscription.
</p>

<p align="center">
  <a href="https://github.com/ElliottLW/KodaxHA/releases/latest"><img src="https://img.shields.io/github/v/release/ElliottLW/KodaxHA" alt="Latest release"></a>
  <a href="LICENSE.md"><img src="https://img.shields.io/badge/licence-PolyForm%20Noncommercial-blue" alt="Licence: PolyForm Noncommercial"></a>
</p>

## Features

- **Live view** with sound (H.264, 1280×720), snapshots and HomeKit support
- **Sensors** for battery, Wi-Fi signal, temperature, humidity, SD card and bitrate
- **Controls** for motion and sound detection, night vision, video quality, SD recording and more
- **Pan and tilt** on models with a motor
- **Dashboard card** with the main controls in one place

Motion zones, a backup Wi-Fi network and first-time setup of a new camera are in [KodaxWeb](https://github.com/ElliottLW/KodaxWeb), the companion web app.

## Requirements

- Home Assistant 2024.1.0 or newer
- A Kodak Smart Home camera (W101, W121, etc.)
- Home Assistant and the camera on the same subnet
- `ffmpeg` for snapshots (already included in Home Assistant OS)

## Installation

### Marketplace (recommended)

[![Open your Home Assistant instance and open a repository in the Home Assistant Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ElliottLW&repository=KodaxHA&category=integration)

On Home Assistant 2026.11 or newer:

1. Click the button above, or go to **Settings → Marketplace → Add from link** and enter `https://github.com/ElliottLW/KodaxHA`.
2. Open **KodaxHA** and select **Install**.
3. Restart Home Assistant.

On 2026.10 or older, use [HACS](https://hacs.xyz): add the same address under **⋮ → Custom repositories** as an **Integration**, then download it.

### Manual

Copy `custom_components/kodaxha/` into the `custom_components` folder of your Home Assistant config directory, then restart.

## Setup

[![Add KodaxHA to Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=kodaxha)

After installing, click the button above, or start at step 1. Then continue with steps 2 and 3.

1. Go to **Settings → Devices & services → Add integration → KodaxHA**.
2. Enter the camera's local IP address. A DHCP reservation in your router stops it changing.
3. Optionally change the poll interval (default 30 s).

You can change the poll interval, or use your own stream or snapshot URL, at any time under **Configure**. A manual stream URL replaces the built-in live view, and pan and tilt stop working.

## Dashboard card

The card is registered automatically:

```yaml
type: custom:kodaxha-card
camera_ip: 192.168.1.100
```

It shows the live image, battery, Wi-Fi, temperature, humidity and SD usage, plus detection, night vision, resolution, orientation, LED and restart controls.

## Using the camera

### Live view and sound

Sound is G.722. You hear it in Home Assistant's WebRTC view or VLC, but not in the HLS fallback, which plays video only. [CAMERA_API.md](CAMERA_API.md) describes how the stream works.

### Video quality

- **Keep the bitrate at 550 kbps.** Higher settings make the camera skip more frames, which shows as smearing until the next full frame.
- The camera serves one live session at a time, so another app viewing it will interrupt Home Assistant.
- The integration turns off the camera's background Wi-Fi scanning, which reduces stalls.

### Pan and tilt

Each press of a **Move** button is one short movement. There are no software end-stops, and an uncalibrated camera does not stop itself at its limits, so stop pressing when it reaches the end. Some cameras refuse to calibrate; pan and tilt still work.

### Motion

**Motion Recording** shows whether the camera is recording a clip when it is polled. It can miss short events, so use a separate motion sensor for automations.

### HomeKit

Add Home Assistant's **HomeKit Bridge** integration and include the camera.

## Entities

<details>
<summary>Full list</summary>

| Entity (`kodak_camera_…`) | Description |
|---------------------------|-------------|
| `camera.…_live_view` | Live stream and snapshots |
| `sensor.…_battery_level` | Battery %, in steps of 25 |
| `sensor.…_wifi_signal` | Wi-Fi signal % |
| `sensor.…_temperature`, `…_humidity` | Models with a sensor only |
| `sensor.…_sd_card_capacity`, `…_sd_card_free_space` | MB |
| `sensor.…_video_bitrate` | kbps |
| `binary_sensor.…_charging` | Charging |
| `binary_sensor.…_motion_recording` | Recording a motion clip |
| `switch.…_motion_detection`, `…_sound_detection` | Detection on or off |
| `switch.…_blue_led` | LED on or off |
| `switch.…_auto_remove_old_clips` | Delete old SD clips |
| `switch.…_save_motion_clips_to_sd`, `…_save_motion_snapshots_to_sd` | What to save |
| `select.…_night_vision` | Auto, On, Off |
| `select.…_video_resolution` | 480p, 720p |
| `select.…_video_quality` | Bitrate; restored if the camera resets it |
| `select.…_motion_sensitivity`, `…_sound_sensitivity` | Low, Medium, High |
| `select.…_camera_orientation` | Normal, Ceiling Mount |
| `select.…_anti_flicker` | 50 Hz, 60 Hz |
| `select.…_image_profile` | Profile 0–2 |
| `button.…_restart_camera` | Restart |
| `button.…_move_up`, `_down`, `_left`, `_right` | Pan/tilt models |
| `button.…_calibrate_pan_tilt` | Pan/tilt models |

</details>

## Troubleshooting

**Camera shows unavailable.** Check Home Assistant can reach it (`ping <camera-ip>`) and that its IP hasn't changed.

**Live view won't start.** Close other apps viewing the camera. If it still fails, power the camera off and on.

**Live view is choppy or stalls in Apple Home.** Open the camera's HomeKit entry, select **Configure**, and at the camera step untick the camera under **Cameras that support native H.264 streams**. Home Assistant then re-encodes the video, which uses more CPU while someone is watching.

**Snapshots are blank.** Install `ffmpeg` on the Home Assistant host, or set a snapshot URL under **Configure**.

**"No entities found" in the card.** Check **Settings → System → Logs** for `kodaxha`.

**Card missing from the card picker.** In YAML mode, add the resource yourself:

```yaml
lovelace:
  resources:
    - url: /kodaxha/kodaxha-card.js
      type: module
```

## Credits

- Camera HTTP API first documented by [kairoaraujo/kodak-smart-home](https://github.com/kairoaraujo/kodak-smart-home) and community findings in [issue #16](https://github.com/kairoaraujo/kodak-smart-home/issues/16)
- VLVL stream protocol notes (encryption, ACKs, stream modes, G.722 audio, command channel, pan/tilt) by Elliott L-W, documented for interoperability from the camera's local network behaviour

## Disclaimer

KodaxHA is an independent project. It is not affiliated with, endorsed by or supported by Kodak or the camera's manufacturer. "Kodak" is a trademark of its owner and is used here only to say which cameras this works with. It talks only to cameras you own, on your own network.

## Licence

[PolyForm Noncommercial 1.0.0](LICENSE.md): free to use, modify and share for any non-commercial purpose; selling it or using it commercially isn't permitted. It comes as is, with no warranty. The licence covers only this project's own code and docs; see [NOTICE](NOTICE).
