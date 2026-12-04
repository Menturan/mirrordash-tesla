# pages-template

The files for the web address your Tesla app needs (a GitHub Pages user site `<name>.github.io`, or any HTTPS domain):

- `.well-known/appspecific/com.tesla.3p.public-key.pem` is a placeholder. Replace it with your own `public-key.pem`.
- `callback.html` is served at `/callback`: Tesla sends the phone's browser there after login, and it passes the browser on to the mirror (local network addresses only, and only to the mirror's own `/api/modules/<name>/callback`).
- `.nojekyll` (empty) stops GitHub Pages from hiding the `.well-known` folder.
- Put all of it at the root of the site. Step by step: [docs/SETUP.md](../docs/SETUP.md).
