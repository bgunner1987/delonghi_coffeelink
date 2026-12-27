# De'Longhi Coffee Link for Home Assistant

[![GitHub release (latest by date)](https://img.shields.io/github/v/release/actabi/delonghi_coffeelink?style=for-the-badge)](https://github.com/actabi/delonghi_coffeelink/releases)
[![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg?style=for-the-badge)](https://github.com/hacs/integration)
[![License](https://img.shields.io/github/license/actabi/delonghi_coffeelink?style=for-the-badge)](LICENSE)
[![Validate](https://img.shields.io/github/actions/workflow/status/actabi/delonghi_coffeelink/validate.yml?branch=main&style=for-the-badge)](https://github.com/actabi/delonghi_coffeelink/actions)

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=actabi&repository=delonghi_coffeelink&category=integration) 
[![Add Integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=delonghi_coffeelink)

Home Assistant custom integration for DeLonghi PrimaDonna Soul and other Ayla-based DeLonghi coffee machines, controlled through the Coffee Link cloud.

[De'Longhi](https://www.delonghi.com) sells fully automatic coffee machines, some of which connect to the internet over Wi-Fi and are operated with the *Coffee Link* app. This integration signs in to the same cloud with the same account, so your machine can be switched on, brew and report its state in Home Assistant.

## What you can do with it

- Have the machine warm up before the alarm clock rings, and send it to standby when everyone has left.
- Start a drink from a dashboard, a voice assistant or a button next to the bed.
- Get a message when the water tank is empty, the grounds container is full or descaling is due (Eletta Explore).
- Follow how many drinks of which kind are made, and how much water runs through the machine.

## Supported machines

Any DeLonghi coffee machine exposed by the Coffee Link mobile app through Ayla Networks IoT. Confirmed working:

- **PrimaDonna Soul** ECAM610.xx, ECAM612.xx, ECAM613.xx (`oem_model = DL-millcore`) - works out of the box.
- **Eletta Explore** ECAM45x.xx (`oem_model = DL-striker-cb`) - beverages and power-on confirmed working; needs a one-time "teach from the app" step per drink (see [Eletta Explore](#eletta-explore-and-other-non-soul-models) below).
- Other Coffee Link Wi-Fi machines may work; the same teach-from-app mechanism applies.

Not supported:

- Machines without Wi-Fi, including those that only talk Bluetooth to a phone: the cloud does not know them.
- Machines that offer neither of the two known command channels (`data_request`, `app_data_request`). Setup then stops with a message naming the model; please report it.

## Features

- 21 beverage buttons (Espresso, Cappuccino, Latte Macchiato, Hot Water, Tea, etc.)
- **Wake** and **Standby** buttons (power the machine on / off remotely)
- **Power switch** (on = awake, off = standby) that sends Wake/Standby itself
  and follows Machine Status - no helper and no sync automations needed. It
  keeps showing what you asked for while the command is on its way and for up
  to 7 minutes after it was sent (the Eletta can take that long to report),
  then shows the machine's own status again
- **Profile** buttons - one per user profile the machine offers, named as the
  household named them; pressing one switches the machine to that profile. They
  are buttons rather than a dropdown because the machine never reports which
  profile is active: a change made on its own panel produces no cloud traffic at
  all, so anything claiming to show the current profile would be guessing.
- Counter sensors: lifetime totals split the way the machine actually splits
  them (black / coffee+milk / milk-only / other), per-drink counters, water and
  filter volumes in litres, descale status
- **Machine Status** (standby, ready, rinsing, dispensing...) and **Cloud
  Connection** sensors, plus **Last Connected** - when the machine established its
  current cloud connection
- Generic Stop button
- Services for raw binary command injection (advanced use)
- Reads the machine's **own recipe catalogue** from the properties it already
  publishes - every parameter of every drink on every profile, the editable
  min/default/max ranges the machine itself declares, the saved-recipe slots and
  the bean-system drink, plus each profile's ordered short list. Currently used
  to keep the diagnostics and the learn-and-replay path honest; it creates no
  entities yet.

### Entities

All names below are the English ones; the entities are translated into Czech,
German, French, Russian and Swedish as well. A sensor is only created if the
machine publishes the value behind it. *Eletta-style* are the Eletta Explore and
every unrecognised model that takes its commands the same way.

| Platform | Entity | Machines | What it does |
| --- | --- | --- | --- |
| Switch | Power | all | On = awake, off = standby. Attributes: `machine_status`, `requested` |
| Button | Espresso, Coffee, Cappuccino, ... (21) | all | Starts the drink |
| Button | Wake, Standby, Stop | all | Switches on / to standby, stops the current drink |
| Button | Profile ... | machines with user profiles | Switches to this user profile |
| Button | Dump Recipe Datapoints * | all | Writes the stored recipes to the log |
| Sensor | Machine Status | all | `standby`, `waking_up`, `ready`, `rinsing`, `dispensing_hot_water`, ... |
| Sensor | Total ... | all | Lifetime counters per kind of drink, descales and filters used |
| Sensor | Water Total Quantity, Water Filter Quantity | all | Water in litres |
| Sensor | Grounds Counter, Descale Status, Water Hardness | all | As published by the machine |
| Sensor (diagnostic) | Cloud Connection, Last Connected | all | How the cloud sees the machine |
| Sensor (diagnostic) | Status Last Published, Software Version | all | Age of the status, firmware |
| Sensor (diagnostic) | Last Captured Command * | all | See [Diagnostics](#diagnostics---capturing-what-the-official-app-sends) |
| Sensor (diagnostic) | Cloud Session app_id * | Eletta-style | Who holds the cloud session |
| Binary sensor | Water tank empty, Waste container full, Decalcification needed, Filter change needed | Eletta-style | Maintenance alarms |

\* Disabled in new installations. Enable it on the device page if you need it
(*Settings > Devices & services > De'Longhi Coffee Link >* your machine *> entities
not shown*). An installation that already had it keeps it as it was.

### When the machine is unreachable

The cloud accepts a command for a machine that is offline and answers `200 OK`;
the machine simply never receives it. So when the cloud reports your machine as
offline, commands are **refused with a clear error** instead of being written
into the void - check that the machine is powered at the mains and joined to
Wi-Fi. *Cloud Connection* tells you how the cloud sees it right now, and *Last
Connected* when it last established that connection. A machine merely in standby
stays online and can still be woken, and `send_raw_command` is never blocked so
you can always poke a machine by hand.

## Eletta Explore (and other non-Soul models)

The PrimaDonna Soul this integration was built on uses a fixed beverage command. The **Eletta Explore** (`oem_model = DL-striker-cb`) - and likely other non-Soul models - uses a **different, variable-length command** (the recipe, quantity, intensity and milk are all encoded in the bytes, and the frame carries a per-device signature). Rather than guess those bytes, the integration **learns the exact command your machine's official app sends and replays it** - which is reliable by construction.

So on an Eletta Explore there is a **one-time teach step**, after which everything works from Home Assistant (and is remembered across restarts):

**Beverages**
1. Make sure Home Assistant is running and the machine is online.
2. **Start each drink once from the official Coffee Link app.** Home Assistant captures the exact bytes (you can confirm on the *Last Captured Command* diagnostic sensor, which has to be enabled first in new installations: `style: eletta`, `crc_valid: true`).
3. From then on, the matching Home Assistant button (or `start_beverage` service) brews that drink.

**Power-on (Wake)**
1. With Home Assistant running, **power the machine on once from the official app.**
2. From then on the **Wake** button powers it from standby.

**Power-off (Standby)**
The official app has no power-off control, so this frame is always synthesized
(`84 0f`, params `01 01` - validated live on the reference Soul). On Eletta-style
models it needs the per-device signature, which is taken from any frame already
learned (e.g. the wake frame) - so once the Wake teach step above is done, the
**Standby** button works too.

**Profile**
The **Profile** buttons synthesize their frame the same way standby does (family
`a9 f0`, the same 4-byte session tail appended), so they need the same one-time
Wake teach step. Profile switching is **untested on the Eletta** over the cloud -
the frame is verified against a capture of the official app on the Soul only.
If you have an Eletta, open an issue with the result.

> If you change a drink's settings in the app (e.g. quantity), start it once more from the app so Home Assistant re-learns the new bytes.

> **Why the teach step also unlocks the cloud session.** ECAM machines only obey
> commands sent inside a cloud session registered with *their own* 4-byte device
> signature - the one they append to every frame. That signature is read from the
> first frame you teach, so before any teach step the machine may accept a command
> (HTTP 200, valid CRC, `machine_status: ready`) and simply do nothing. The
> `Cloud Session app_id` diagnostic sensor shows which id is in use through its
> `session_id_source` attribute (`device_signature` once taught, `default_constant`
> before). See [issue #15](https://github.com/actabi/delonghi_coffeelink/issues/15).

While Home Assistant does not know the signature of a machine yet, it shows a
repair issue (*Settings > System > Repairs*). The issue disappears by itself once
the first drink or power-on has been captured.

A read-only **Dump Recipe Datapoints** diagnostic button is also provided (disabled in new installations); it logs the recipe definitions the machine stores (it sends nothing to the machine). See [issue #1](https://github.com/actabi/delonghi_coffeelink/issues/1) for the reverse-engineering details.

## IMPORTANT - Coffee Link mobile app must be closed

The machine prioritizes LAN connections over cloud. As long as the Coffee Link mobile app is running on a phone on the same Wi-Fi network, it holds a LAN session (30s keep-alive) and the machine ignores cloud commands.

**Close the Coffee Link app completely** (swipe from recents) before using Home Assistant. If you want to regain control from the app, just reopen it.

A future version of this integration will include a local LAN server to bypass this limitation.

<!-- ha-marketplace:exclude-start -->
## Installation

Home Assistant 2026.12 or newer is required.

The badges and links below lead to the original repository
(`actabi/delonghi_coffeelink`). If you are reading this in a fork and want the
version described here, use the address of the fork as custom repository instead.

### Via HACS (recommended)

**One-click install** - click the badge below (requires HACS already installed in your HA) :

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=actabi&repository=delonghi_coffeelink&category=integration)

Or manually :

1. In HACS, click the 3-dots menu > Custom repositories
2. Add `https://github.com/actabi/delonghi_coffeelink` as category **Integration**
3. Install "De'Longhi Coffee Link"
4. Restart Home Assistant
5. Click this badge to add the integration :

[![Add Integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=delonghi_coffeelink)

6. Fill in the [form](#configuration)

### Manual

1. Copy `custom_components/delonghi_coffeelink/` to your HA `config/custom_components/`
2. Restart Home Assistant
3. Add integration via Settings > Devices & Services
<!-- ha-marketplace:exclude-end -->

## Configuration

Before you start, set the machine up in the official Coffee Link app: it has to
be connected to your Wi-Fi and show up in the app. Then go to *Settings > Devices
& services > Add integration*, search for **De'Longhi Coffee Link** and fill in:

| Field | Meaning |
| --- | --- |
| Email | The e-mail address of your Coffee Link account, the one you use in the app |
| Password | The password of this account |
| Region | Where the account was created: *Europe* (default) or *North America* (US, Canada). A wrong region signs in fine but reports "No De'Longhi machine found" - try the other one |

All machines of the account are added. A machine you add to the account later
appears by itself. One that is missing from the account is not removed, because that
can also be a fault of the cloud: open its device page and choose **Delete** once it
is really gone. There are no further options.

To change the password or the region, open the three-dot menu of the entry and
choose **Reconfigure**. If the cloud refuses the stored password, Home Assistant
asks for the new one by itself.

## Removing the integration

1. Go to *Settings > Devices & services > De'Longhi Coffee Link*.
2. Open the three-dot menu of the entry and choose **Delete**.
3. If you do not want to set it up again, remove "De'Longhi Coffee Link" in HACS
   (or delete `custom_components/delonghi_coffeelink/`) and restart Home Assistant.

Nothing has to be undone on the machine or in the Coffee Link app.

## Services

All three services take a **target**. With a single machine set up you can leave
it out and the machine is used. With several, the target is required: a call
without one is refused with an error naming your machines, rather than sent to
all of them. A target can be a device, an entity, an area, a floor or a label.

| Action | Field | Meaning |
| --- | --- | --- |
| `delonghi_coffeelink.start_beverage` | `beverage` (required) | The drink to start: `espresso`, `coffee`, `long_coffee`, `double_espresso`, `doppio`, `americano`, `cappuccino`, `latte_macchiato`, `caffelatte`, `flat_white`, `espresso_macchiato`, `hot_milk`, `cappuccino_doppio`, `cappuccino_reverse`, `hot_water`, `tea`, `coffee_pot`, `cortado`, `long_black`, `mug_to_go` or `brew_over_ice` |
| `delonghi_coffeelink.stop_beverage` | `beverage` (required) | The drink to stop, same values |
| `delonghi_coffeelink.send_raw_command` | `value_base64` (required) | The bytes of the command, base64-encoded. They are sent as they are, without any check of their meaning |

An action that cannot be carried out stops the automation with an error that says
why, for example that the machine is offline. A command is never repeated by
itself, because a repeated command could mean a second cup.

```yaml
# Start a beverage
action: delonghi_coffeelink.start_beverage
target:
  device_id: 1a2b3c...        # or entity_id / area_id
data:
  beverage: hot_water          # espresso, cappuccino, latte_macchiato, etc.

# Stop a beverage
action: delonghi_coffeelink.stop_beverage
target:
  device_id: 1a2b3c...
data:
  beverage: hot_water

# Send a raw binary command (advanced)
action: delonghi_coffeelink.send_raw_command
target:
  device_id: 1a2b3c...
data:
  value_base64: DQ2D8BABDwD6GwEGgSRp6Myg
```

Naming several devices in one call is still allowed, and sends to each of them -
the difference is that it now has to be asked for.

```yaml
action: delonghi_coffeelink.start_beverage
target:
  device_id: [1a2b3c..., 4d5e6f...]
data:
  beverage: espresso
```

## Examples

Replace the entity ids with those of your machine, and put a cup under the spout.

Warm up on workdays, switch off when the last person leaves:

```yaml
alias: Coffee machine on in the morning
triggers:
  - trigger: time
    at: "06:30:00"
conditions:
  - condition: time
    weekday: [mon, tue, wed, thu, fri]
actions:
  - action: switch.turn_on
    target:
      entity_id: switch.coffee_machine_power
```

```yaml
alias: Coffee machine off when nobody is home
triggers:
  - trigger: state
    entity_id: zone.home
    to: "0"
actions:
  - action: switch.turn_off
    target:
      entity_id: switch.coffee_machine_power
```

Brew once the machine has warmed up:

```yaml
alias: Coffee on demand
triggers:
  - trigger: state
    entity_id: input_button.coffee_please
actions:
  - action: switch.turn_on
    target:
      entity_id: switch.coffee_machine_power
  - wait_template: "{{ is_state('sensor.coffee_machine_machine_status', 'ready') }}"
    timeout: "00:10:00"
    continue_on_timeout: false
  - action: delonghi_coffeelink.start_beverage
    target:
      entity_id: switch.coffee_machine_power
    data:
      beverage: coffee
```

Report an empty water tank (Eletta Explore):

```yaml
alias: Water tank empty
triggers:
  - trigger: state
    entity_id: binary_sensor.coffee_machine_water_tank_empty
    from: "off"
    to: "on"
actions:
  - action: notify.notify
    data:
      message: The coffee machine needs water.
```

## How the data is updated

The integration **polls the cloud every 30 seconds** per machine; the machine
itself is never contacted directly. How fresh a value is depends on when the
machine last published it:

- **PrimaDonna Soul**: the integration keeps the status session open, so the
  status follows within about a minute. A status older than 3 minutes is shown as
  unknown instead of being passed off as current.
- **Eletta Explore**: publishes by itself every 4-5 minutes while it is on. Here,
  and for unrecognised models, the limit is 15 minutes.
- Counters change when the machine reports them, usually after a drink.

*Status Last Published* shows when the machine last reported. If the cloud does
not answer, the last values stay for up to three polls; after that all entities
except the buttons become unavailable until it answers again. A button pressed
meanwhile tries its command and reports an error if it does not get through.

## Known limitations

- Works through the cloud only: without internet, or while De'Longhi's cloud is
  down, nothing can be read or switched.
- While the official app is open on a phone, the machine may ignore commands
  (see [above](#important---coffee-link-mobile-app-must-be-closed)).
- The cloud confirms that it has taken a command, not that the machine has
  carried it out. *Machine Status* tells whether it did.
- The machine does not report which user profile is active.
- On the Eletta Explore each drink has to be started once in the app first, and a
  command can take minutes when the cloud session has to be set up. Switching
  profiles is untested there.
- Quantity, strength and temperature of a drink cannot be chosen from Home
  Assistant.
- Maintenance alarms exist for Eletta-style machines only.
- Whether a cup is in place, beans are left or the milk carafe is attached is not
  known to Home Assistant. Do not start a drink unattended.

## Troubleshooting

**"No De'Longhi machine found on this account"** - the account was created in the
other region, or the machine is not set up in the Coffee Link app. Check the app,
then try the other region.

**The action succeeds but nothing happens** - close the Coffee Link app
completely. On an Eletta Explore look under *Settings > System > Repairs* whether
the machine still has to be taught, and start the drink in question once in the
app. If it still does nothing, compare the bytes as described under
[Diagnostics](#diagnostics---capturing-what-the-official-app-sends).

**"... is offline on the De'Longhi cloud"** - the machine has lost its Wi-Fi or its
power. Check whether the app reaches it; switching the machine off and on at the
mains makes it connect again.

**"... did not confirm a cloud session"** - the machine or the cloud did not answer
in time and the command was not sent. After a failure the integration waits a
little before it tries again (15 seconds, at most 5 minutes); the message says how
long.

**Machine Status is unknown** - the machine has not published a status for a while,
see [How the data is updated](#how-the-data-is-updated). If *Status Last Published*
does not move although the machine is on, restart it at the mains.

**Everything but the buttons is unavailable** - the cloud has not answered for about two minutes.
The log contains the reason; the integration recovers by itself.

**Home Assistant asks to sign in again** - the cloud refuses the stored password,
usually because it was changed. Enter the current one.

For a bug report, attach the diagnostics file (*Settings > Devices & services >
De'Longhi Coffee Link >* three-dot menu *> Download diagnostics*). It contains no
e-mail address, password, serial number, PIN or names typed into the machine.

## Technical details

This integration implements the Coffee Link authentication and command protocol:

1. Authenticate to Gigya (SAP Customer Data Cloud) identity service
2. Request a signed JWT (HMAC-SHA1 over the Gigya session)
3. Exchange the JWT for an Ayla Networks SSO token
4. Poll Ayla Networks IoT cloud for the device properties (312 on the reference machine)
5. Send binary commands via the `data_request` property (base64-encoded)

Beverage command format - **PrimaDonna Soul** (fixed 18 bytes):

```
byte  0-1  : 0x0d 0x0d       prefix + length
byte  2-3  : 0x83 0xf0       command family: beverage
byte  4    : beverage_id     0x01 = espresso, 0x10 = hot water, etc.
byte  5    : action          0x01 = start, 0x02 = stop
byte  6-11 : recipe params   temperature, quantity, aroma
byte 12-13 : CRC16 AUG-CCITT over bytes 0..11
byte 14-17 : Unix timestamp (big-endian)
```

**Eletta Explore** (`DL-striker-cb`) uses a **variable-length** frame: the same `0x83 0xf0 <bev> <action>` header, then a variable recipe block (quantity in ml, intensity and milk encoded inline), the same CRC16 AUG-CCITT (over the whole frame before the CRC), the timestamp, and a 4-byte per-device signature. Because the recipe layout varies, the integration does not synthesize this frame; it **replays the exact frame captured from the official app** (see [Eletta Explore](#eletta-explore-and-other-non-soul-models)). The power-on frame uses family `0x84 0x0f` and is handled the same way.

## Diagnostics - capturing what the official app sends

If commands are accepted by the cloud (no error) but your machine does nothing
- common on models other than the PrimaDonna Soul this was built on - the
integration can capture the **exact bytes the official Coffee Link app sends**,
so they can be compared to what it generates.

Each device has a diagnostic sensor **Last Captured Command**
(`sensor.<machine>_last_captured_command`). In new installations it is disabled;
enable it on the device page first. To use it:

1. Make sure the integration is running and the device is online.
2. Open the **official Coffee Link app** and start a beverage (e.g. an espresso).
3. Within one polling cycle (~30 s), open **Developer Tools -> States** and look
   at `sensor.<machine>_last_captured_command`.
   - **State** = the app's raw base64 command.
   - **Attributes** decode it: `origin` (`app` vs `integration`), `beverage_name`,
     `params`, `crc_valid`, and **`matches_integration`**.
4. `matches_integration: true` means the integration generates the same bytes as
   the app (so any "machine ignores it" issue is environmental - e.g. the app
   holding the local session, see the note above). `matches_integration: false`
   means the app uses different bytes - **paste this sensor's attributes into a
   GitHub issue** and the command builder can be corrected for your model.

App-originated captures are also logged (enable debug logging for
`custom_components.delonghi_coffeelink`) as `CAPTURED app->machine command ...`.

## Adding a new machine model

Your machine isn't a PrimaDonna Soul or an Eletta Explore? **It very likely already works.** Unknown models default to the *learn-and-replay* path: trigger each drink (and power-on) once from the official Coffee Link app, Home Assistant captures the exact bytes and replays them (see [Eletta Explore](#eletta-explore-and-other-non-soul-models) for the procedure). That works on any Coffee Link machine without any code change.

If you'd like **first-class support** for your model (so it's recognised by name, and so we can document/optimise it), open an issue with the data below. Everything needed is already exposed by the integration's diagnostics - **no network sniffing, no rooting, just copy/paste.**

**1. Identify the machine**
- Commercial name + full reference under the machine (e.g. `Maestosa ECAM650.85.MS`).
- Coffee Link account region (EU / US).
- The `oem_model` and `sw_version`: enable debug logging for `custom_components.delonghi_coffeelink`, restart, and copy the `Discovered DeLonghi device:` log line.

**2. What the official app sends** (the ground truth we replay)
For each drink you care about, **start it from the official app** with Home Assistant running, then copy the **Attributes** of the `...Last Captured Command` sensor (Developer Tools → States). Do the same for **power-on**. Each block shows `style`, `beverage_id`, the full `recipe`/`hex`, `crc_valid`, and the device signature - exactly what's needed.

**3. The recipes the machine stores** (for the optional "zero-touch" path)
Press the **Dump Recipe Datapoints** diagnostic button and paste the logged block (it's read-only - it sends nothing to the machine). It selects datapoints by *blob family*, so it also catches your saved-recipe and bean-system recipes, and it deliberately leaves out the machine's serial number, its settings PIN and any name you typed in - the block is safe to paste into a public issue.

**4. Does it work after teaching?**
Tell us whether the Home Assistant buttons brew/power the machine after you've triggered them once from the app (yes/no per drink, and whether the machine was already on or in standby).

With that, adding first-class support is usually just a new `ModelProfile` subclass in [`model_profiles.py`](custom_components/delonghi_coffeelink/model_profiles.py) (detection rule + whether it learns from the app) - nothing else in the integration needs to change. The Eletta Explore reverse-engineering, captured frame-by-frame this way, is tracked in [issue #1](https://github.com/actabi/delonghi_coffeelink/issues/1) as a worked example.

## Development

The tests come in two suites, both on Python 3.14:

```bash
# tests/: protocol, session logic and actions, with stubs instead of Home Assistant
pip install -r requirements-test.txt
pytest

# tests_ha/: setup, config flow, entities and actions in the real Home Assistant
pip install -r requirements-test-ha.txt
pytest tests_ha
```

If Home Assistant's test helpers are installed, start the first suite with
`pytest -p no:respx -p no:pytest_homeassistant -p no:socket tests`. The state of
the integration on Home Assistant's quality scale is kept in
[`quality_scale.yaml`](custom_components/delonghi_coffeelink/quality_scale.yaml).

## Credits

- Reverse engineering of Coffee Link auth & protocol: @actabi (2026)
- Based on the Ayla Networks LAN protocol research from [jakecrowley/AylaLocalAPI](https://github.com/jakecrowley/AylaLocalAPI)
- DeLonghi BLE protocol research from [Arbuzov/home_assistant_delonghi_primadonna](https://github.com/Arbuzov/home_assistant_delonghi_primadonna)

## Disclaimer

This is an unofficial integration. De'Longhi and Ayla Networks may change the protocol at any time. Use at your own risk.

## License

MIT
