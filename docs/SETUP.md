# Setting up the Tesla module

Two ways to get the car's values onto your mirror. Pick one.

| Source | Pick it if | What you need |
| :--- | :--- | :--- |
| **Home Assistant** | You already run Home Assistant with its **Tesla Fleet** or **Teslemetry** integration. | HA's address, a long-lived access token, the car's entity prefix. Five minutes. |
| **Tesla Fleet API** | You don't, or you want the mirror to talk to Tesla directly. | A free Tesla developer app, a public key on a web address you control, a one-time login. About 30 minutes. |

```mermaid
flowchart LR
    subgraph A[Home Assistant]
        car1[Car] --> ha[Tesla Fleet or Teslemetry integration] --> mirror1[Mirror module]
    end
    subgraph B[Fleet API]
        car2[Car] --> tesla[Tesla Fleet API] --> mirror2[Mirror module]
    end
```

## A. Home Assistant

1. In Home Assistant, make sure the **Tesla Fleet** or **Teslemetry** integration is set up and shows your car.
2. Create a token: your profile (bottom left in HA) → **Security** → **Long-lived access tokens** → **Create token**. Copy it.
3. Optional: find the car's entity prefix. Open **Settings → Devices & services → Entities** and search for `battery level`. An entity id like `sensor.my_tesla_battery_level` has the prefix `my_tesla`.
4. On the mirror's admin page, open **Modules → Tesla** and set **Data from** to *Home Assistant*, then fill in **Home Assistant address** (for example `http://homeassistant.local:8123`) and **Access token**. Save.

The **Entity prefix** is optional. Empty takes the only car in Home Assistant. With several cars the card lists them (`Several cars in Home Assistant: set the entity prefix to one of …`); set the prefix to one of them. With none it says `No Tesla found in Home Assistant.` If a prefix you set is wrong, the card says `No Tesla found with the prefix …` and suggests prefixes that exist.

**To see "Driving":** HA's *Tesla Fleet* and *Teslemetry* integrations ship the car's *Shift state* (and *Speed*) entities **disabled by default**, so the module cannot tell that the car drives. **Enable the *Shift state* entity** (and *Speed* if you like): open it in **Settings → Devices & services → Entities** (tick *Show disabled entities* in the filter), then **Settings → Enable**. Until you do, the card shows *Parked* while you drive. The names may look different between HA versions.

That's all for Home Assistant; the rest of this guide is for the Fleet API.

## B. Tesla Fleet API

### 1. Pick a web address

Tesla only accepts apps whose public key is served from a web address you control. This guide uses GitHub Pages (free): `https://<username>.github.io`. Any HTTPS domain works too, if you can put files at its root. Write `<domain>` below for the address without `https://`, for example `yourname.github.io`.

You need a free GitHub account. Do step 3 first if you don't have the web address yet: the Tesla app in step 2 asks for it.

### 2. Create a Tesla developer app

