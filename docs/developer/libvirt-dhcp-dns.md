# Libvirt DHCP and DNS providers

The `libvirt` DHCP and DNS providers of the Smart Proxy manage reservations and records in a
libvirt network. They are for **development and testing only** and are not supported in production.

One libvirt network is one subnet. DHCP reservations become `<host mac ip name/>` entries and DNS
records become `<dns><host>` entries (A/AAAA only; PTR operations are no-ops).

## Usage

```bash
foremanctl deploy \
  --add-feature dhcp --dhcp-provider libvirt \
  --add-feature dns  --dns-provider  libvirt \
  --foreman-proxy-libvirt-connection qemu:///system \
  --foreman-proxy-libvirt-network provision
```

`--foreman-proxy-libvirt-connection` (default `qemu:///system`) and
`--foreman-proxy-libvirt-network` (default `default`) are shared by both providers.

## How the container reaches libvirt

For a local connection URI (empty host, e.g. `qemu:///system`), foremanctl writes the drop-in
`/etc/containers/systemd/foreman-proxy.container.d/libvirt.conf`. It bind-mounts `/run/libvirt`
(the directory, because libvirt recreates its sockets on restart) and disables SELinux label
separation for the container. The drop-in is removed when neither service uses libvirt.

For a remote URI (`qemu+ssh://`, ...) nothing is mounted; making it reachable is up to the user.

The Smart Proxy runs as uid 991, which has no host account, and no polkit agent can answer
for it. Without both of these, `qemu:///system` fails with "Failed to find user record for uid
'991'" or "no polkit agent available":

- a host user with uid 991 (`useradd --system --uid 991 --no-create-home foreman-proxy-ctr`)
- `auth_unix_rw = "none"` in `/etc/libvirt/virtqemud.conf`, then restart `virtqemud.service`

This gives every local user full libvirt access: development and testing only. `./forge libvirt`
does both. `SecurityLabelDisable=true` in the drop-in is also required: without it SELinux denies
the socket connection. `network:///system` does not work (libvirt cannot read the caller's PID).

The `check_features` role fails the deployment when a local connection is requested and neither
`/run/libvirt/virtqemud-sock` nor `/run/libvirt/libvirt-sock` exists.

## Development environment

```bash
./forge libvirt          # installs and starts libvirt in the quadlet VM and defines the 'provision' network
./foremanctl deploy \
  --add-feature foreman-proxy \
  --add-feature dhcp --dhcp-provider libvirt \
  --add-feature dns  --dns-provider  libvirt \
  --foreman-proxy-libvirt-network provision
```

The `provision` network is 192.168.73.0/24 (NAT, domain `example.com`). `./forge libvirt --tftp`
additionally sets the TFTP root and `<bootp file='pxelinux.0'/>`, which libvirt cannot set per
host. Combine it with `--add-feature tftp --tftp-servername 192.168.73.1 --tftp-pxelinux`.

## Manual checks

Inside the VM, as root:

```bash
cat /etc/containers/systemd/foreman-proxy.container.d/libvirt.conf
podman exec foreman-proxy ruby -rlibvirt -e 'puts Libvirt.open("qemu:///system").lookup_network_by_name("provision").xml_desc'
virsh net-dumpxml provision | grep 'host mac'
```

## Tests

`tests/feature/foreman-proxy/libvirt_test.py` redeploys with the libvirt providers. It is skipped
unless `virsh -c qemu:///system net-info provision` succeeds on the server, i.e. after
`./forge libvirt`.

```bash
./forge test --pytest-args="-k libvirt"
python -m pytest tests/unit/migrate_test.py -vv -k libvirt
```

## Migration

`foreman_proxy::dhcp_provider: libvirt` and `foreman_proxy::dns_provider: libvirt` map to the
matching providers. `libvirt_connection` and `libvirt_network` are only migrated when one of the
two services is enabled with the libvirt provider.
