# DNS and deliverability

Mail from a new server is judged by its DNS. Set all of these before sending real mail.

## Records

| Record | Example | Purpose |
|---|---|---|
| A / AAAA | `mx.example.com → 203.0.113.10` | Mail server address |
| A / AAAA | `mail.example.com → 203.0.113.10` | Web app address |
| MX | `example.com MX 10 mx.example.com` | Where mail for the domain goes |
| PTR | `203.0.113.10 → mx.example.com` | Reverse DNS, set at your host provider |
| SPF | `example.com TXT "v=spf1 mx -all"` | Servers allowed to send for the domain |
| DKIM | `<selector>._domainkey.example.com TXT "v=DKIM1; ..."` | Signature key; Stalwart generates it |
| DMARC | `_dmarc.example.com TXT "v=DMARC1; p=quarantine; rua=mailto:..."` | Policy for failed checks |
| MTA-STS | `_mta-sts.example.com TXT "v=STSv1; id=..."` | Require TLS for incoming mail |
| TLS-RPT | `_smtp._tls.example.com TXT "v=TLSRPTv1; rua=mailto:..."` | TLS failure reports |

Stalwart produces the full set for each domain (a BIND-style zone). Ailabox's
**Administration → Domains** lists it and checks what's published; see
[Addresses and domains](addresses.md).

Start DMARC at `p=none` while you check reports, then move to `quarantine` or
`reject`.

## Sending through a relay

If outbound port 25 is blocked, or your address has a poor reputation (residential
and cloud ranges usually do), send through a relay: an SMTP relay service, your ISP's
smarthost, or a server of your own. Your mail is still signed with your domain's DKIM
key, so it stays recognisably yours.

Set it up in **Administration → Domains → Sending through a relay**:

1. Choose the provider, or **Another provider** and fill in its server and port.
   Cloudflare Email Service, Amazon SES, SMTP2GO and Forward Email are filled in for you.
2. Enter the SMTP user name and password from the provider. Many providers issue these
   separately from your account login.
3. **Check and save** signs in to the relay without sending anything, then saves. If
   the check fails, the reason is shown, and **Save anyway** is there if you're sure.

Mail between your own addresses stays on your server; everything else goes through the
relay. The password is stored by Stalwart, not by Ailabox.

The relay's SPF entry (for example `include:spf.smtp2go.com`) is added to each domain's
SPF record on the same page, so `v=spf1 mx -all` becomes
`v=spf1 mx include:spf.smtp2go.com -all`. Publish the updated record and **Check** it.

Most relay services also ask you to verify your domain with them first, usually by
publishing a DNS record or two of their own.

Some services send with a bounce address on a domain of their own, such as Amazon SES
(`amazonses.com`), or on a subdomain of yours they manage, such as Cloudflare
(`cf-bounce.example.com`). Receivers then check SPF against that domain, so your own
SPF record needs nothing for the relay; leave its SPF entry empty if the provider's
guide doesn't give one. DMARC passes on the DKIM signature.

**Cloudflare Email Service:** onboard the domain under Email Sending, which adds its
records for you. The user name is literally `api_token`, and the password is a
Cloudflare API token with the *Email Sending: Edit* permission. It uses port 465 with
TLS from the start.

## Checking

- Send a message to [mail-tester.com](https://www.mail-tester.com) and aim for 10/10.
- Send to a Gmail account and use **Show original**: SPF, DKIM and DMARC should all
  say `PASS`.