1. Go to [developer.tesla.com](https://developer.tesla.com) and log in with your Tesla account. Accept the terms. Tesla's pages change now and then, so the wording below may look different.
2. Create an application (**Request access** / **Create app** or similar). Fill in:
   - **Name** and **purpose**: anything, for example *My mirror* and *Show my car's battery on my own mirror*.
   - **Allowed origin**: `https://<domain>`
   - **Allowed redirect URI**: `https://<domain>/callback`
   - **Scopes**: *Vehicle information* (`vehicle_device_data`) and *offline access* (so the login lasts).
3. Save, then note the **Client ID** and the **Client secret**.

The module only reads data. Don't tick scopes for commands or charging.

### 3. Make your site

1. Open the template: [github.com/Menturan/mirrordash-tesla-pages](https://github.com/Menturan/mirrordash-tesla-pages). Click **Use this template → Create a new repository**.
2. Name the repository exactly `<username>.github.io` and make it **public**. Create it.
3. If GitHub Pages is not on yet: in the repository, **Settings → Pages**, set the source to *Deploy from a branch*, branch `main`, folder `/ (root)`. Wait a minute or two for it to publish.

On another HTTPS domain: on the template page choose **Code → Download ZIP** and put its files at the root of your site, hidden ones too.

### 4. Make and publish your key

1. Open `https://<username>.github.io/keygen.html` and click **Make my key**. The key is made in your browser; nothing is sent anywhere.
2. Click **Copy**, then **Open the key file on GitHub**. Select everything in the file, paste your public key over it and **Commit changes**.
3. Wait a minute or two, then open `https://<username>.github.io/.well-known/appspecific/com.tesla.3p.public-key.pem`. It must show `-----BEGIN PUBLIC KEY-----`.

The private key is optional. The page can download it as `private-key.pem`. The module only reads data and does not need it; keep it somewhere safe if you save it, and **never upload it**.

If you prefer `openssl` (or use your own domain), make the pair yourself and put the public key in `.well-known/appspecific/com.tesla.3p.public-key.pem` under the same file name:

```bash
openssl ecparam -name prime256v1 -genkey -noout -out private-key.pem
openssl ec -in private-key.pem -pubout -out public-key.pem
```

`callback.html` is the page Tesla sends your phone to after login (`https://<domain>/callback`; GitHub Pages serves `callback.html` for `/callback`). It passes the browser on to your mirror, but only to the mirror's own callback address (`/api/modules/<name>/callback`) on a home network, never to an outside address or another page.

### 5. Module settings

On the mirror's admin page, open **Modules → Tesla**, keep **Data from** at *Tesla Fleet API*, and fill in:

| Setting | Value |
| :--- | :--- |
| Client ID / Client secret | From step 2. |
| Domain | `<domain>`, e.g. `yourname.github.io`. Any form works (`https://yourname.github.io/`, `Yourname.GitHub.io`): only the host is used. |
| Region | *Europe, Middle East and Africa* or *North America and Asia-Pacific*: the one your Tesla account belongs to. |
| Car | Optional: the car's VIN or name. Blank means the first car on the account. |
| Requests per month | Leave at 4500 (see Costs). |

Save. The card first checks that your public key is reachable. If it isn't, it says so instead of showing **Log in**:

- `No public key at … yet`: the file is missing. On GitHub Pages check that `.nojekyll` is there.
- `The file at … is not a public key yet`: it still holds the placeholder. Paste your key (step 4).
- `Can't reach <domain> to check the public key`: the mirror can't open your site. Check the **Domain** and the mirror's internet.

When the key is found, the card shows **Log in** with a QR code and an address.

### 6. Log in (once)

1. With a phone on the **home network** (the login address and the callback only work from there; on mobile data you get `The Tesla login only works from your home network`), scan the card's QR code (or type the address under *Or open*, `http://<the mirror's address>/api/modules/<instance>/login`).
2. Log in to Tesla and accept.
3. Tesla sends the phone to `https://<domain>/callback`, which forwards it to the mirror. The phone shows a short page that says the login worked.
4. The module registers your app with Tesla once, by itself. If that fails the page and the card say so; check the public key address from step 4.

**If the forwarding does not work** (a private DNS, a browser that blocks the hop): the callback page shows the full address with a **Copy** button. Paste it into **Login address or code** in the module's settings and save. The module logs in from it and then ignores it, so you can leave it or clear it.

The login is kept on the mirror and refreshes itself. If Tesla ever asks again (the card shows **Log in**), repeat this step.

### 7. Costs

Tesla charges for Fleet API use. Check [Tesla's Fleet API pricing](https://developer.tesla.com/docs/fleet-api) for the current prices and the discount for individuals; they change, so none are quoted here. Tesla has offered individuals a discount of about $10 a month; confirm it is still available.

What the module does to keep it in check:

- It **never wakes the car**. It checks the vehicle list (*is it online?*) first and asks for the full data (`vehicle_data`) only when the car is awake.
- It **lets the car fall asleep**. A Tesla sleeps only after about 15 minutes without a `vehicle_data` call, so after a read that finds the car parked the module makes no data call for 21 minutes and only checks the list.
- Only `vehicle_data` is counted, also a 408 answer from a car that just fell asleep. The vehicle list is not counted: Home Assistant, TeslaMate and others treat it as free, though Tesla's pricing page does not say so explicitly.
- It reads every 3 minutes while driving and every 10 minutes while charging. A sleeping car is checked with the list every 10 minutes, and read at once when it wakes. No two reads come closer than the budget's spacing (3 minutes at least), whatever the answer was. After a failed read the next one waits 10 minutes, then 20, 40, 80 and at most 2 hours, until a read works. A broken login, an unreachable Tesla or a failing app registration is retried calmly too (the registration at most every 10 minutes, doubling up to once a day). The schedule is saved, so a restart of the mirror keeps a parked car's 21-minute rest.
- It keeps to **Requests per month** (default 4500). Whenever the month's spending runs ahead of an even pace, it spreads what is left over the rest of the month, so the budget cannot run out early.
- It does nothing while the mirror's screen is off.
- When the budget is used up, the card keeps the last known values and says so until the next month.
- The card's footer shows `API used/limit`.

A car that drives twice and charges once a day uses about 30 data calls a day, around 900 a month. Each Tesla card on the mirror has its own budget and asks Tesla on its own, so two cards for the same car cost twice as much.

```mermaid
flowchart TD
    poll[Poll due] --> list[Vehicle list: free]
    list -->|asleep or offline| wait[Check the list again in 10 min]
    list -->|online| due{Just woke, or next read due?}
    due -->|no| wait
    due -->|yes| read["vehicle_data: counted"]
    read -->|driving| d[Next read in 3 min]
    read -->|charging| c[Next read in 10 min]
    read -->|parked| p[No read for 21 min: the car can sleep]
```

Lower the budget if you want a tighter cap.

### 8. Insurance mileage countdown (optional)

If your insurance limits the distance per year, set under **Insurance mileage**:

- **Start date**: the first day of the insurance year, `YYYY-MM-DD`.
- **Odometer at start**: the odometer on that day.
- **Allowed distance per year**.

The last two are in the unit you chose under **Distance unit** (or the mirror's, with *Same as the mirror*). The card then shows how much is left and warns when you drive faster than the allowance lasts. It rolls over to the next year by itself on the start date's anniversary, remembering the odometer then. Leave the start date, the odometer or the allowed distance empty for no line (a `0` odometer is a value: a new car). It works with both sources.

## Troubleshooting

| What you see | Likely cause and fix |
| :--- | :--- |
| Tesla's login page says *redirect URI mismatch* (or similar) | **Allowed redirect URI** in the Tesla app must be exactly `https://<domain>/callback`, and **Domain** in the module the same `<domain>`. |
| `No public key at … yet` | The key file isn't published. Open the address in a browser. On GitHub Pages check that `.nojekyll` is in the repository and that Pages is on (step 3). |
| `The file at … is not a public key yet` | The file still holds the placeholder. Open `/keygen.html` on your site and paste the key into it (step 4). |
| `Can't reach <domain> to check the public key` | The mirror can't open your site. Check **Domain** for typos and the mirror's internet. |
| `The Tesla login only works from your home network` | You opened the login address from outside, for example on mobile data. Join the home Wi-Fi and scan the QR code again. |
| `Tesla refused the registration` / the card says to check the public key | The key isn't reachable. Open `https://<domain>/.well-known/appspecific/com.tesla.3p.public-key.pem` in a browser. On GitHub Pages a missing `.nojekyll` file is the usual cause (it hides `.well-known`). Also check the file really holds your public key, not the placeholder. The module retries after 10 minutes, then less and less often, up to once a day. |
| `Tesla did not accept the client ID and secret` | Wrong **Client ID**/**Client secret**, or the app isn't approved yet. |
| `Can't reach Tesla to register the app` | The mirror's internet or Tesla's servers. It tries again later, after 10 minutes at first and then less and less often. |
| The card says the car is **asleep** | Normal. The module does not wake it, so values are the last known ones until the car wakes by itself (or you open the Tesla app). |
| *Monthly budget used up* | Raise **Requests per month** if your Tesla plan allows it, or wait for the next month. |
| *Can't reach Tesla* | The mirror's internet or Tesla's servers. The card shows the last known values and retries. |
| *No car named or with VIN …* | **Car** doesn't match; clear it to take the first car. |
| Login shows an error on the callback page | Start again from the QR code; a login address works once. |
| *No Tesla found with the prefix …* (Home Assistant) | The prefix is wrong; the card suggests ones that exist. Or clear it to take the only car. |
| *Several cars in Home Assistant: set the entity prefix to one of …* | Pick one of the listed prefixes. |
| *No Tesla found in Home Assistant.* | The Tesla Fleet or Teslemetry integration shows no car yet. Check section A, step 1. |
| *Home Assistant rejected the token* | Make a new long-lived token. |
| Always *Parked*, never *Driving* (Home Assistant) | Enable the disabled *Shift state* and *Speed* entities (section A). |

## Privacy and security

- The login tokens stay on the mirror, in the module's data folder (`token.json`, readable only by the mirror's user). That folder is **included in the mirror's backups**, so protect backups like a password. The mirror's fetch cache holds Tesla's answers too.
- The module does not ask for the car's location.
- The **Client secret** is stored as a password setting.
- Use the module only with your own account and car. The private key never leaves your computer.
- The Home Assistant token is a password setting too and only goes to your Home Assistant.
