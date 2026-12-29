# Testing the `nsupdate_gss` DNS provider

`./forge bind --gss` sets up an MIT KDC (realm `EXAMPLE.TEST`) and a BIND server that accepts
GSS-TSIG updates on the quadlet VM. It runs its own `kinit` + `nsupdate -g` round trip, so the
DNS side is proven before foremanctl is involved.

## Environment

```bash
./forge vms start --vms quadlet
./forge setup-repositories
./forge bind --gss
```

Files created on the VM (target-side paths):

| Path | Content |
|------|---------|
| `/root/dns.keytab` | keytab for `foremanproxy/<vm-fqdn>@EXAMPLE.TEST` |
| `/root/krb5-dns.conf` | krb5 snippet with realm and KDC |
| `/etc/named.keytab` | keytab for `DNS/<vm-fqdn>@EXAMPLE.TEST`, used by BIND |

The dev zones use the VM FQDN as the SOA primary name server in `--gss` mode, because the
Kerberos target is derived from it. `--dns-server` is `127.0.0.1`.

## Deploy and check

```bash
./foremanctl deploy \
  --initial-admin-password=changeme --tuning development \
  --add-feature dns --dns-provider nsupdate_gss --dns-server 127.0.0.1 \
  --dns-tsig-keytab /root/dns.keytab \
  --dns-tsig-principal foremanproxy/quadlet.example.com@EXAMPLE.TEST \
  --dns-tsig-krb5-conf /root/krb5-dns.conf
./forge dns-check
```

`forge dns-check` creates and deletes an A and a PTR record through the Smart Proxy API. It
decides PASS/FAIL with `dig`, because the API returns 200 even when GSS negotiation fails. Use
`--keep` to leave the records in place. If `forge bind --gss` passed but `dns-check` fails, the
problem is in foremanctl or the container, not in the KDC or BIND.

## Dev loop

1. Edit code under `src/roles/foreman_proxy/`.
2. `./foremanctl deploy` (parameters are persisted).
3. `./forge dns-check`.
4. On failure: `vagrant ssh quadlet -c 'sudo journalctl -u foreman-proxy -n 50 --no-pager'`.

## Automated tests

```bash
./forge test --pytest-args="-k nsupdate_gss"
python -m pytest tests/unit/migrate_test.py -vv -k gss
```

`tests/feature/foreman-proxy/dns_nsupdate_gss_test.py` skips itself unless `forge bind --gss` ran.
It deploys twice to prove the binary keytab secret is idempotent, and restores the previous
parameters afterwards. CI runs `forge bind --gss` on the CentOS Stream 10 job without
security hardening and with the default certificate source.

## Scenarios worth trying by hand

| Do | Expect |
|----|--------|
| `deploy` twice without changes | keytab and krb5 secrets `ok`; foreman-proxy not restarted |
| `--dns-tsig-principal foo@EXAMPLE.TEST` | `dns-check` fails; journal shows "Failed to initailize credentials cache" |
| Re-export the keytab with `kadmin.local ktadd`, then `deploy` | `dns-check` fails before, passes after |
| `--reset-dns-tsig-krb5-conf` | generated drop-in; `dns-check` fails here (no SRV records in the dev setup) |
| `--dns-tsig-krb5-conf` file with `includedir` | fails early in `check_features` |
| `--dns-tsig-keytab /nonexistent.keytab` | fails early in `check_features` |
| `--dns-provider nsupdate ...` or `--remove-feature dns` | drop-in and both secrets are removed |
| `./forge bind` (without `--gss`) while gss is deployed | `dns-check` fails although the API returns 200 |
