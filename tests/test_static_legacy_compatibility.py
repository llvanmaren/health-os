import hashlib
import html
import re
import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from app.main import app, STATIC_DIR

from app.static_compatibility import HistoricalStaticFiles
from tests.current_asset_contract import current_asset_url
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

EXPLORER = ('weight-explorer.js', 'weight-explorer.css')


@pytest.mark.parametrize('name', EXPLORER)
def test_explorer_exact_online_delivery(name):
    isolated = FastAPI()
    isolated.mount('/static', HistoricalStaticFiles(directory=STATIC_DIR))
    client = TestClient(isolated)
    expected = (STATIC_DIR / name).read_bytes()
    digest = hashlib.sha256(expected).hexdigest()
    url = f'/static/{name}?v={SHELL_VERSION}&sha256={digest}'
    response = client.get(url)
    assert response.status_code == 200 and response.content == expected
    assert response.headers['content-length'] == str(len(expected))
    assert response.headers['content-type'].split(';', 1)[0] in ({'text/javascript', 'application/javascript'} if name.endswith('.js') else {'text/css'})
    head = client.head(url)
    assert head.status_code == 200 and head.content == b''
    for header in ('content-length', 'content-type', 'etag', 'last-modified'):
        assert head.headers[header] == response.headers[header]
    for method in (client.get, client.head):
        assert method(url, headers={'If-None-Match': response.headers['etag']}).status_code == 304
        assert method(url, headers={'If-Modified-Since': response.headers['last-modified']}).status_code == 304
        assert method(url, headers={'If-None-Match': '"not-current"'}).status_code == 200
    assert client.get(f'/static/{name}').content == expected
    queries = [
        f'v={SHELL_VERSION}', f'v={SHELL_VERSION}&sha256={"0" * 64}',
        f'v={SHELL_VERSION}&sha256={digest}&sha256={digest}',
        f'v={SHELL_VERSION}&sha256={digest}&extra=x',
        f'v=%31%31%34&sha256={digest}',
        f'v={SHELL_VERSION}&sha256=%{ord(digest[0]):02X}{digest[1:]}',
        f'sha256={digest}&v={SHELL_VERSION}', f'v={SHELL_VERSION}&amp;sha256={digest}',
        f'v={SHELL_VERSION}&sha256={digest}&', f'v={SHELL_VERSION}&sha256=x',
    ]
    for query in queries:
        for method in (client.get, client.head):
            assert method(f'/static/{name}?{query}').status_code == 404, query
    for alias in ('%77' + name[1:], '%2e/' + name, 'x/%2e%2e/' + name):
        assert client.get(f'/static/{alias}?v={SHELL_VERSION}&sha256={digest}').status_code == 404


@pytest.mark.parametrize('name', ('app.js', 'styles.css', *EXPLORER))
def test_current_asset_helper_exact_four_names(name):
    digest = hashlib.sha256((STATIC_DIR / name).read_bytes()).hexdigest()
    url = f'/static/{name}?v={SHELL_VERSION}&sha256={digest}'
    tag, key = ('script', 'src') if name.endswith('.js') else ('link', 'href')
    document = f'<{tag} {key}="{html.escape(url, quote=True)}"></{tag}>'
    assert current_asset_url(document, name) == url
    malformed = [
        '', document + document,
        document.replace(f'{key}=', f'{key}="{html.escape(url, quote=True)}" {key}=', 1),
        document.replace(digest, '0' * 64),
        document.replace(f'v={SHELL_VERSION}', 'v=%31%31%34'),
        document.replace(f'v={SHELL_VERSION}', f'v={SHELL_VERSION}&amp;extra=x'),
        document.replace('/static/', 'https://example.invalid/static/'),
        document.replace(tag, 'link' if tag == 'script' else 'script'),
    ]
    for invalid in malformed:
        with pytest.raises(AssertionError):
            current_asset_url(invalid, name)


@pytest.mark.parametrize('name', ('service-worker.js', 'shared-primitives.js', 'other.css', '../app.js'))
def test_current_asset_helper_rejects_other_names(name):
    with pytest.raises(AssertionError):
        current_asset_url('', name)


OLD = {'app.js': '84dcfa470263f6f0e0d5db718200351559b198f27825bac05c572ef8ec0eb1df', 'styles.css': 'ed70ee862936e87f9aa366bac1169d5909c0a4b4b5ab55e6d78a9099b0109b61'}

