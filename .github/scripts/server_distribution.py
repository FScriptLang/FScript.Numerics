"""Acquire the pinned public LSP distribution for Numerics integration tests."""
from pathlib import Path, PurePosixPath
import hashlib
import io
import json
import re
import shutil
import stat
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

REPOSITORY = 'FScriptLang/LanguageServer'
REQUIRED = ('FScript.LanguageServer.dll', 'FScript.CSharpInterop.dll', 'FScript.Language.dll',
            'FScript.Runtime.dll', 'FScript.Extensibility.dll',
            'FScript.LanguageServer.deps.json', 'FScript.LanguageServer.runtimeconfig.json', 'server.json')


def read_url(url):
    request = urllib.request.Request(url, headers={'User-Agent': 'FScript-Numerics-Integration'})
    with urllib.request.urlopen(request, timeout=120) as response:
        data = response.read(128 * 1024 * 1024 + 1)
    if len(data) > 128 * 1024 * 1024:
        raise ValueError('Server download exceeds size limit')
    return data


def validate_metadata(metadata, version, engine):
    if (metadata.get('schemaVersion') != 2 or metadata.get('repository') != REPOSITORY
            or metadata.get('version') != version or metadata.get('fscriptVersion') != engine
            or not re.fullmatch(r'[a-f0-9]{40}', metadata.get('revision', ''))
            or not re.fullmatch(r'\d+\.\d+', metadata.get('runtime', ''))):
        raise ValueError('Server metadata does not match the pinned LSP/engine')


def validate_directory(directory, version, engine, sdk):
    for name in REQUIRED:
        if not (directory / name).is_file():
            raise ValueError(f'Missing server file: {name}')
    metadata = json.loads((directory / 'server.json').read_text())
    validate_metadata(metadata, version, engine)
    runtime = json.loads((directory / 'FScript.LanguageServer.runtimeconfig.json').read_text())
    if runtime['runtimeOptions']['tfm'] != 'net' + metadata['runtime']:
        raise ValueError('Server runtime does not match its metadata')
    libraries = json.loads((directory / 'FScript.LanguageServer.deps.json').read_text())['libraries']
    for package, expected in [('Language', engine), ('Runtime', engine), ('Extensibility', sdk)]:
        matches = [key for key in libraries if key.startswith(f'MagnusOpera.FScript.{package}/')]
        if matches != [f'MagnusOpera.FScript.{package}/{expected}']:
            raise ValueError(f'Server {package} dependency does not match the integration baseline')
    return metadata


def acquire_server(root, download=read_url):
    config = json.loads((root / '.config/language-server.json').read_text())
    version = config.get('version', '')
    if config.get('repository') != REPOSITORY or not re.fullmatch(r'(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)', version):
        raise ValueError('Invalid pinned language-server configuration')
    packages = {item.attrib['Include']: item.attrib['Version']
                for item in ET.parse(root / 'Directory.Packages.props').findall('.//PackageVersion')}
    engine = packages['MagnusOpera.FScript.Runtime']
    sdk = packages['MagnusOpera.FScript.Extensibility']
    directory = root / '.out/language-server' / REPOSITORY / version
    try:
        validate_directory(directory, version, engine, sdk)
        return directory
    except (OSError, ValueError, KeyError):
        pass

    base = f'https://github.com/{REPOSITORY}/releases/download/v{version}'
    manifest = json.loads(download(f'{base}/fscript-lsp-{version}.json'))
    validate_metadata(manifest, version, engine)
    name = f'fscript-lsp-{version}-dotnet.zip'
    archive = manifest.get('archive', {})
    if archive.get('name') != name or not re.fullmatch(r'[a-f0-9]{64}', archive.get('sha256', '')):
        raise ValueError('Invalid server archive metadata')
    data = download(f'{base}/{name}')
    if hashlib.sha256(data).hexdigest() != archive['sha256']:
        raise ValueError('Server archive checksum mismatch')
    directory.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='.install-', dir=directory.parent))
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            names = set()
            expanded = 0
            for entry in package.infolist():
                path = PurePosixPath(entry.filename)
                mode = stat.S_IFMT(entry.external_attr >> 16)
                key = str(path).rstrip('/').casefold()
                expanded += entry.file_size
                if (path.is_absolute() or '..' in path.parts or '\\' in entry.filename
                        or ':' in entry.filename or key in names
                        or mode not in (0, stat.S_IFREG, stat.S_IFDIR)
                        or expanded > 512 * 1024 * 1024 or len(names) >= 10000):
                    raise ValueError('Unsafe server archive entry')
                names.add(key)
                package.extract(entry, staging)
        metadata = validate_directory(staging, version, engine, sdk)
        if any(metadata[key] != manifest[key] for key in ('schemaVersion', 'repository', 'version', 'fscriptVersion', 'runtime', 'revision')):
            raise ValueError('Embedded server provenance does not match the release manifest')
        # Replace only an invalid cache after the complete downloaded distribution passes validation.
        if directory.exists():
            shutil.rmtree(directory)
        staging.rename(directory)
        return directory
    finally:
        if staging.exists():
            shutil.rmtree(staging)
