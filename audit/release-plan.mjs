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
  'Publish the application, restart services, activate UCI and verify staging.',
];
if (cloud === '1') steps.push('Lease hart-cloud, verify the same release and AVX-512 kernels, then release the lease.');
if (target === 'production') steps.push(
  'Transfer the verified staging bundle to hart-prod and validate its digest and lock.',
  'Apply production app migrations, publish, restart, verify UCI and read back the release.',
);
steps.forEach((step, i) => console.log('%d. %s', i + 1, step));
console.log('Substrate routing stays unchanged. No workflow dispatched.');
