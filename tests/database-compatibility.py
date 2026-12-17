"""Exercise the real selector's host-local and stdin credential verification and Tier-0 preflight."""
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from runtime_checkout import product_source

spec = importlib.util.spec_from_file_location("substrate_sync", product_source("database-sync.py"))
selector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(selector)


class SubstrateCompatibility(unittest.TestCase):
    def exercise_stdin_refresh(self, *, prior=False, application_failure=False, activation_failure=False, select=False):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            substrate = dict(database_host='substrate', database='substrate_db', role='reader', port=5432, password='a' * 64)
            application = dict(database_host='127.0.0.1', database='application', role='runtime', port=5432, password='b' * 64)
            payload = json.dumps({'substrate': substrate, 'application': application})
            expected = 'substrate:5432:substrate_db:reader:' + substrate['password'] + '\n127.0.0.1:5432:application:runtime:' + application['password'] + '\n'
            pgpass = root / '.pgpass'
            original = expected if prior else 'previous:5432:application:runtime:old\n'
            pgpass.write_text(original)
            pgpass.chmod(0o600)
            activations = []
            calls = []

            def run(arguments, **kwargs):
                calls.append(arguments)
                if not (select and len(calls) > 3):
                    self.assertEqual(pgpass.read_text(), original, 'Credential publication occurred before all authentication checks')
                if "text" in arguments:
                    return subprocess.CompletedProcess(arguments, 0, 'tier 0   ' + 'ac' * 32 + '\n', '')
                role = arguments[arguments.index('-U') + 1]
                failed = application_failure and role == 'runtime'
                return subprocess.CompletedProcess(arguments, int(failed), role + ('|' + 'ac' * 32 if role == 'reader' else '') + '\n', '')

            def activate(*args):
                activations.append(pgpass.read_text())
                if activation_failure and len(activations) == 1:
                    raise RuntimeError('new credential activation failed')

            argv = ['database-sync', '--host', 'consumer', '--user', 'runtime',
                    '--prefix', str(root), '--machine-file', str(root / 'machine.env'), '--lock', str(root / 'lock'),
                    '--credential-stdin', '--verify-application',
                    '--restart-on-change', '--verification-base', 'https://api.invalid']
            account = SimpleNamespace(pw_dir=str(root), pw_uid=os.getuid(), pw_gid=os.getgid())
            if select:
                argv += ['--select', '--root-certificate', str(root / 'ca.pem')]
                (root / 'ca.pem').touch()
                (root / 'app/cli').mkdir(parents=True)
                engine = root / 'app/cli/laplace'
                engine.touch(mode=0o755)
                (root / 'tier0.bin').touch()
                api = root / 'app/laplace-api.env'
                api.write_text(f'LAPLACE_TIER0={root}/tier0.bin\nLAPLACE_DB=Host=old;Maximum Pool Size=3\n')
                (root / 'machine.env').write_text('UNRELATED=preserve\n')
            with patch.object(sys, 'argv', argv), patch.object(selector.pwd, 'getpwnam', return_value=account), \
                    patch.object(selector.subprocess, 'run', side_effect=run), patch.object(selector, 'activate', side_effect=activate), \
                    patch.object(sys, 'stdin', io.StringIO(payload)), patch.object(sys, 'stdout', io.StringIO()):
                if application_failure:
                    with self.assertRaisesRegex(ValueError, 'not published'):
                        selector.main()
                elif activation_failure:
                    with self.assertRaisesRegex(RuntimeError, 'activation failed'):
                        selector.main()
                else:
                    selector.main()
                    if select:
                        files = [api, pgpass, root / 'machine.env']
                        before = [f.stat().st_ino for f in files]
                        with patch.object(sys, 'stdin', io.StringIO(payload)):
                            selector.main()
                        self.assertEqual(before, [f.stat().st_ino for f in files])
                        self.assertIn('SSL Mode=VerifyFull;Root Certificate=', api.read_text())
                        self.assertIn('Maximum Pool Size=3', api.read_text())
                        self.assertIn('sslmode=verify-full', files[2].read_text())
                        self.assertIn('LAPLACE_DATABASE_RUNTIME_DB=', files[2].read_text())
                        self.assertIn('UNRELATED=preserve', files[2].read_text())
            self.assertEqual(pgpass.stat().st_mode & 0o777, 0o600)
            if application_failure:
                self.assertEqual(pgpass.read_text(), original)
                self.assertEqual(activations, [])
            elif activation_failure:
                self.assertEqual(pgpass.read_text(), original)
                self.assertEqual(activations, [original + expected, original])
            else:
                self.assertEqual(pgpass.read_text(), expected if prior else original + expected)
                self.assertEqual(len(activations), 0 if prior else 1)

    def test_host_local_verification_checks_machine_pgpass_and_fingerprint(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'app/cli').mkdir(parents=True)
            (root / 'app/cli/laplace').touch(mode=0o755)
            (root / 'tier0.bin').touch()
            sub_pw = 'a' * 64
            app_pw = 'b' * 64
            pgpass = root / '.pgpass'
            pgpass.write_text(f'substrate:5432:substrate_db:reader:{sub_pw}\n127.0.0.1:5432:application:runtime:{app_pw}\n')
            pgpass.chmod(0o600)
            (root / 'machine.env').write_text(
                'LAPLACE_PGHOST=substrate\nLAPLACE_PGPORT=5432\nLAPLACE_DBNAME=substrate_db\nLAPLACE_DATABASE_ROLE=reader\n'
                'LAPLACE_APP_RUNTIME_DB="Host=127.0.0.1;Port=5432;Database=application;Username=runtime;SSL Mode=Require"\n'
            )
            (root / 'app/laplace-api.env').write_text(
                f'LAPLACE_TIER0={root}/tier0.bin\n'
                'LAPLACE_DB="Host=substrate;Port=5432;Database=substrate_db;Username=reader;SSL Mode=Require"\n'
                'LAPLACE_APP_DB="Host=127.0.0.1;Port=5432;Database=application;Username=runtime;SSL Mode=Require"\n'
            )
            account = SimpleNamespace(pw_dir=str(root), pw_uid=os.getuid(), pw_gid=os.getgid())
            argv = ['database-sync', '--host', 'consumer', '--user', 'runtime',
                    '--prefix', str(root), '--machine-file', str(root / 'machine.env'),
                    '--lock', str(root / 'lock'), '--verify-application']

            def run(arguments, **kwargs):
                if 'text' in arguments:
                    return subprocess.CompletedProcess(arguments, 0, 'tier 0   ' + 'ac' * 32 + '\n', '')
                role = arguments[arguments.index('-U') + 1]
                expected_pw = sub_pw if role == 'reader' else app_pw
                self.assertEqual(kwargs['env']['PGPASSWORD'], expected_pw)
                self.assertNotIn('PGPASSFILE', kwargs['env'])
                return subprocess.CompletedProcess(arguments, 0, role + ('|' + 'ac' * 32 if role == 'reader' else '') + '\n', '')

            out = io.StringIO()
            with patch.object(sys, 'argv', argv), patch.object(selector.pwd, 'getpwnam', return_value=account), \
                    patch.object(selector.subprocess, 'run', side_effect=run), patch.object(sys, 'stdout', out):
                selector.main()
            receipt = json.loads(out.getvalue())
            self.assertEqual(receipt['credential_source'], 'host-local')
            self.assertTrue(receipt['authenticated'])
            self.assertTrue(receipt['application_credential'])
            self.assertEqual(receipt['native_receipt'], 'ac' * 32)

            # Insecure .pgpass permissions must be refused before any DB call.
            pgpass.chmod(0o644)
            with patch.object(sys, 'argv', argv), patch.object(selector.pwd, 'getpwnam', return_value=account), \
                    patch.object(selector.subprocess, 'run', side_effect=AssertionError('should not execute psql')):
                with self.assertRaisesRegex(ValueError, 'private'):
                    selector.main()
            pgpass.chmod(0o600)

            # Conflicting API declaration must be refused before DB call.
            (root / 'app/laplace-api.env').write_text(
                f'LAPLACE_TIER0={root}/tier0.bin\n'
                'LAPLACE_DB="Host=other;Port=5432;Database=substrate_db;Username=reader;SSL Mode=Require"\n'
            )
            with patch.object(sys, 'argv', argv), patch.object(selector.pwd, 'getpwnam', return_value=account), \
                    patch.object(selector.subprocess, 'run', side_effect=AssertionError('should not execute psql')):
                with self.assertRaisesRegex(ValueError, 'differs from machine declaration'):
                    selector.main()

    def test_both_logins_authenticate_before_credentials_are_published(self):
        self.exercise_stdin_refresh()

    def test_application_authentication_failure_preserves_previous_credentials(self):
        self.exercise_stdin_refresh(application_failure=True)

    def test_unchanged_credentials_do_not_restart_the_api(self):
        self.exercise_stdin_refresh(prior=True)

    def test_selection_preserves_certificate_and_pool_and_converges(self):
        self.exercise_stdin_refresh(select=True)

    def test_failed_refresh_restores_credentials_before_recovering_service(self):
        self.exercise_stdin_refresh(activation_failure=True)

    def test_failed_activation_restores_all_configuration_before_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / name for name in ('machine.env', 'api.env', 'pgpass')]
            for path in paths[:2]:
                path.write_text('ORIGINAL=value\n')
                path.chmod(0o600)
            observed = []
            def recover():
                observed.append([p.read_text() if p.exists() else None for p in paths])
            with self.assertRaisesRegex(RuntimeError, 'activation failed'):
                with selector.configuration_transaction(paths, recover):
                    for path in paths:
                        path.write_text('CANDIDATE=value\n')
                    raise RuntimeError('activation failed')
            self.assertEqual(observed, [['ORIGINAL=value\n', 'ORIGINAL=value\n', None]])
            for path in paths[:2]:
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_successful_activation_keeps_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'machine.env'
            path.write_text('before')
            with selector.configuration_transaction([path], lambda: self.fail('unexpected recovery')):
                path.write_text('after')
            self.assertEqual(path.read_text(), 'after')

    def test_selection_uses_identity_not_substrate_freshness(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "app").mkdir()
            (root / "bin").mkdir()
            (root / "bin/laplace").touch(mode=0o755)
            artifact = root / "tier zero.bin"
            receipt = bytes(range(32)).hex()
            artifact.write_bytes(b"opaque native artifact")
            config = root / "app/laplace-api.env"
            with patch.object(selector.subprocess, 'run') as probe:
                probe.return_value = subprocess.CompletedProcess([], 0, f"tier 0     {receipt}\n", "")
                config.write_text(f'LAPLACE_PERFCACHE_BIN={artifact}\n')
                with self.assertRaisesRegex(ValueError, 'must declare'):
                    selector.validate_substrate_receipt(root, receipt)
                for value in (str(artifact), '"' + str(artifact) + '"'):
                    config.write_text("LAPLACE_TIER0=" + value + "\n")
                    before = config.read_bytes(), artifact.read_bytes()
                    self.assertEqual(selector.validate_substrate_receipt(root, receipt), receipt)
                    self.assertEqual(probe.call_args.args[0], [str(root / 'bin/laplace'), 'text', 'a'])
                    self.assertEqual(probe.call_args.kwargs['env']['LAPLACE_TIER0'], str(artifact))
                    with self.assertRaisesRegex(ValueError, "incompatible"):
                        selector.validate_substrate_receipt(root, "ff" * 32)
                    self.assertEqual(before, (config.read_bytes(), artifact.read_bytes()))
                for extra, reason in [('LAPLACE_TIER0', 'Duplicate'), ('LAPLACE_PERFCACHE_BIN', 'Conflicting')]:
                    config.write_text(f'LAPLACE_TIER0={artifact}\n{extra}={root}/app/laplace-api.env\n')
                    with self.assertRaisesRegex(ValueError, reason):
                        selector.validate_substrate_receipt(root, receipt)
                config.write_text(f'LAPLACE_TIER0={artifact}\n')
                for bad in (receipt[:32], '0' * 64, 'nonhex'):
                    with self.assertRaisesRegex(ValueError, 'invalid Tier-0 fingerprint'):
                        selector.validate_substrate_receipt(root, bad)
                for code, output in [(1, f'tier 0     {receipt}\n'), (0, ''), (0, f'tier 0     {receipt}\n' * 2)]:
                    probe.return_value = subprocess.CompletedProcess([], code, output, "")
                    with self.assertRaisesRegex(ValueError, 'failed to fingerprint'):
                        selector.validate_substrate_receipt(root, receipt)

    def test_activate_writes_state_file_into_isolated_users_log_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prefix = root / "opt"
            (prefix / "app/logs").mkdir(parents=True)
            private_home = root / "api-state"
            private_logs = private_home / "logs"
            private_logs.mkdir(parents=True)
            account = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid(), pw_dir=str(private_home))
            calls = []

            def run(arguments, **kwargs):
                calls.append(arguments)
                return subprocess.CompletedProcess(arguments, 0, "", "")

            with patch.object(selector.pwd, "getpwnam", return_value=account), \
                    patch.object(selector.subprocess, "run", side_effect=run):
                selector.activate("laplace-api", prefix, "http://127.0.0.1:5187")
            verify_cmd = calls[1]
            self.assertEqual(verify_cmd[verify_cmd.index("--state-file") + 1],
                             str(private_logs / "substrate-selection-verification.json"))


if __name__ == "__main__":
    unittest.main()
