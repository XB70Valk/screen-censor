# Security

## Reporting a problem

Please report security problems **privately**, not in a public issue:
**[Report a vulnerability](https://github.com/XB70Valk/screen-censor/security/advisories/new)**
(GitHub's private reporting - only the maintainer sees it). Say what's affected and how to reproduce
it. Please don't include NSFW images.

## What counts

For example: a way for another program or person to control the censor without the API token, the
API being reachable from other computers when `[api] host` is `127.0.0.1`, the admin helpers
(`admin\`) letting a normal account change what runs with admin rights, or the censor being switched
off or loosened without that showing in the tamper log.

## Good to know

- The control API listens on this PC only (`127.0.0.1`) by default, and every request needs the token
  in `config.toml`. Treat that token like a password.
- screen-censor sends nothing anywhere. It only downloads things when you install it (Python packages
  and models) - see `install.ps1` and `tools\get_models.py`.
