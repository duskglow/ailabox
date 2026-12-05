# Running Ailabox at home

Ailabox can run on a machine at home or behind a router. Reading, searching and
sending work the same; the two things that need thought are **receiving mail** (the
internet has to reach port 25) and **the certificate** mail servers see.

## Receiving mail

Other mail servers deliver to whatever your domain's MX record names, on port 25.
At home that's usually not possible directly: many internet providers block incoming
port 25, and you may not want your home address in DNS.

The dependable answer is a small server with a public address (any cheap VPS) that
passes port 25 through to Ailabox over a private tunnel such as Tailscale or
WireGuard.

1. **Tunnel.** Connect the VPS and the Ailabox machine (Tailscale, WireGuard...).
   From the VPS, `telnet <ailabox tunnel address> 25` should show Stalwart's
   greeting. (Once step 2 is done, a plain telnet from the VPS is refused: Stalwart
   then expects every connection from the VPS to start with a PROXY header.)
2. **Tell Stalwart to trust the VPS.** A plain port forward makes every message look as
   if it came from the VPS, which breaks spam checks and SPF, and one ban on the VPS
   shuts everyone out. Instead, the VPS sends the real sender's address with the PROXY
   protocol, and Stalwart believes it from the VPS only. In **Administration → Mail server →
   Relay in front**, add the address the VPS's connections arrive from to port 25 (and
   to any other port it forwards), then restart Stalwart (`docker compose restart
   stalwart`). Other servers connecting directly are unaffected. That address isn't
   always the VPS's tunnel address: see [The address Stalwart sees](mail-server.md#the-address-stalwart-sees).
3. **Forward port 25 on the VPS** with the PROXY protocol on. With nginx (the `stream`
   module, at the top level of `nginx.conf`, not inside `http`):

   ```nginx
   stream {
       server {
           listen 25;
           listen [::]:25;
           proxy_pass 100.64.0.10:25;   # the Ailabox machine's tunnel address
           proxy_protocol on;
           proxy_connect_timeout 10s;
           proxy_timeout 10m;
       }
   }
   ```

   With HAProxy, use `mode tcp` and `send-proxy-v2` on the server line.
4. **DNS.** Add an A (and AAAA) record such as `mx.example.com` for the VPS's public
   address. On Cloudflare, leave it **DNS only** (grey cloud): Cloudflare's proxy
   doesn't carry mail. Then set the mail server name in **Administration → Domains** to that
   name, so Stalwart greets other servers with it.
5. **Check from outside**: `telnet mx.example.com 25` from another network should show
   `220 mx.example.com ...`.
6. **Switch the MX** records (shown in Administration → Domains) to the new name when you're
   ready. Mail from before keeps arriving at the old provider; import it from there.

For sending, use a relay (see [DNS and deliverability](dns.md)): home addresses are
widely blocked for outgoing mail.

## The certificate

Mail servers and mail apps expect a trusted certificate for your mail server's name.
A Cloudflare edge certificate can't be used for this (its key never leaves
Cloudflare, and mail doesn't pass through Cloudflare's proxy), and a home server
usually can't answer Let's Encrypt's web challenge.

If your domain's DNS is on Cloudflare, Ailabox can get a Let's Encrypt certificate
through DNS instead: **Administration → Domains → your domain → Advanced → Certificate**.
Paste a Cloudflare API token with **Zone → Zone → Read** and **Zone → DNS → Edit**,
limited to that domain. The certificate covers the domain and every name under it
(`*.example.com`), so it includes your mail server's name, and it renews itself.

The token is only used for the temporary `_acme-challenge` records Let's Encrypt checks,
plus one TLS-reporting record (`_smtp._tls`). Your MX, SPF, DMARC and other records are
never changed.
