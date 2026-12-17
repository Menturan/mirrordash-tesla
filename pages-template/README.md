# mirrordash-tesla-pages

The web page your Tesla developer app needs for the [MirrorDash](https://github.com/Menturan) Tesla module: it serves your public key and the login callback. Full guide: the module's `docs/SETUP.md`.

1. Click **Use this template → Create a new repository**. Name it exactly `<your-github-name>.github.io` and make it **public**. Then, if Pages is not on yet: **Settings → Pages → Deploy from a branch**, `main`, `/ (root)`.
2. Open `https://<your-github-name>.github.io/keygen.html` and click **Make my key**.
3. Click **Copy**, then **Open the key file on GitHub**, paste the key over the placeholder and commit.

## Files

- `keygen.html` makes your key pair in the browser. Nothing is sent anywhere.
- `.well-known/appspecific/com.tesla.3p.public-key.pem` is the file Tesla reads your public key from. It holds a placeholder until you paste your key.
- `callback.html` is served at `/callback`: Tesla sends the phone's browser there after login, and it passes the browser on to the mirror (local network addresses only, and only to the mirror's own `/api/modules/<name>/callback`).
- `.nojekyll` (empty) stops GitHub Pages from hiding the `.well-known` folder.
