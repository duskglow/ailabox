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
**Settings → Domains** lists it and checks what's published; see
[Addresses and domains](addresses.md).

Start DMARC at `p=none` while you check reports, then move to `quarantine` or
`reject`.

## Sending through a relay

If outbound port 25 is blocked, or your address has a poor reputation (residential
ranges usually do), send through a relay such as your VPS, your ISP's smarthost, or an
SMTP relay service. Configure it in Stalwart as an outbound route. Add the relay to
your SPF record, e.g. `v=spf1 mx include:relay.example.net -all`.

## Checking

- Send a message to [mail-tester.com](https://www.mail-tester.com) and aim for 10/10.
- Send to a Gmail account and use **Show original**: SPF, DKIM and DMARC should all
  say `PASS`.
