# DNS with GSS-TSIG (`nsupdate_gss`)

The `nsupdate_gss` DNS provider signs DNS updates with Kerberos (GSS-TSIG). Use it with
IdM/FreeIPA DNS or Active Directory DNS ("secure only" zones). It replaces the installer's
`--foreman-proxy-dns-provider nsupdate_gss`.

```bash
foremanctl deploy \
  --add-feature dns \
  --dns-provider nsupdate_gss \
  --dns-server dns.example.com \
  --dns-tsig-keytab /root/dns.keytab \
  --dns-tsig-principal foremanproxy/satellite.example.com@EXAMPLE.COM \
  [--dns-tsig-krb5-conf /root/krb5-dns.conf]
```

Both file paths are on the host you deploy on. The keytab is read on **every** deployment, so keep it in place.

## How it works

1. The Smart Proxy gets a Kerberos ticket from the keytab for `--dns-tsig-principal`.
2. It runs `nsupdate -g`, which asks Kerberos for a ticket to `DNS/<primary name server of the zone>`.
3. `--dns-server` only decides which address receives the update. It can be an IP address.

The primary name server is the MNAME field of the zone's SOA record (`dig SOA <zone>`). The DNS
server must hold the key for `DNS/<mname>`. With several domain controllers or IdM replicas, point
`--dns-server` at the server named in the SOA.

foremanctl mounts the keytab as a podman secret at `/etc/foreman-proxy/dns.keytab` and a krb5
drop-in at `/etc/krb5.conf.d/foreman-proxy-dns-gss.conf`, and sets
`KRB5CCNAME=FILE:/tmp/krb5cc_foreman_proxy`. Switching the provider or removing the `dns` feature
removes them again.

## Kerberos configuration

Without `--dns-tsig-krb5-conf`, foremanctl generates `default_realm` from the principal and finds
the KDC through DNS SRV records (`dns_lookup_kdc = true`). IdM and AD publish these records.

Pass `--dns-tsig-krb5-conf` when there are no SRV records, for cross-realm setups, or to pin KDCs.
The file must use `[libdefaults]`, `[realms]` and `[domain_realm]` only. `include` and `includedir`
lines are rejected, because the host paths they point to do not exist in the container.
The host `/etc/krb5.conf` is not used.

## IdM / FreeIPA

```bash
ipa service-add foremanproxy/satellite.example.com
ipa dnszone-mod example.com --dynamic-update=TRUE \
  --update-policy="grant foremanproxy\047satellite.example.com@EXAMPLE.COM wildcard * ANY;"
ipa-getkeytab -p foremanproxy/satellite.example.com -k /root/dns.keytab
```

## Active Directory

1. Create a service account for the Smart Proxy and export a keytab with `ktpass` (AES keys only) or `msktutil`.
2. Set the DNS zone to "Secure only" and allow the account to update it.
3. Point `--dns-server` at the domain controller named in the zone's SOA.

## Keytab rotation

Re-exporting a keytab invalidates older copies. Replace the file, then run `foremanctl deploy`.

## Troubleshooting

- **The API reports success but no record appears.** The Smart Proxy returns HTTP 200 when GSS
  negotiation fails. Check with `dig`, then look at `journalctl -u foreman-proxy` and `dig SOA <zone>`.
- **`DNS/<mname>` is not accepted.** The DNS server's keytab has no key for the SOA primary name server.
- **Clock skew.** Kerberos needs synchronized clocks.
- **Encryption types.** RC4-only AD keytabs fail under the default EL10 crypto policy. AES-SHA1 fails
  in FIPS mode; use AES-SHA2 keys there.
- **`Failed to initailize credentials cache from keytab`.** The principal is not in the keytab, or the realm is wrong.
