const [target, repository, revision, cloud] = process.argv.slice(2);
if (!['staging', 'production'].includes(target) || !repository || !revision) {
  throw Error('A hosted plan requires target, repository and revision');
}
console.log('Plan only for %s at %s (%s)', repository, revision, target);
const steps = [
  'Check publisher permissions and resolve component revisions from main.',
  'Qualify the Engine, deploy the modular stack and record the verified component lock on hart-server.',
  'Build the product from that lock and verify Native exports, Engine ABI and compiled SQL.',
  'Reconcile PostgreSQL in place and apply application migrations. Preserve admitted data.',
];
if (target === 'staging') steps.push('Publish the application, restart services, activate UCI and verify staging.');
if (target === 'production' || cloud === '1') steps.push(
  'Lease hart-cloud. Resolve inputs there and check all six cache digests, SQL, ABI and AVX-512.',
);
if (target === 'production') steps.push(
  'Seal the cloud build once, omitting only bytes reusable by both receivers. Release the cloud lease.',
  'Have hart-server pull, verify, migrate, activate and read back the candidate, including UCI.',
  'Have hart-prod pull the same digest, verify its lock, migrate, activate and read back the release.',
);
else if (cloud === '1') steps.push('Release the cloud lease.');
steps.forEach((step, i) => console.log('%d. %s', i + 1, step));
console.log('Substrate routing stays unchanged. No workflow dispatched.');
