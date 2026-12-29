"""Integration tests for the libvirt DHCP and DNS providers (development and testing only).

Skipped unless the server has a libvirt network named 'provision', i.e. after `./forge libvirt`.
"""
import json
import subprocess
from urllib.parse import urlencode

import pytest
import yaml

NETWORK = 'provision'
SUBNET = '192.168.73.0'
DROPIN = '/etc/containers/systemd/foreman-proxy.container.d/libvirt.conf'

PROXY_FLAVORS = {'foreman-proxy-content', 'capsule'}

LIBVIRT_ARGS = [
    '--add-feature', 'dhcp',
    '--dhcp-provider', 'libvirt',
    '--add-feature', 'dns',
    '--dns-provider', 'libvirt',
    '--foreman-proxy-libvirt-connection', 'qemu:///system',
    '--foreman-proxy-libvirt-network', NETWORK,
]


def _foremanctl(*args):
    result = subprocess.run(['./foremanctl', *args], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def _read_secret(server, name):
    cmd = server.run(
        "podman secret inspect "
        "--format '{{.SecretData}}' "
        f"--showsecret {name}"
    )
    assert cmd.succeeded
    return yaml.safe_load(cmd.stdout)


@pytest.fixture(scope="module", autouse=True)
def deploy_libvirt(server, flavor, obsah_parameters_file):
    if not server.run(f"virsh -c qemu:///system net-info {NETWORK}").succeeded:
        pytest.skip(f"libvirt network {NETWORK} not found; run ./forge libvirt")

    with open(obsah_parameters_file) as f:
        original_parameters = f.read()

    # Already deployed with the libvirt providers: test that state, skip the slow redeploys.
    if all(f'foreman_proxy_{svc}_provider: libvirt' in original_parameters for svc in ('dhcp', 'dns')):
        yield
        return

    command = 'deploy-proxy' if flavor in PROXY_FLAVORS else 'deploy'
    try:
        _foremanctl(command, *LIBVIRT_ARGS)
        yield
    finally:
        # Restore the persisted parameters and redeploy so libvirt does not leak into later tests.
        with open(obsah_parameters_file, 'w') as f:
            f.write(original_parameters)
        _foremanctl(command)

    assert not server.file(DROPIN).exists, "libvirt drop-in was not removed after restore"


def test_dhcp_settings_use_libvirt_provider(server):
    settings = _read_secret(server, 'foreman-proxy-dhcp-yml')
    assert settings.get(':enabled') is True
    assert settings.get(':use_provider') == 'dhcp_libvirt'

    provider = _read_secret(server, 'foreman-proxy-dhcp_libvirt-yml')
    assert provider.get(':enabled') is True
    assert provider.get(':url') == 'qemu:///system'
    assert provider.get(':network') == NETWORK


def test_dns_settings_use_libvirt_provider(server):
    settings = _read_secret(server, 'foreman-proxy-dns-yml')
    assert settings.get(':enabled') is True
    assert settings.get(':use_provider') == 'dns_libvirt'

    provider = _read_secret(server, 'foreman-proxy-dns_libvirt-yml')
    assert provider.get(':enabled') is True
    assert provider.get(':network') == NETWORK


def test_other_providers_disabled(server):
    assert _read_secret(server, 'foreman-proxy-dhcp_kea-yml').get(':enabled') is False
    assert _read_secret(server, 'foreman-proxy-dns_nsupdate-yml').get(':enabled') is False


def test_libvirt_dropin(server):
    dropin = server.file(DROPIN)
    assert dropin.exists
    assert 'Volume=/run/libvirt:/run/libvirt' in dropin.content_string
    assert 'SecurityLabelDisable=true' in dropin.content_string


@pytest.mark.parametrize('feature,provider', [
    ('dhcp', 'dhcp_libvirt'),
    ('dns', 'dns_libvirt'),
])
def test_smart_proxy_runs_libvirt_provider(proxy_v2_features, feature, provider):
    assert feature in proxy_v2_features
    assert proxy_v2_features[feature].get('state') == 'running'
    assert proxy_v2_features[feature].get('settings', {}).get('use_provider') == provider


def test_dhcp_reservation_crud(server, curl_request, proxy_base_url):
    ip, mac, name = '192.168.73.50', '52:54:00:aa:bb:cc', 'libvirt-test1.example.com'

    response = curl_request("dhcp", base_url=proxy_base_url, return_body=True)
    assert response.succeeded, response.stderr
    assert any(subnet['network'] == SUBNET for subnet in json.loads(response.stdout))

    response = curl_request(
        f"dhcp/{SUBNET}", base_url=proxy_base_url, method="POST",
        data=urlencode({'ip': ip, 'mac': mac, 'hostname': name}),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert response.succeeded, response.stderr
    assert response.stdout.strip() in ("200", "201")

    try:
        xml = server.run(f"virsh -c qemu:///system net-dumpxml {NETWORK}").stdout
        assert mac in xml and ip in xml

        response = curl_request(f"dhcp/{SUBNET}/ip/{ip}", base_url=proxy_base_url, return_body=True)
        assert response.succeeded, response.stderr
        assert json.loads(response.stdout)[0]['ip'] == ip
    finally:
        response = curl_request(f"dhcp/{SUBNET}/ip/{ip}", base_url=proxy_base_url, method="DELETE")
        assert response.succeeded, response.stderr
        assert response.stdout.strip() in ("200", "204")

    xml = server.run(f"virsh -c qemu:///system net-dumpxml {NETWORK}").stdout
    assert mac not in xml


def test_dns_record_crud(server, curl_request, proxy_base_url):
    fqdn, ip = 'libvirt-test1.example.com', '192.168.73.50'

    response = curl_request(
        "dns/", base_url=proxy_base_url, method="POST",
        data=urlencode({'fqdn': fqdn, 'value': ip, 'type': 'A'}),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert response.succeeded, response.stderr
    assert response.stdout.strip() in ("200", "201")

    try:
        xml = server.run(f"virsh -c qemu:///system net-dumpxml {NETWORK}").stdout
        assert fqdn in xml
        assert ip in xml
    finally:
        response = curl_request(f"dns/{fqdn}/A", base_url=proxy_base_url, method="DELETE")
        assert response.succeeded, response.stderr
        assert response.stdout.strip() in ("200", "204")

    xml = server.run(f"virsh -c qemu:///system net-dumpxml {NETWORK}").stdout
    assert fqdn not in xml
