#!/usr/bin/env python3
"""Exercise actual POSIX collection with private output trees and real locks."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('storage', Path(__file__).resolve().parents[1] / 'installation/storage.py')
storage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(storage)


@unittest.skipIf(os.name == 'nt', 'POSIX filesystem and flock contract')
class Storage(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='laplace-storage-')
        self.root = Path(self.temporary.name)
        self.work, self.build, self.source = [self.root / part for part in ('work', 'build', 'source')]
        self.site = self.work / 'mono-site'
        self.prefix = self.root / 'runtime'
        self.config = dict(prefix=str(self.prefix))
        self.environment = patch.dict(os.environ, {'GITHUB_WORKSPACE': str(self.source / 'Laplace'), 'LAPLACE_HOST_LOCK_WAIT_SECONDS': '0'})
        self.environment.start()
        for path in (self.site, self.build, self.source, self.prefix / 'releases'):
            path.mkdir(parents=True)
        self.active, self.held, self.rollback, self.old = [self.release(letter, time) for letter, time in zip('abcd', (4, 3, 2, 1))]
        (self.prefix / 'current').symlink_to(self.active)

    def tearDown(self):
        self.temporary.cleanup()
        self.environment.stop()

    def release(self, letter, time):
        path = self.prefix / 'releases' / (letter * 64)
        path.mkdir()
        (path / 'package.json').write_text(json.dumps({'schema': 'laplace.modular-package/v1', 'files': {'test': 'hash'}}))
        (path / 'test').write_text('payload')
        os.utime(path, (time, time))
        return path

    def plan(self, **kwargs):
        return storage.plan(self.work, self.build, self.source, self.site, self.config,
                            references={self.held / 'test'}, **kwargs)

    def test_liveness_rollback_real_collection_and_idempotence(self):
        state = storage.collect(self.plan())
        self.assertEqual(state['removed'], [str(self.old)])
        for path in (self.active, self.held, self.rollback):
            self.assertTrue(path.exists())
        self.assertEqual(storage.collect(self.plan())['removed'], [])

    def test_unknown_visibility_retains_native_releases(self):
        self.assertFalse(any(entry['retire'] for entry in self.plan(unknown=True)['entries']))

    def test_process_snapshot_exit_races_and_unobservable_live_processes(self):
        proc = self.root / 'proc'
        target = self.active / 'test'
        for pid in ('100', '200'):
            process = proc / pid
            process.mkdir(parents=True)
            (process / 'comm').write_text('lpm')
            (process / 'exe').symlink_to(target)
            (process / 'cmdline').write_bytes(os.fsencode(target) + b'\0')
        original = Path.read_bytes
        for failure in (FileNotFoundError, ProcessLookupError, PermissionError):
            with self.subTest(failure=failure):
                def read(path):
                    if path == proc / '100/cmdline':
                        raise failure('process snapshot boundary')
                    return original(path)
                opaque = []
                with patch.object(Path, 'read_bytes', read):
                    references, unknown = storage.process_references(self.prefix, opaque, proc)
                self.assertIn(target, references, 'The live consumer must remain protected')
                self.assertEqual(unknown, failure is PermissionError)
                self.assertEqual([entry['pid'] for entry in opaque], [100] if unknown else [])
        # Only process disappearance is ignorable; actual I/O failures still fail collection.
        with patch.object(Path, 'read_bytes', side_effect=OSError('I/O failure')):
            with self.assertRaisesRegex(OSError, 'I/O failure'):
                storage.process_references(self.prefix, proc=proc)

    def test_native_resources_share_immutable_blobs_and_orphans_follow_release_retirement(self):
        import hashlib
        import fcntl
        store = self.prefix / 'assets'
        def blob(payload):
            identity = hashlib.sha256(payload).hexdigest()
            path = store / 'blobs' / identity[:2] / identity
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
            return path
        shared, expired = blob(b'shared grammar'), blob(b'expired cache')
        os.link(shared, self.active / 'grammar.so')
        os.link(shared, self.old / 'grammar.so')
        os.link(expired, self.old / 'highway.bin')
        # Adding the payload changes directory mtime; this remains the oldest release.
        os.utime(self.old, (1, 1))
        with (store / '.build.lock').open('a+b') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            storage.collect(self.plan())
            self.assertTrue(expired.exists(), 'A publisher lost its unlinked blob')
        state = storage.collect(self.plan())
        self.assertFalse(expired.exists())
        self.assertIn(str(expired), state['removed'])
        self.assertTrue(os.path.samefile(shared, self.active / 'grammar.so'))
        self.assertEqual(storage.collect(self.plan())['removed'], [])

    def leased_releases(self):
        for path in (self.active, self.held, self.rollback, self.old):
            times = path.stat()
            receipt = json.loads((path / 'package.json').read_text())
            receipt.update(runtime_lease='flock-v1')
            receipt['files']['.runtime-lease'] = 'empty-file'
            (path / 'package.json').write_text(json.dumps(receipt))
            (path / '.runtime-lease').touch()
            os.utime(path, ns=(times.st_atime_ns, times.st_mtime_ns))

    def test_runtime_lease_protects_a_client_started_after_the_audit(self):
        import fcntl
        self.leased_releases()
        state = self.plan(unknown=True)
        with (self.old / '.runtime-lease').open() as lease:
            fcntl.flock(lease, fcntl.LOCK_SH)
            self.assertEqual(storage.collect(state)['removed'], [])
            self.assertTrue(self.old.exists())
            self.assertIn('live_runtime_lease', next(e for e in state['entries'] if e['path'] == str(self.old))['reasons'])
        self.assertEqual(storage.collect(self.plan(unknown=True))['removed'], [str(self.old)])

    def test_runtime_lease_does_not_hide_unobservable_database_cache_references(self):
        self.leased_releases()
        self.assertFalse(any(e['retire'] for e in self.plan(unknown=True, cache_unknown=True)['entries']))

    def test_explicit_replacement_retires_legacy_releases_but_preserves_selected_and_known_references(self):
        state = self.plan(unknown=True, replace_unselected=True)
        self.assertEqual(set(storage.collect(state)['removed']), {str(self.old), str(self.rollback)})
        self.assertTrue(self.active.exists())
        self.assertTrue(self.held.exists())

    def test_job_work_waits_for_consumers_and_preserves_recovery(self):
        for name in ('stage', 'bundle'):
            (self.site / name).mkdir()
        self.assertFalse(any(entry['kind'] == 'delivery_work' for entry in self.plan()['entries']))
        pending = self.source / 'Laplace/build/.api-publish-backup'
        pending.parent.mkdir(parents=True)
        pending.write_text('unresolved')
        state = self.plan(finish_job=True)
        self.assertTrue(state['recovery_pending'])
        self.assertTrue(all(not entry['retire'] for entry in state['entries'] if entry['kind'] == 'delivery_work'))
        pending.unlink()
        storage.collect(self.plan(finish_job=True))
        self.assertFalse((self.site / 'stage').exists())

    def test_symlink_and_source_boundaries_are_checked_before_any_delete(self):
        (self.old / 'outside').symlink_to(self.root / 'outside')
        (self.old / '.git').mkdir()
        os.utime(self.old, (1, 1))
        with self.assertRaisesRegex(ValueError, 'source checkout'):
            storage.collect(self.plan())
        self.assertTrue(self.old.exists())
        with self.assertRaisesRegex(ValueError, 'escaped'):
            storage.validate_tree(self.old, self.work)

    def test_nested_symlinks_are_unlinked_without_following(self):
        outside = self.root / 'outside'
        outside.mkdir()
        (outside / 'keep').write_text('kept')
        (self.old / 'link').symlink_to(outside)
        os.utime(self.old, (1, 1))
        storage.collect(self.plan())
        self.assertTrue((outside / 'keep').is_file())

    def test_exclusive_host_lock_cannot_be_bypassed(self):
        with storage.host_lock(self.work / 'locks/host-resource.lock'):
            with self.assertRaises(BlockingIOError):
                with storage.host_lock(self.work / 'locks/host-resource.lock'):
                    self.fail('competing cleanup acquired a held lock')

    def test_ci_cleanup_defers_without_mutation_and_collects_when_idle(self):
        stage = self.site / 'stage'
        stage.mkdir()
        (stage / 'payload').write_text('keep while busy')
        lock = self.work / 'locks/host-resource.lock'
        receipt = self.root / 'receipt.json'
        environment = dict(os.environ, LAPLACE_WORK=str(self.work), LAPLACE_BUILD=str(self.build),
                           LAPLACE_SRC=str(self.source), LAPLACE_SITE_WORK=str(self.site),
                           LAPLACE_HOST_LOCK=str(lock), LAPLACE_HOST_LOCK_WAIT_SECONDS='wait',
                           LAPLACE_APP_DIR=str(self.root / 'absent-app'), GITHUB_ACTIONS='true')
        command = [sys.executable, storage.__file__, 'clean', '--if-idle', '--finish-job',
                   '--receipt', str(receipt), '--modular-config', str(self.root / 'absent.json')]
        with storage.host_lock(lock):
            result = subprocess.run(command, env=environment, capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            state = json.loads(receipt.read_text())
            self.assertEqual(state['status'], 'deferred')
            self.assertEqual(state['removed'], [])
            self.assertTrue((stage / 'payload').is_file())
        result = subprocess.run(command, env=environment, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(json.loads(receipt.read_text())['status'], 'deferred')
        self.assertFalse(stage.exists())

    @unittest.skipUnless(sys.platform == 'linux', 'Linux inherited flock descriptor metadata')
    def test_inherited_shared_reservation_is_never_upgraded_or_dropped(self):
        script = '''
import fcntl, importlib.util, os, pathlib, sys
spec = importlib.util.spec_from_file_location('storage', sys.argv[1])
storage = importlib.util.module_from_spec(spec); spec.loader.exec_module(storage)
path = pathlib.Path(sys.argv[2]); path.parent.mkdir(parents=True, exist_ok=True)
descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
if descriptor != 8:
    os.dup2(descriptor, 8); os.close(descriptor)
fcntl.flock(8, fcntl.LOCK_SH)
os.environ['LAPLACE_HOST_LOCK_MODE'] = 'shared'
with storage.host_lock(path, if_idle=True) as acquired:
    assert acquired is False
try:
    with storage.host_lock(path):
        raise AssertionError('Mutable cleanup borrowed a reader reservation')
except ValueError:
    pass
assert ' READ ' in pathlib.Path('/proc/self/fdinfo/8').read_text()
'''
        result = subprocess.run([sys.executable, '-c', script, storage.__file__,
                                 str(self.work / 'locks/host-resource.lock')],
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_another_ci_run_owns_its_staging_between_steps(self):
        (self.site / 'stage').mkdir()
        (self.site / '.delivery-owner.json').write_text(json.dumps({'repository': 'owner/repo', 'run': '123'}))
        with patch.dict(os.environ, {'GITHUB_REPOSITORY': 'owner/repo', 'GITHUB_RUN_ID': '456', 'GH_TOKEN': '', 'GITHUB_TOKEN': ''}):
            state = self.plan(finish_job=True)
            self.assertTrue(state['delivery_held'])
            self.assertFalse(next(entry for entry in state['entries'] if entry['kind'] == 'delivery_work')['retire'])
        with patch.dict(os.environ, {'GITHUB_REPOSITORY': 'owner/repo', 'GITHUB_RUN_ID': '123'}):
            state = self.plan(finish_job=True)
            self.assertTrue(next(entry for entry in state['entries'] if entry['kind'] == 'delivery_work')['retire'])

    def test_claim_is_local_and_cleanup_protects_both_resources(self):
        lock = self.work / 'locks/host-resource.lock'
        environment = dict(os.environ, LAPLACE_WORK=str(self.work), LAPLACE_BUILD=str(self.build),
                           LAPLACE_SRC=str(self.source), LAPLACE_SITE_WORK=str(self.site),
                           LAPLACE_HOST_LOCK=str(lock), GITHUB_RUN_ID='123', GITHUB_REPOSITORY='owner/repo')
        command = [sys.executable, storage.__file__, 'begin', '--modular-config', str(self.root / 'absent.json')]
        with storage.host_lock(lock):
            result = subprocess.run(command, env=environment, capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads((self.site / '.delivery-owner.json').read_text())['run'], '123')
        with storage.storage_lock('begin', self.work, lock) as busy:
            self.assertIsNone(busy)
            with storage.storage_lock('clean', self.work, lock, if_idle=True) as deferred:
                self.assertEqual(deferred, 'workspace_reservation_busy')
            with self.assertRaises(BlockingIOError):
                with storage.storage_lock('begin', self.work, lock):
                    self.fail('another owner entered the workspace')

    def test_new_delivery_cannot_take_ownership_of_pending_recovery(self):
        owner = self.site / '.delivery-owner.json'
        original = json.dumps({'repository': 'owner/repo', 'run': '1'})
        owner.write_text(original)
        marker = self.source / 'Laplace/build/.api-publish-backup'
        marker.parent.mkdir(parents=True)
        marker.write_text('recovery')
        with patch.dict(os.environ, {'GITHUB_REPOSITORY': 'owner/repo', 'GITHUB_RUN_ID': '2'}):
            with self.assertRaisesRegex(ValueError, 'Recovery is pending'):
                storage.begin_delivery(self.site, self.source)
        self.assertEqual(owner.read_text(), original)

    def test_unrelated_repositories_do_not_gate_laplace_cleanup(self):
        (self.source / 'Hart.NBA/.git').mkdir(parents=True)
        self.assertEqual(storage.collect(self.plan())['removed'], [str(self.old)])

    def test_unobservable_registry_protects_builds_without_blocking_other_owners(self):
        (self.source / 'Laplace-Archive/.git').mkdir(parents=True)
        build = self.build / 'worktrees/wt-repair-0123456789ab'
        build.mkdir(parents=True)
        state = self.plan()
        self.assertFalse(next(entry for entry in state['entries'] if entry['kind'] == 'abandoned_build')['retire'])
        self.assertEqual(storage.collect(state)['removed'], [str(self.old)])
        self.assertTrue(build.exists())


if __name__ == '__main__':
    unittest.main()
