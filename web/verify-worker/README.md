# verify.actualic.net Worker

Forwards verification pages to the bot over the existing private connection. It doesn't forward the visitor's IP address, and has observability turned off, so nothing about the request is kept.

It also forwards `/song/<private link>`, where Web Scrobbler says what someone is playing in their browser (`.webscrobbler`). Deploy the Worker again before releasing a bot that has that command.

Setup (the maintainer does these; Actualic never changes Cloudflare itself):

1. In Cloudflare, create a Turnstile widget for `verify.actualic.net` (Managed mode). Keep the site key and secret.
2. In the Discord developer portal, add the redirect `https://verify.actualic.net/oauth` to the bot's OAuth2 redirects.
3. On the bot, set `ACTUALIC_VERIFY_ORIGIN=https://verify.actualic.net`, `ACTUALIC_VERIFY_EDGE_KEY` (a random value of at least 43 characters), `ACTUALIC_TURNSTILE_SITE_KEY` and `ACTUALIC_TURNSTILE_SECRET`.
4. Copy `wrangler.toml.example` to `wrangler.toml`, fill in the VPC service ID, run `wrangler secret put VERIFY_EDGE_KEY`, then `wrangler deploy`.
5. Check Cloudflare doesn't keep request logs for this zone: no Logpush job, and Workers observability off.

Server owners then use `.verification method web` and `.verification panel #gate`.
