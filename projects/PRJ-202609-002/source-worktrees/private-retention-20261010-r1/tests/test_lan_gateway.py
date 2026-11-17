import pytest
from deploy.gateway import render

def test_gateway_is_private_tls_and_loopback_only():
    text = render('192.168.1.10', 8443, 8444, 8872, 8873, 'D:/CodexRuntime/function-agents-integration/lan-x/state/tls')
    assert 'admin off' in text and 'tls internal' in text and 'skip_install_trust' in text
    assert 'bind 192.168.1.10' in text and '127.0.0.1:8872' in text and '127.0.0.1:8873' in text
    assert 'protocols h1 h2' in text and 'max_size 16MB' in text and 'auto_https disable_redirects' in text
    assert 'origin not allowed' in text and 'origin required for write' in text
    assert 'strict_sni_host on' not in text  # IP literals do not send a DNS SNI.

@pytest.mark.parametrize('address', ['127.0.0.1', '169.254.1.1', '0.0.0.0', '8.8.8.8'])
def test_only_rfc1918_ingress(address):
    with pytest.raises(ValueError):
        render(address, 8443, 8444, 8872, 8873, 'D:/CodexRuntime/function-agents-integration/tls')

@pytest.mark.parametrize('args', [('8.8.8.8',8443,8444,8872,8873,'D:/x/y'), ('192.168.1.10',80,8444,8872,8873,'D:/x/y'), ('192.168.1.10',8443,8444,8872,8873,'\\\\server\\share')])
def test_gateway_rejects_public_privileged_or_unc(args):
    with pytest.raises(ValueError): render(*args)