# /static/ is gzip-encoded when the client offers it (app/shell_compression.py),
# so a response's Content-Length is the length of whichever representation was
# negotiated. The byte-exact assertions below therefore ask for the entity
# itself, and each one then checks that the compressed representation decodes
# to exactly the same bytes — which is a stronger contract than the single
# representation these tests used to see.
IDENTITY = {'Accept-Encoding': 'identity'}
GZIP = {'Accept-Encoding': 'gzip'}


@pytest.mark.parametrize('name', OLD)
def test_historical_bytes(name):
    client = TestClient(app)
    response = client.get(f'/static/{name}?v=110', headers=IDENTITY)
    assert response.status_code == 200
    assert hashlib.sha256(response.content).hexdigest() == OLD[name]
    assert response.headers['x-content-type-options'] == 'nosniff'
    assert 'content-encoding' not in response.headers
    assert int(response.headers['content-length']) == {'app.js': 629736, 'styles.css': 115771}[name]
    assert client.head(f'/static/{name}?v=110', headers=IDENTITY).headers['content-length'] == response.headers['content-length']
    assert client.get(f'/static/{name}?v=110', headers={**IDENTITY, 'If-None-Match': response.headers['etag']}).status_code == 304
    assert response.headers['content-type'].split(';', 1)[0] in ({'text/javascript', 'application/javascript'} if name.endswith('.js') else {'text/css'})
    compressed = client.get(f'/static/{name}?v=110', headers=GZIP)
    assert compressed.status_code == 200
    assert compressed.headers['content-encoding'] == 'gzip'
    assert compressed.content == response.content
    assert compressed.headers['content-type'] == response.headers['content-type']
    assert compressed.headers['x-content-type-options'] == 'nosniff'

@pytest.mark.parametrize('name', OLD)
def test_current_and_causal_control(name):
    url = html.unescape(re.search(r'/static/'+re.escape(name)+r'\?[^"\s]+', (STATIC_DIR/'index.html').read_text()).group())
    expected = (STATIC_DIR/name).read_bytes()
    client = TestClient(app)
    response = client.get(url, headers=IDENTITY)
    assert response.status_code == 200 and response.content == expected
    assert int(response.headers['content-length']) == len(expected)
    assert hashlib.sha256(expected).hexdigest() in url
    assert client.head(url, headers=IDENTITY).headers['content-length'] == str(len(expected))
    compressed = client.get(url, headers=GZIP)
    assert compressed.status_code == 200 and compressed.content == expected
    assert compressed.headers['content-encoding'] == 'gzip'
    assert compressed.headers['cache-control'] == response.headers['cache-control']
    frozen = FastAPI()
    frozen.mount('/static', StaticFiles(directory=STATIC_DIR))
    old = TestClient(frozen).get(f'/static/{name}?v=110')
    assert old.status_code == 200 and old.content == expected
    assert hashlib.sha256(old.content).hexdigest() != OLD[name]

@pytest.mark.parametrize('name', OLD)
@pytest.mark.parametrize('query', ['v=110&v=110', 'v=110&extra=x', 'v=%31%31%30', 'v=110&', 'v=110;sha256=x', 'v=110&amp;sha256=x', 'v=110&sha256=x', f'v={SHELL_VERSION}', 'V=110'])
def test_ambiguous_queries(name, query):
    assert TestClient(app).get(f'/static/{name}?{query}').status_code == 404

@pytest.mark.parametrize('path', ['%61pp.js', '%2e/app.js', 'x/%2e%2e/app.js', '../app/main.py', '../legacy_static/v110/app.js'])
def test_path_alias_and_archive_denied(path):
    assert TestClient(app).get(f'/static/{path}?v=110').status_code == 404

def test_other_shell_assets():
    worker = (STATIC_DIR/'service-worker.js').read_text()
    urls = re.findall(r"  '([^']+)'", worker.split('];', 1)[0])
    assert len(urls) == 13  # S51 adds theme.js
    client = TestClient(app)
    for url in urls:
        if url == '/' or url.split('?')[0] in ['/static/app.js', '/static/styles.css']:
            continue
        response = client.get(url)
        assert response.status_code == 200
        assert response.content == (STATIC_DIR/url.split('/static/', 1)[1].split('?')[0]).read_bytes()
    assert client.get('/static/service-worker.js').content == (STATIC_DIR/'service-worker.js').read_bytes()
    for font in STATIC_DIR.rglob('*.woff2'):
        assert client.get('/static/'+str(font.relative_to(STATIC_DIR))).content == font.read_bytes()
