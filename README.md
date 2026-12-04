# mirrordash-tesla

Your Tesla's battery, charging and status on your MirrorDash, from Tesla's Fleet API or from Home Assistant.

![Screenshot](screenshot.png)

## What it shows

The battery level and range are always there. Tick the rest under **Show**:

| Field | Shows |
| :--- | :--- |
| Status line | Charging (with power and when it is full), Parked, Driving, or Asleep since …. |
| Charge limit | The charge limit marked on the battery bar. |
| Charging speed | Range added per hour, e.g. `+ 38 km/h`. |
| Charging power | kW. |
| Time when fully charged | Clock time. |
| Locked / unlocked, Sentry mode, Climate on / off | Small chips. |
| Temperature inside / outside | In the mirror's temperature unit. |
| Insurance mileage | How much of the year's allowed distance is left. |
| Tyre pressure | The four tyres in bar; one below 2.5 bar is drawn in the warning colour. |
| Odometer | Total distance. |
| Software version, Open doors and windows | Off by default. |

A battery below 20 % shows *Low battery*. While the car sleeps, or Tesla can't be reached, the card shows the last known values and says so.

## Two sources

- **Tesla Fleet API**: the mirror asks Tesla directly. Needs a free Tesla developer app and a public key on a web address of yours (GitHub Pages works). One-time login with your phone.
- **Home Assistant**: reads the entities of HA's *Tesla Fleet* or *Teslemetry* integration. Needs only HA's address, a long-lived token and the entity prefix. The *Shift state* and *Speed* entities are disabled by default in HA; enable them to see *Driving*.

Step by step: **[docs/SETUP.md](docs/SETUP.md)**. The `pages-template/` folder holds the files for the web address.

## Units

**Distance unit**: *Same as the mirror* (follows the mirror's setting), *Kilometres*, *Miles* or *Mil* (10 km, as used in Sweden and Norway). Temperatures follow the mirror's setting.

## Insurance mileage countdown

Give a start date (`YYYY-MM-DD`), the odometer on that day and the allowed distance per year, both in the unit chosen above. The card shows what is left, `of` the total, and a marker for how far into the year you are; it warns when you drive faster than the allowance lasts. The year rolls over by itself on each anniversary. Works with both sources.

## Costs (Fleet API)

Tesla bills Fleet API calls, so the module is careful: it **never wakes the car**, leaves a parked car alone for 21 minutes so it can fall asleep, reads every 3 minutes while driving and every 10 while charging, counts the billed data calls and spreads what is left of **Requests per month** (default 4500) over the rest of the month so it never runs out early, pauses while the mirror's screen is off, and shows `API used/limit` in the footer. When the budget is used up it keeps the last values until next month. Check Tesla's site for current prices and the discount for individuals. Home Assistant costs nothing extra here.

## Charging animation

While charging, the battery bar has a slow, endless glow. It runs only while the car charges and is switched off when the viewer prefers reduced motion (`prefers-reduced-motion`). (`mirrordash-sdk validate` warns about any infinite animation; this is why.) The **Charging animation** setting switches it off: an endless animation makes the mirror redraw the screen continuously, which keeps a Raspberry Pi busy and warm while the car charges.

## Installation

Needs a MirrorDash newer than 0.21.4: the Tesla login uses `fetch_json(cache=False)`, so the mirror never keeps your Tesla tokens in its fetch cache.

On the mirror's admin page, open **Modules**: if the module is in the list, install it with one click.
Or paste `git+https://github.com/Menturan/mirrordash-tesla.git` under **Modules → Add modules → Install from a Git URL or folder**.

## Settings

| Setting | What it does |
| :--- | :--- |
| Data from | *Tesla Fleet API* or *Home Assistant*. |
| Client ID, Client secret | Your Tesla app's credentials (Fleet API). The secret is a password setting. |
| Domain | Where your public key is hosted, e.g. `yourname.github.io` (Fleet API). |
| Region | *Europe, Middle East and Africa* or *North America and Asia-Pacific* (Fleet API). |
| Car | Optional VIN or name; blank is the first car (Fleet API). |
| Login address or code | Fallback: paste the address the callback page shows if the login did not reach the mirror (Fleet API). |
| Requests per month | The Fleet API budget that paces polling (4500). |
| Home Assistant address, Access token | Your HA's address and a long-lived token (HA). Shared by all Tesla cards on the mirror. |
| Entity prefix | The car's entity name prefix, e.g. `my_tesla` (HA). |
| Show | Which fields the card shows (see above). |
| Distance unit | Same as the mirror, km, miles or mil. |
| Charging animation | The slow pulse along the battery line while charging (on). Off saves the Raspberry Pi work. |
| Start date, Odometer at start, Allowed distance per year | The insurance mileage countdown. |
| Update interval | How often the card is redrawn (30 s). Tesla is asked only as often as the budget allows. |

## Develop

```bash
uv run pytest                    # the module's tests
uvx mirrordash-sdk validate .    # checks the module before you push it
```

## License

[MIT](LICENSE)

Not affiliated with Tesla. Tesla is a trademark of Tesla, Inc.
