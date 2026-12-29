import subprocess

import pytest
import yaml

PROXY_FLAVORS = {'foreman-proxy-content', 'capsule'}

KEYTAB = '/root/dns.keytab'
KRB5_CONF = '/root/krb5-dns.conf'
DROPIN_DIR = '/etc/containers/systemd/foreman-proxy.container.d'
KRB5_DROPIN = f'{DROPIN_DIR}/dns-nsupdate-gss-krb5.conf'
KEYTAB_SECRET = 'foreman-proxy-dns-nsupdate-gss-keytab'
KRB5_SECRET = 'foreman-proxy-dns-nsupdate-gss-krb5-conf'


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


def _secret_updated_at(server, name):
    return server.check_output(f"podman secret inspect --format '{{{{.UpdatedAt}}}}' {name}")


def _proxy_started_at(server):
    return server.check_output("systemctl show foreman-proxy --property=ActiveEnterTimestamp --value")


@pytest.fixture(scope="module")
def gss_args(server_fqdn):
    return [
        '--add-feature', 'dns',
        '--dns-provider', 'nsupdate_gss',
        '--dns-server', '127.0.0.1',
        '--dns-tsig-keytab', KEYTAB,
        '--dns-tsig-principal', f'foremanproxy/{server_fqdn}@EXAMPLE.TEST',
        '--dns-tsig-krb5-conf', KRB5_CONF,
    ]


@pytest.fixture(scope="module", autouse=True)
def deploy_gss(server, flavor, obsah_parameters_file, gss_args):
    # Only usable after `./forge bind --gss`, which creates the KDC and the keytab.
    if not server.file(KEYTAB).exists or not server.run('systemctl is-active krb5kdc').succeeded:
        pytest.skip('forge bind --gss was not run on the server')

    command = 'deploy-proxy' if flavor in PROXY_FLAVORS else 'deploy'
    with open(obsah_parameters_file) as f:
        original_parameters = f.read()

    try:
        _foremanctl(command, *gss_args)
        state = {
            'keytab_updated_at': _secret_updated_at(server, KEYTAB_SECRET),
            'proxy_started_at': _proxy_started_at(server),
        }
        # A second identical deployment must change nothing (binary keytab idempotency).
        _foremanctl(command, *gss_args)
        state['keytab_updated_at_after'] = _secret_updated_at(server, KEYTAB_SECRET)
        state['proxy_started_at_after'] = _proxy_started_at(server)
        yield state
    finally:
        # Put back the persisted parameters from before this module and redeploy, so the
        # GSS-TSIG provider, keytab and features do not leak into later tests.
        with open(obsah_parameters_file, 'w') as f:
            f.write(original_parameters)
        _foremanctl(command)

    # Only reached when the deployments above worked. If gss was already the deployed provider
    # before this module, restoring the parameters legitimately keeps the credentials.
    if (yaml.safe_load(original_parameters) or {}).get('foreman_proxy_dns_provider') == 'nsupdate_gss':
        return
    assert not server.file(KRB5_DROPIN).exists, 'GSS-TSIG mount drop-in was not removed after restoring the parameters'
    secrets = server.check_output("podman secret ls --format '{{.Name}}'").splitlines()
    assert KEYTAB_SECRET not in secrets, 'GSS-TSIG keytab secret was not removed'
    assert KRB5_SECRET not in secrets, 'GSS-TSIG krb5 secret was not removed'


def test_dns_settings_use_gss_provider(server):
    settings = _read_secret(server, 'foreman-proxy-dns-yml')

    assert settings.get(':enabled') is True
    assert settings.get(':use_provider') == 'dns_nsupdate_gss'


def test_dns_nsupdate_gss_settings(server, server_fqdn):
    settings = _read_secret(server, 'foreman-proxy-dns_nsupdate_gss-yml')

    assert settings.get(':enabled') is True
    assert settings.get(':dns_server') == '127.0.0.1'
    assert settings.get(':dns_tsig_keytab') == '/etc/foreman-proxy/dns.keytab'
    assert settings.get(':dns_tsig_principal') == f'foremanproxy/{server_fqdn}@EXAMPLE.TEST'

    assert _read_secret(server, 'foreman-proxy-dns_nsupdate-yml').get(':enabled') is False


def test_smart_proxy_runs_gss_provider(proxy_v2_features):
    assert 'dns' in proxy_v2_features
    assert proxy_v2_features['dns'].get('state') == 'running'
    assert proxy_v2_features['dns'].get('settings', {}).get('use_provider') == 'dns_nsupdate_gss'


def test_redeploy_is_idempotent(deploy_gss):
    assert deploy_gss['keytab_updated_at_after'] == deploy_gss['keytab_updated_at']
    assert deploy_gss['proxy_started_at_after'] == deploy_gss['proxy_started_at']


def test_keytab_in_container(server):
    cmd = server.run("podman exec foreman-proxy stat -c '%u %a' /etc/foreman-proxy/dns.keytab")
    assert cmd.succeeded
    assert cmd.stdout.strip() == '991 400'

    in_container = server.check_output("podman exec foreman-proxy sha256sum /etc/foreman-proxy/dns.keytab").split()[0]
    on_host = server.check_output(f"sha256sum {KEYTAB}").split()[0]
    assert in_container == on_host


def test_krb5_configuration_in_container(server):
    dropin = server.file(KRB5_DROPIN)
    assert dropin.exists
    assert 'Environment=KRB5CCNAME=FILE:/tmp/krb5cc_foreman_proxy' in dropin.content_string

    in_container = server.check_output("podman exec foreman-proxy cat /etc/krb5.conf.d/foreman-proxy-dns-gss.conf")
    assert in_container == server.file(KRB5_CONF).content_string.rstrip('\n')


@pytest.mark.parametrize('name,value,record_type,query,expected', [
    ('gss-test.example.test', '192.0.2.51', 'A', 'gss-test.example.test', '192.0.2.51'),
    ('gss-test.example.test', '51.2.0.192.in-addr.arpa', 'PTR', '51.2.0.192.in-addr.arpa', 'gss-test.example.test.'),
])
def test_dns_update_with_gss_tsig(server, certificates, server_fqdn, name, value, record_type, query, expected):
    # The Smart Proxy answers 200 even when GSS negotiation fails, so verify with dig, not the HTTP status.
    def dns_cmd(curl_opts, extra_url=""):
        return server.run(
            f"curl --cacert {certificates['server_ca_certificate']} "
            f"--cert {certificates['client_certificate']} "
            f"--key {certificates['client_key']} "
            f"--output /dev/null --write-out '%{{http_code}}' "
            f"{curl_opts} "
            f"https://{server_fqdn}:8443/dns/{extra_url}"
        )

    create_cmd = dns_cmd(f"--data 'fqdn={name}&value={value}&type={record_type}'")
    assert create_cmd.succeeded
    assert create_cmd.stdout == '200'

    verify_cmd = server.run(f"dig +short {query} {record_type} @127.0.0.1")
    assert verify_cmd.succeeded
    assert verify_cmd.stdout.strip() == expected

    if record_type == 'A':
        ccache = server.run("podman exec foreman-proxy test -s /tmp/krb5cc_foreman_proxy")
        assert ccache.succeeded, 'Kerberos ticket cache was not written to KRB5CCNAME'

    delete_cmd = dns_cmd("-X DELETE", f"{query}/{record_type}")
    assert delete_cmd.succeeded
    assert delete_cmd.stdout == '200'

    verify_cmd = server.run(f"dig +short {query} {record_type} @127.0.0.1")
    assert verify_cmd.succeeded
    assert verify_cmd.stdout.strip() == ""
