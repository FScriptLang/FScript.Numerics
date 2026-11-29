import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from server_distribution import acquire_server, REQUIRED, REPOSITORY


class ServerDistributionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / '.config').mkdir()
        (self.root / '.config/language-server.json').write_text(json.dumps({'repository': REPOSITORY, 'version': '0.1.0'}))
        (self.root / 'Directory.Packages.props').write_text('''<Project><ItemGroup>
          <PackageVersion Include="MagnusOpera.FScript.Runtime" Version="0.96.1"/>
          <PackageVersion Include="MagnusOpera.FScript.Extensibility" Version="3.0.0"/>
        </ItemGroup></Project>''')
        self.metadata = dict(schemaVersion=2, repository=REPOSITORY, version='0.1.0',
                             fscriptVersion='0.96.1', runtime='11.0', revision='a' * 40)

    def archive(self, changes=None):
        files = dict.fromkeys(REQUIRED, b'assembly')
        files['server.json'] = json.dumps(self.metadata).encode()
        files['FScript.LanguageServer.runtimeconfig.json'] = b'{"runtimeOptions":{"tfm":"net11.0"}}'
        files['FScript.LanguageServer.deps.json'] = json.dumps({'libraries': {
            'MagnusOpera.FScript.Language/0.96.1': {}, 'MagnusOpera.FScript.Runtime/0.96.1': {},
            'MagnusOpera.FScript.Extensibility/3.0.0': {}}}).encode()
        files['cs/messages.resources.dll'] = b'satellite'
        files.update(changes or {})
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w') as archive:
            for name, contents in files.items():
                archive.writestr(name, contents)
        return output.getvalue()

    def downloader(self, data=None, metadata=None, checksum=None):
        data = data if data is not None else self.archive()
        manifest = dict(self.metadata if metadata is None else metadata)
        manifest['archive'] = {'name': 'fscript-lsp-0.1.0-dotnet.zip',
                               'sha256': checksum or hashlib.sha256(data).hexdigest()}
        def download(url):
            self.assertTrue(url.startswith(f'https://github.com/{REPOSITORY}/releases/download/v0.1.0/'))
            return json.dumps(manifest).encode() if url.endswith('.json') else data
        return download

    def test_verified_independent_release_preserves_resources_and_reuses_cache_offline(self):
        directory = acquire_server(self.root, self.downloader())
        self.assertEqual((directory / 'cs/messages.resources.dll').read_bytes(), b'satellite')
        self.assertEqual(acquire_server(self.root, lambda _: self.fail('Healthy cache must work offline')), directory)

    def test_checksum_and_engine_mismatch_do_not_install_a_server(self):
        for download in [self.downloader(checksum='0' * 64),
                         self.downloader(metadata={**self.metadata, 'fscriptVersion': '0.94.3'})]:
            with self.assertRaises(ValueError):
                acquire_server(self.root, download)
        self.assertFalse(list((self.root / '.out').glob('**/FScript.LanguageServer.dll')))

    def test_rejects_traversal_duplicates_and_wrong_sdk_dependencies(self):
        wrong_sdk = json.dumps({'libraries': {'MagnusOpera.FScript.Language/0.96.1': {},
            'MagnusOpera.FScript.Runtime/0.96.1': {}, 'MagnusOpera.FScript.Extensibility/2.0.0': {}}}).encode()
        for changes in [{'../escaped': b'bad'}, {'FScript.Runtime.DLL': b'duplicate'},
                        {'FScript.LanguageServer.deps.json': wrong_sdk}]:
            with self.assertRaises(ValueError):
                acquire_server(self.root, self.downloader(self.archive(changes)))
        self.assertFalse((self.root / 'escaped').exists())

    def test_embedded_provenance_must_match_the_external_manifest(self):
        embedded = json.dumps({**self.metadata, 'revision': 'b' * 40}).encode()
        with self.assertRaisesRegex(ValueError, 'provenance'):
            acquire_server(self.root, self.downloader(self.archive({'server.json': embedded})))


if __name__ == '__main__':
    unittest.main()
