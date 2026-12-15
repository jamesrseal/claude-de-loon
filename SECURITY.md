# Security

Claude de Loon holds sensitive things: account passwords (as scrypt hashes), sign-in sessions, and
each person's YouTube Music headers, which work like their YouTube password.

## Reporting a problem
Please **don't** open a public issue. Report it privately through GitHub:
**Security** tab → **Report a vulnerability** (https://github.com/jamesrseal/claude-de-loon/security/advisories/new).
Include what someone could do, and the steps to show it. We'll reply as soon as we can and credit
you in the fix, if you'd like.

## Running it safely
- Keep the image updated (see "Updating" in the README).
- Don't expose port 8077 to the internet directly. Use Tailscale, or a reverse proxy with HTTPS.
- Treat the config folder like a password manager: its `browser.json` files give access to those YouTube accounts.
- Only give admin accounts to people you'd trust with everyone's accounts.
