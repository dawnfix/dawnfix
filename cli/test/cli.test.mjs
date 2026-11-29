import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { test } from 'node:test';
import { parse } from 'yaml';
import { BIN, CLI_DIR, REPO_ROOT, fakeAws, fakeGh, fakeGitLsRemote, repo, run } from './helpers.mjs';

const VERSION = JSON.parse(readFileSync(join(CLI_DIR, 'package.json'), 'utf8')).version;
const SCHEMA = JSON.parse(readFileSync(join(REPO_ROOT, 'core', 'schema', 'config.schema.json'), 'utf8'));
const { validate } = await import('../src/schema.mjs');
const { logGroupPatterns } = await import('../src/scope.mjs');
const actionlint = spawnSync('actionlint', ['-version']).status === 0;

test('--version and --help', () => {
  assert.equal(run(['--version']).out, `${VERSION}\n`);
  const help = run(['--help']);
  assert.equal(help.code, 0);
  for (const s of ['init', 'doctor', 'flare', 'FSL-1.1-ALv2']) assert.match(help.out, new RegExp(s));
  assert.match(run(['init', '--help']).out, /--dry-run/);
  assert.match(run(['doctor', '--help']).out, /pinned/);
  assert.equal(run(['nope']).code, 2);
});

test('the bundle is one file with no imports beyond node builtins', () => {
  const text = readFileSync(BIN, 'utf8');
  assert.ok(text.startsWith('#!/usr/bin/env node\n'));
  const imports = [...text.matchAll(/^import .* from ["']([^"']+)["'];?$/gm)].map((m) => m[1]);
  assert.ok(imports.length > 0 && imports.every((m) => m.startsWith('node:')), imports.join(' '));
  assert.doesNotMatch(text, /\/Users\/|\/home\//, 'no local paths in the bundle');
});

test('dawnfix flare runs the bundled Flare CLI', () => {
  const r = run(['flare', '--help']);
  assert.equal(r.code, 0);
  assert.match(r.out, /Dawnfix Flare: read-only audit of Cloudflare/);
  const snap = run(['flare', '--snapshot-in', join(REPO_ROOT, 'flare', 'examples', 'demo-snapshot.json'), '--json', '--no-state', '--fail-on', 'never']);
  assert.equal(snap.code, 0, snap.err);
  assert.ok(JSON.parse(snap.out).findings.length > 0);
});

test('init --dry-run shows both files and the next steps, writes nothing', () => {
  const dir = repo({ 'package.json': '{}', 'package-lock.json': '{}' });
  const r = run(['init', '--dry-run', '--log-group', 'api-prod'], { cwd: dir });
  assert.equal(r.code, 0, r.err);
  assert.match(r.out, /--- \.dawnfix\.yml/);
  assert.match(r.out, /--- \.github\/workflows\/dawnfix\.yml/);
  assert.match(r.out, /gh secret set DAWNFIX_AI_API_KEY {7}# your AI API key \(Claude today\)\n/);
  assert.doesNotMatch(r.out, /ANTHROPIC|Anthropic/);
  assert.match(r.out, /aws cloudformation deploy --template-file dawnfix-read-role\.yaml/);
  assert.match(r.out, new RegExp(`raw\\.githubusercontent\\.com/dawnfix/dawnfix/v${VERSION.replace(/\./g, '\\.')}/infra/aws/dawnfix-read-role\\.yaml`));
  assert.match(r.out, /GitHubOrg=octo GitHubRepo=shop-api Branch=main/);
  assert.ok(!existsSync(join(dir, '.dawnfix.yml')) && !existsSync(join(dir, '.github')));
});

test('init without a terminal and without --yes writes nothing', () => {
  const dir = repo();
  const r = run(['init', '--log-group', 'a'], { cwd: dir });
  assert.equal(r.code, 2);
  assert.match(r.err, /re-run with --yes/);
  assert.ok(!existsSync(join(dir, '.dawnfix.yml')));
});

test('init --yes writes a valid config and a short pinned caller; no secret anywhere', () => {
  const dir = repo({ 'go.mod': 'module x\n' });
  const r = run(['init', '--yes', '--log-group', 'api-prod', '--autonomy', 'draft-pr',
    '--aws-role-arn', 'arn:aws:iam::123456789012:role/dawnfix-read-shop-api'], { cwd: dir });
  assert.equal(r.code, 0, r.err);
  const cfg = parse(readFileSync(join(dir, '.dawnfix.yml'), 'utf8'));
  assert.deepEqual(validate(SCHEMA, cfg), []);
  assert.equal(cfg.autonomy, 'draft-pr');
  assert.equal(cfg.test.command, 'go test ./...');
  const text = readFileSync(join(dir, '.github', 'workflows', 'dawnfix.yml'), 'utf8');
  assert.ok(text.trim().split('\n').length <= 20, `about 15 lines, got:\n${text}`);
  const wf = parse(text);
  // Offline (the tests): the exact release tag, never the moving v0.
  assert.equal(wf.jobs.dawnfix.uses, `dawnfix/dawnfix/.github/workflows/dawnfix.yml@v${VERSION}`);
  assert.equal(wf.jobs.dawnfix.with['aws-role-arn'], 'arn:aws:iam::123456789012:role/dawnfix-read-shop-api');
  assert.equal(wf.jobs.dawnfix.with['aws-region'], 'us-east-1');
  assert.equal(cfg.sources[0].aws.role, 'arn:aws:iam::123456789012:role/dawnfix-read-shop-api', 'role: as templates/dawnfix.yml documents');
  assert.equal(cfg.limits.fix_prs_per_day, 3);
  assert.equal(cfg.phi_mode, false);
  assert.equal(wf.jobs.dawnfix.with['install-command'], 'go mod download');
  assert.deepEqual(wf.permissions, { contents: 'write', 'pull-requests': 'write', issues: 'write', 'id-token': 'write' });
  assert.deepEqual(Object.keys(wf.jobs.dawnfix.secrets), ['DAWNFIX_AI_API_KEY', 'DAWNFIX_ENTERPRISE_KEY']);
  assert.match(r.out, /wrote \.dawnfix\.yml\nwrote \.github\/workflows\/dawnfix\.yml/);
  assert.doesNotMatch(r.out, /gh variable set DAWNFIX_AWS_ROLE_ARN/, 'the role was given');
  // The files exist now: a second run refuses unless --force.
  const again = run(['init', '--yes', '--log-group', 'x'], { cwd: dir });
  assert.equal(again.code, 2);
  assert.match(again.err, /exist already/);
});

test('init for GCP, and bad flags are named', () => {
  const dir = repo();
  const r = run(['init', '--yes', '--cloud', 'gcp', '--gcp-project', 'my-proj-1'], { cwd: dir });
  assert.equal(r.code, 0, r.err);
  assert.match(readFileSync(join(dir, '.github/workflows/dawnfix.yml'), 'utf8'), /gcp-wif-provider: \$\{\{ vars\.DAWNFIX_GCP_WIF_PROVIDER \}\}/);
  assert.match(r.out, /bash setup-wif\.sh --branch main my-proj-1 octo\/shop-api/);
  assert.match(r.out, /immutable ids, from gh api repos\/octo\/shop-api --jq '\.id, \.owner\.id'/);  // M7
  for (const [args, msg] of [
    [['--cloud', 'azure'], /--cloud must be aws or gcp/],
    [['--autonomy', 'yolo'], /--autonomy must be/],
    [['--test-command', 'npm test && curl x', '--autonomy', 'draft-pr'], /test\/command/],
    [['--ref', 'main'], /--ref must be a release tag/],
    [['--aws-role-arn', 'admin'], /not an IAM role ARN/],
    [['--cloud', 'gcp'], /--gcp-project is required/],
  ]) {
    const bad = run(['init', '--dry-run', '--log-group', 'a', ...args], { cwd: repo() });
    assert.equal(bad.code, 2, args.join(' '));
    assert.match(bad.err, msg);
  }
  const outside = run(['init', '--dry-run'], { cwd: '/' });
  assert.equal(outside.code, 2);
  assert.match(outside.err, /not inside a git repository/);
});

test('the caller init writes passes actionlint against the reusable workflow', { skip: !actionlint && 'actionlint not installed' }, () => {
  const dir = repo();
  assert.equal(run(['init', '--yes', '--log-group', 'a', '--autonomy', 'plan', '--install-command', 'npm ci', '--enterprise'], { cwd: dir }).code, 0);
  const wfdir = join(dir, '.github', 'workflows');
  // .github/workflows/ in the public repo; public/.github/workflows/ in the one it is cut from.
  const published = join(REPO_ROOT, '.github', 'workflows', 'dawnfix.yml');
  copyFileSync(existsSync(published) ? published : join(REPO_ROOT, 'public', '.github', 'workflows', 'dawnfix.yml'), join(wfdir, 'reusable-dawnfix.yml'));
  const caller = join(wfdir, 'dawnfix.yml');
  writeFileSync(caller, readFileSync(caller, 'utf8').replace(/dawnfix\/dawnfix\/\.github\/workflows\/dawnfix\.yml@\S+/, './.github/workflows/reusable-dawnfix.yml'));
  const p = spawnSync('actionlint', ['-no-color'], { cwd: dir, encoding: 'utf8' });
  assert.equal(p.status, 0, p.stdout + p.stderr);
});

test('doctor: a good setup with gh, Free then Enterprise', () => {
  const dir = repo();
  run(['init', '--yes', '--log-group', 'a'], { cwd: dir });
  let gh = fakeGh({ secrets: ['DAWNFIX_AI_API_KEY'], vars: ['DAWNFIX_AWS_ROLE_ARN'] });
  let r = run(['doctor'], { cwd: dir, path: gh });
  assert.equal(r.code, 0, r.out);
  assert.match(r.out, /ok {4}\.dawnfix\.yml is valid/);
  assert.match(r.out, new RegExp(`calls dawnfix/dawnfix@v${VERSION.replace(/\./g, '\\.')} \\(an exact release\\)`));
  assert.match(r.out, /secret DAWNFIX_AI_API_KEY is set/);
  assert.match(r.out, /variable DAWNFIX_AWS_ROLE_ARN is set/);
  assert.match(r.out, /plan: Free & source available/);
  assert.match(readFileSync(join(gh, 'gh.log'), 'utf8'), /secret list -R octo\/shop-api --json name/);
  gh = fakeGh({ secrets: ['DAWNFIX_AI_API_KEY', 'DAWNFIX_ENTERPRISE_KEY'], vars: ['DAWNFIX_AWS_ROLE_ARN'] });
  r = run(['doctor'], { cwd: dir, path: gh });
  assert.equal(r.code, 0, r.out);
  assert.match(r.out, /plan: Enterprise/);
});

test('doctor: the old AI secret name still works for one release, with a deprecation warning', () => {
  const dir = repo();
  run(['init', '--yes', '--log-group', 'a'], { cwd: dir });
  const wf = join(dir, '.github/workflows/dawnfix.yml');
  writeFileSync(wf, readFileSync(wf, 'utf8').replace(/DAWNFIX_AI_API_KEY: \$\{\{ secrets\.DAWNFIX_AI_API_KEY \}\}/, 'ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}'));
  const r = run(['doctor'], { cwd: dir, path: fakeGh({ secrets: ['ANTHROPIC_API_KEY'], vars: ['DAWNFIX_AWS_ROLE_ARN'] }) }); // the deprecated fallback name only
  assert.equal(r.code, 0, r.out);
  assert.match(r.out, /passes the deprecated ANTHROPIC_API_KEY/);
  assert.match(r.out, /secret ANTHROPIC_API_KEY is set but deprecated/);
});

test('doctor: missing names, an unpinned workflow and a bad config fail', () => {
  const dir = repo();
  run(['init', '--yes', '--log-group', 'a'], { cwd: dir });
  const wf = join(dir, '.github/workflows/dawnfix.yml');
  writeFileSync(wf, readFileSync(wf, 'utf8').replace(`@v${VERSION}`, '@main').replace(', id-token: write', ''));
  writeFileSync(join(dir, '.dawnfix.yml'), 'version: 1\nautonomy: yolo\nsources: [{aws: {region: us-east-1}}]\n');
  const r = run(['doctor'], { cwd: dir, path: fakeGh({ secrets: [], vars: [] }) });
  assert.equal(r.code, 1);
  assert.match(r.out, /FAIL {2}\.dawnfix\.yml has 2 problem/);
  assert.match(r.out, /\/autonomy: must be one of diagnose, plan, draft-pr/);
  assert.match(r.out, /\/sources\/0\/aws/);
  assert.match(r.out, /dawnfix\.yml@main: not pinned to a release/);
  assert.match(r.out, /must grant id-token: write/);
  assert.match(r.out, /secret DAWNFIX_AI_API_KEY is not set: gh secret set DAWNFIX_AI_API_KEY {3}\(your AI API key, Claude today/);
  assert.match(r.out, /variable DAWNFIX_AWS_ROLE_ARN is not set/);
});

test('doctor without gh lists the names to check, and knows the template form', () => {
  const dir = repo({ '.dawnfix.yml': readFileSync(join(REPO_ROOT, 'templates', 'dawnfix.yml'), 'utf8') });
  mkdirSync(join(dir, '.github', 'workflows'), { recursive: true });
  copyFileSync(join(REPO_ROOT, 'templates', 'github', 'workflows', 'dawnfix.yml'), join(dir, '.github', 'workflows', 'dawnfix.yml'));
  const r = run(['doctor'], { cwd: dir, path: fakeGh({ fail: true }) });
  assert.equal(r.code, 0, r.out);
  assert.match(r.out, new RegExp(`copy-it-yourself template of v${VERSION.replace(/\./g, '\\.')}`));
  assert.match(r.out, /could not list the repo's secrets with gh \(gh: not logged in\)/);
  assert.match(r.out, /secret DAWNFIX_AI_API_KEY\n/);
  assert.match(r.out, /variable DAWNFIX_AWS_ROLE_ARN\n/);
  const none = run(['doctor'], { cwd: repo() , path: fakeGh() });
  assert.equal(none.code, 1);
  assert.match(none.out, /\.dawnfix\.yml is missing/);
  assert.match(none.out, /no Dawnfix workflow/);
});

test('init: alb, alarm prefix, phi_mode, fix_prs_per_day and region reach the config, the caller and the role', () => {
  const dir = repo();
  const r = run(['init', '--yes', '--aws-region', 'eu-central-1', '--log-group', '/ecs/staging-api', '--log-group', '/ecs/staging-worker',
    '--alarm-prefix', 'staging-', '--alb', 'app/staging-lb/*', '--phi-mode', '--fix-prs-per-day', '1'], { cwd: dir });
  assert.equal(r.code, 0, r.err);
  const cfg = parse(readFileSync(join(dir, '.dawnfix.yml'), 'utf8'));
  assert.deepEqual(validate(SCHEMA, cfg), []);
  assert.deepEqual(cfg.sources[0].aws, { region: 'eu-central-1', log_groups: ['/ecs/staging-api', '/ecs/staging-worker'], alarms: true, alarm_prefix: 'staging-', alb: 'app/staging-lb/*' });
  assert.equal(cfg.phi_mode, true);
  assert.equal(cfg.limits.fix_prs_per_day, 1);
  const wf = parse(readFileSync(join(dir, '.github/workflows/dawnfix.yml'), 'utf8'));
  assert.equal(wf.jobs.dawnfix.with['aws-region'], 'eu-central-1', 'STS in the source region, not us-east-1');
  // The role: one pattern per log group, alarms to the prefix, in the source region.
  assert.match(r.out, /--capabilities CAPABILITY_NAMED_IAM --region eu-central-1/);
  assert.match(r.out, /LogGroupPrefix='\/ecs\/staging-api\*' LogGroupPrefix2='\/ecs\/staging-worker\*' AlarmNamePrefix='staging-'/);
  assert.match(r.out, /Log groups the role may read: \/ecs\/staging-api\*, \/ecs\/staging-worker\*\./);
  assert.match(r.out, /Load balancer and metric reads \(alb\) cannot be scoped in IAM: they are account-wide/);
  // The local dry run uses the developer's own credentials; the CI dry run the role.
  assert.match(r.out, /dry run uses YOUR OWN\n {3}AWS credentials/);
  assert.match(r.out, new RegExp(`pip install --no-cache-dir "dawnfix==${VERSION.replace(/\./g, '\\.')}"`));
  // a fresh release can take minutes to reach pip's index: the retry loop, not "wait a minute"
  assert.match(r.out, /A release can take a few minutes to reach pip's index: on "No matching distribution", retry up to 5 times, 30 s apart:/);
  assert.match(r.out, new RegExp(`for i in 1 2 3 4 5; do ~/\\.cache/dawnfix/venv/bin/pip install --no-cache-dir "dawnfix==${VERSION.replace(/\./g, '\\.')}" && break; sleep 30; done`));
  assert.match(r.out, /dry_run=true {3}# in CI, with the read-only role/);
  assert.match(r.out, /put the same ARN in role: of \.dawnfix\.yml/);
  for (const [args, msg] of [
    [['--fix-prs-per-day', '0'], /--fix-prs-per-day must be a whole number/],
    [['--alarm-prefix', 'staging-', '--no-alarms'], /contradict/],
    [['--alarm-prefix', 'staging-*'], /alarm_prefix/],
    [['--subject-prefix', 'repo:octo/shop-api'], /--subject-prefix must be/],
  ]) {
    const bad = run(['init', '--dry-run', '--log-group', 'a', ...args], { cwd: repo() });
    assert.equal(bad.code, 2, args.join(' '));
    assert.match(bad.err, msg);
  }
});

test('init: the role\'s alarm scope and the verify command agree (AlarmNamePrefix, ReadAlarms=false, every alarm)', () => {
  // A shared account: alarms to a prefix. The verify command checks that scope.
  let r = run(['init', '--dry-run', '--aws-region', 'eu-west-1', '--log-group', '/ecs/staging/api', '--alarm-prefix', 'staging-'], { cwd: repo() });
  assert.equal(r.code, 0, r.err);
  assert.match(r.out, /LogGroupPrefix='\/ecs\/staging\/api\*' AlarmNamePrefix='staging-'\n/);
  assert.match(r.out, /curl -fsSLO https:\/\/raw\.githubusercontent\.com\/dawnfix\/dawnfix\/v[0-9.]+\/infra\/aws\/verify_readonly\.py/);
  assert.match(r.out, /venv\/bin\/python verify_readonly\.py <RoleArn> --region eu-west-1 --log-group '\/ecs\/staging\/api' --alarm-prefix 'staging-'\n/);
  // Alarms off: the role gets no DescribeAlarms at all, and the verifier is told so.
  r = run(['init', '--dry-run', '--log-group', '/ecs/staging/api', '--no-alarms', '--aws-role-arn', 'arn:aws:iam::123456789012:role/staging-reader'], { cwd: repo() });
  assert.equal(r.code, 0, r.err);
  assert.match(r.out, /LogGroupPrefix='\/ecs\/staging\/api\*' ReadAlarms=false\n/);
  assert.match(r.out, /and no alarm at all \(ReadAlarms=false\)/);
  assert.match(r.out, /verify_readonly\.py arn:aws:iam::123456789012:role\/staging-reader --region us-east-1 --log-group '\/ecs\/staging\/api' --no-alarms\n/);
  // Every alarm: neither flag; the template's defaults.
  r = run(['init', '--dry-run'], { cwd: repo() });
  assert.equal(r.code, 0, r.err);
  assert.doesNotMatch(r.out, /ReadAlarms|AlarmNamePrefix=/);
  assert.match(r.out, /verify_readonly\.py <RoleArn> --region us-east-1\n/);
  // GCP: no AWS role to verify.
  r = run(['init', '--dry-run', '--cloud', 'gcp', '--gcp-project', 'my-proj'], { cwd: repo() });
  assert.doesNotMatch(r.out, /verify_readonly/);
});

test('the role\'s log group patterns: one per log group, never widened to "/*" for two families', () => {
  // A staging environment in an account shared with production: ECS and Lambda log groups.
  assert.deepEqual(logGroupPatterns(['/ecs/staging/api', '/ecs/staging/worker', '/aws/lambda/staging-billing']),
    { patterns: ['/ecs/staging/api*', '/ecs/staging/worker*', '/aws/lambda/staging-billing*'], merged: false, merges: [] });
  // in the configured order, not sorted: LogGroupPrefix is the first log group given
  assert.deepEqual(logGroupPatterns(['/ecs/staging/api', '/aws/lambda/staging-billing']).patterns, ['/ecs/staging/api*', '/aws/lambda/staging-billing*']);
  assert.deepEqual(logGroupPatterns(['/aws/lambda/staging-billing', '/ecs/staging/api']).patterns, ['/aws/lambda/staging-billing*', '/ecs/staging/api*']);
  // a group covered by another's pattern is dropped; a trailing * is taken as given
  assert.deepEqual(logGroupPatterns(['/ecs/staging/api', '/ecs/staging/api-v2', '/aws/lambda/staging-*']).patterns, ['/ecs/staging/api*', '/aws/lambda/staging-*']);
  assert.deepEqual(logGroupPatterns([]).patterns, ['*']);
  assert.deepEqual(logGroupPatterns(['has space']).patterns, ['*']);
  // past four, the closest two merge into their common prefix, and that is flagged
  const many = logGroupPatterns(['/ecs/staging/a', '/ecs/staging/b', '/aws/lambda/staging-x', '/aws/lambda/staging-y', '/aws/rds/staging/error']);
  assert.equal(many.merged, true);
  assert.equal(many.patterns.length, 4);
  assert.deepEqual(many.patterns, ['/ecs/staging/a*', '/ecs/staging/b*', '/aws/lambda/staging-*', '/aws/rds/staging/error*']);
  const r = run(['init', '--dry-run', '--log-group', '/ecs/staging/api', '--log-group', '/ecs/staging/worker', '--log-group', '/aws/lambda/staging-billing', '--no-alarms'], { cwd: repo() });
  assert.equal(r.code, 0, r.err);
  assert.match(r.out, /RoleName=dawnfix-read-shop-api LogGroupPrefix='\/ecs\/staging\/api\*' LogGroupPrefix2='\/ecs\/staging\/worker\*' LogGroupPrefix3='\/aws\/lambda\/staging-billing\*' ReadAlarms=false\n/);
  assert.doesNotMatch(r.out, /LogGroupPrefix='\/\*'/);
  const six = run(['init', '--dry-run', '--no-alarms', ...['a1', 'a2', 'b1', 'b2', 'c1', 'd1'].flatMap((g) => ['--log-group', `/x/${g}`])], { cwd: repo() });
  assert.match(six.out, /6 log groups, and the role takes at most 4 patterns, so some were merged:\n\s+\/x\/a1, \/x\/a2 -> \/x\/a\*\n\s+\/x\/b1, \/x\/b2 -> \/x\/b\*\n/);
  assert.doesNotMatch(six.out, /families/);
});

test('the merge note: only when log groups were merged, naming them; two families are not a merge', () => {
  // Nine log groups in two families, given as the families' patterns plus groups they cover: no merge.
  const fams = ['/ecs/staging/*', '/ecs/staging/api', '/ecs/staging/worker', '/ecs/staging/web', '/ecs/staging/cron',
    '/aws/lambda/staging-*', '/aws/lambda/staging-billing', '/aws/lambda/staging-mail', '/aws/lambda/staging-auth'];
  assert.deepEqual(logGroupPatterns(fams), { patterns: ['/ecs/staging/*', '/aws/lambda/staging-*'], merged: false, merges: [] });
  let r = run(['init', '--dry-run', '--no-alarms', ...fams.flatMap((g) => ['--log-group', g])], { cwd: repo() });
  assert.equal(r.code, 0, r.err);
  assert.match(r.out, /Log groups the role may read: \/ecs\/staging\/\*, \/aws\/lambda\/staging-\*\./);
  assert.doesNotMatch(r.out, /merged|families/);
  // Nine log groups named one by one, in the same two families: past four patterns they are merged, and each merge is named.
  const named = ['/ecs/staging/api', '/ecs/staging/worker', '/ecs/staging/web', '/ecs/staging/cron', '/ecs/staging/admin',
    '/aws/lambda/staging-billing', '/aws/lambda/staging-mail', '/aws/lambda/staging-auth', '/aws/lambda/staging-sync'];
  const m = logGroupPatterns(named);
  assert.equal(m.merged, true);
  assert.ok(m.patterns.length <= 4);
  assert.deepEqual(m.merges.find((x) => x.pattern === '/aws/lambda/staging-*').from,
    ['/aws/lambda/staging-billing', '/aws/lambda/staging-mail', '/aws/lambda/staging-auth', '/aws/lambda/staging-sync']);
  for (const x of m.merges) assert.ok(x.from.length > 1 && x.from.every((g) => g.startsWith(x.pattern.slice(0, -1))));
  r = run(['init', '--dry-run', '--no-alarms', ...named.flatMap((g) => ['--log-group', g])], { cwd: repo() });
  assert.match(r.out, /9 log groups, and the role takes at most 4 patterns, so some were merged:/);
  assert.match(r.out, /\/aws\/lambda\/staging-billing, \/aws\/lambda\/staging-mail, \/aws\/lambda\/staging-auth, \/aws\/lambda\/staging-sync -> \/aws\/lambda\/staging-\*\n/);
  assert.doesNotMatch(r.out, /families/);
  // Four or fewer: never.
  r = run(['init', '--dry-run', '--no-alarms', ...named.slice(0, 4).flatMap((g) => ['--log-group', g])], { cwd: repo() });
  assert.doesNotMatch(r.out, /merged/);
});

test('init --node-version: the caller passes node-version to the fix job', () => {
  const dir = repo();
  const r = run(['init', '--yes', '--log-group', 'a', '--no-alarms', '--autonomy', 'draft-pr', '--test-command', 'npm test',
    '--install-command', 'npm ci', '--node-version', '22'], { cwd: dir });
  assert.equal(r.code, 0, r.err);
  const wf = parse(readFileSync(join(dir, '.github/workflows/dawnfix.yml'), 'utf8'));
  assert.equal(wf.jobs.dawnfix.with['node-version'], '22');
  assert.equal(wf.jobs.dawnfix.with['install-command'], 'npm ci');
  // .github/workflows/ in the public repo; public/.github/workflows/ in the one it is cut from.
  const published = join(REPO_ROOT, '.github', 'workflows', 'dawnfix.yml');
  const reusable = parse(readFileSync(existsSync(published) ? published : join(REPO_ROOT, 'public', '.github', 'workflows', 'dawnfix.yml'), 'utf8'));
  for (const k of Object.keys(wf.jobs.dawnfix.with)) assert.ok(k in reusable.on.workflow_call.inputs, k);
  const bad = run(['init', '--dry-run', '--log-group', 'a', '--node-version', '22; rm -rf /'], { cwd: repo() });
  assert.equal(bad.code, 2);
  assert.match(bad.err, /--node-version must be a Node version/);
  assert.doesNotMatch(run(['init', '--dry-run', '--log-group', 'a'], { cwd: repo() }).out, /node-version:/);
});

test('init --aws-role-arn: the stack keeps the role\'s own name', () => {
  const r = run(['init', '--dry-run', '--log-group', 'staging-api', '--no-alarms', '--aws-role-arn', 'arn:aws:iam::123456789012:role/staging-dawnfix-reader'], { cwd: repo() });
  assert.equal(r.code, 0, r.err);
  assert.match(r.out, /RoleName=staging-dawnfix-reader LogGroupPrefix='staging-api\*'/);
  assert.doesNotMatch(r.out, /RoleName=dawnfix-read-shop-api/);
  const p = run(['init', '--dry-run', '--log-group', 'staging-api', '--no-alarms', '--aws-role-arn', 'arn:aws:iam::123456789012:role/ci/staging-reader'], { cwd: repo() });
  assert.match(p.out, /RoleName=staging-reader /);
});

test('init and doctor online: an existing GitHub OIDC provider is reused, a missing one created', () => {
  const git = fakeGitLsRemote('c'.repeat(40), `v${VERSION}`);
  const arn = 'arn:aws:iam::123456789012:oidc-provider/token.actions.githubusercontent.com';
  const aws = fakeAws({ providers: ['arn:aws:iam::123456789012:oidc-provider/gitlab.com', arn] });
  const dir = repo();
  let r = run(['init', '--yes', '--log-group', 'staging-api', '--no-alarms'], { cwd: dir, path: `${git}:${aws}:${fakeGh()}`, online: true });
  assert.equal(r.code, 0, r.err);
  assert.match(r.out, new RegExp(`CreateOIDCProvider=false ExistingOIDCProviderArn=${arn.replace(/[.]/g, '\\.')} RoleName=dawnfix-read-shop-api`));
  assert.match(r.out, /has GitHub's OIDC provider already/);
  assert.doesNotMatch(r.out, /CreateOIDCProvider=true/);
  assert.match(readFileSync(join(aws, 'aws.log'), 'utf8'), /^iam list-open-id-connect-providers --output json$/m);
  const d = run(['doctor'], { cwd: dir, path: `${aws}:${fakeGh()}`, online: true });
  assert.match(d.out, /ok {4}GitHub's OIDC provider exists in the AWS account your credentials reach/);
  // none in the account: the stack creates it, and doctor warns
  const none = fakeAws({ providers: [] });
  r = run(['init', '--dry-run', '--log-group', 'staging-api', '--no-alarms'], { cwd: repo(), path: `${git}:${none}:${fakeGh()}`, online: true });
  assert.match(r.out, /CreateOIDCProvider=true RoleName=/);
  assert.match(r.out, /GitHub's OIDC provider is not in the account your AWS credentials reach yet/);
  assert.match(run(['doctor'], { cwd: dir, path: `${none}:${fakeGh()}`, online: true }).out, /warn {2}no GitHub OIDC provider in the AWS account/);
  // no credentials: the 0.5.1 output with how to check
  r = run(['init', '--dry-run', '--log-group', 'staging-api', '--no-alarms'], { cwd: repo(), path: `${git}:${fakeGh()}`, online: true });
  assert.match(r.out, /CreateOIDCProvider=true RoleName=/);
  assert.match(r.out, /aws iam list-open-id-connect-providers shows it/);
});

test('init: alarms without a prefix are named account-wide', () => {
  const r = run(['init', '--dry-run'], { cwd: repo() });
  assert.equal(r.code, 0, r.err);
  assert.match(r.err, /reads every alarm in ALARM in the AWS account/);
  assert.match(r.out, /alarms: true {17}# EVERY alarm in ALARM in the account/);
  assert.match(r.out, /but EVERY alarm in the account \(--alarm-prefix or --no-alarms\)/);
});

test('init online: the release commit SHA with its tag as a comment, and the immutable OIDC subject from gh', () => {
  const sha = 'a'.repeat(40);
  const dir = repo({}, 'example-org/my-app');
  const gh = fakeGh({ oidcSub: { use_immutable_subject: true, sub_claim_prefix: 'repo:example-org@12345678/my-app@987654321' } });
  const git = fakeGitLsRemote(sha, `v${VERSION}`);
  const r = run(['init', '--yes', '--log-group', 'staging-api'], { cwd: dir, path: `${git}:${gh}`, online: true });
  assert.equal(r.code, 0, r.err);
  const text = readFileSync(join(dir, '.github/workflows/dawnfix.yml'), 'utf8');
  assert.match(text, new RegExp(`uses: dawnfix/dawnfix/\\.github/workflows/dawnfix\\.yml@${sha} # v${VERSION.replace(/\./g, '\\.')}\n`));
  assert.match(readFileSync(join(git, 'git.log'), 'utf8'), /ls-remote --tags https:\/\/github\.com\/dawnfix\/dawnfix\.git/);
  assert.match(r.out, /SubjectPrefix=repo:example-org@12345678\/my-app@987654321\n/);
  assert.match(r.out, /uses GitHub's immutable OIDC subject/);
  assert.match(readFileSync(join(gh, 'gh.log'), 'utf8'), /api repos\/example-org\/my-app\/actions\/oidc\/customization\/sub/);
  // doctor names the subject too, and an exact SHA is pinned.
  const d = run(['doctor'], { cwd: dir, path: `${git}:${gh}`, online: true });
  assert.match(d.out, /calls dawnfix\/dawnfix@a{40} \(a commit SHA, the commit of v/);
  assert.match(d.out, /immutable OIDC subject.*SubjectPrefix=repo:example-org@12345678\/my-app@987654321/);
});

test('init online with the default subject prints no SubjectPrefix; a custom subject is warned about', () => {
  const git = fakeGitLsRemote('b'.repeat(40), `v${VERSION}`);
  let r = run(['init', '--dry-run', '--log-group', 'a'], { cwd: repo(), path: `${git}:${fakeGh({ oidcSub: { use_default: true } })}`, online: true });
  assert.equal(r.code, 0, r.err);
  assert.doesNotMatch(r.out, /SubjectPrefix=repo/);
  r = run(['init', '--dry-run', '--log-group', 'a'], { cwd: repo(), path: `${git}:${fakeGh({ oidcSub: { use_default: false, include_claim_keys: ['repo', 'environment'] } })}`, online: true });
  assert.equal(r.code, 0, r.err);
  assert.match(r.err, /customizes its OIDC subject \(claims repo, environment\)/);
  // repo, context and job_workflow_ref: the role is bound to the Dawnfix workflow (L3).
  r = run(['init', '--dry-run', '--log-group', 'a'], { cwd: repo(), path: `${git}:${fakeGh({ oidcSub: { use_default: false, include_claim_keys: ['repo', 'context', 'job_workflow_ref'] } })}`, online: true });
  assert.equal(r.code, 0, r.err);
  assert.match(r.err, /trusts the Dawnfix workflow only \(BindWorkflow=true\)/);
  assert.match(r.out, / BindWorkflow=true\n/);
});

test('init --ref v0 is an opt-in moving tag, and doctor says so', () => {
  const dir = repo();
  const r = run(['init', '--yes', '--log-group', 'a', '--ref', 'v0'], { cwd: dir });
  assert.equal(r.code, 0, r.err);
  assert.match(r.err, /--ref v0 is a moving tag/);
  assert.match(readFileSync(join(dir, '.github/workflows/dawnfix.yml'), 'utf8'), /dawnfix\.yml@v0\n/);
  const d = run(['doctor'], { cwd: dir, path: fakeGh({ secrets: ['DAWNFIX_AI_API_KEY'], vars: ['DAWNFIX_AWS_ROLE_ARN'] }) });
  assert.equal(d.code, 0, d.out);
  assert.match(d.out, /warn {2}.*calls dawnfix\/dawnfix@v0: a moving tag/);
});

test('dist/cli.js is what the sources build to', () => {
  execFileSync(process.execPath, [join(CLI_DIR, 'build.mjs'), '--check'], { stdio: 'pipe' });
});

test('doctor: a pinned SHA must be the commit of a release tag of dawnfix/dawnfix (L7)', () => {
  const sha = 'c'.repeat(40);
  const dir = repo({}, 'example-org/my-app');
  const gh = fakeGh({ secrets: ['DAWNFIX_AI_API_KEY'], vars: ['DAWNFIX_AWS_ROLE_ARN'] });
  const tagged = fakeGitLsRemote(sha, `v${VERSION}`);
  assert.equal(run(['init', '--yes', '--log-group', 'staging-api'], { cwd: dir, path: `${tagged}:${gh}`, online: true }).code, 0);
  // The tag's commit: passes, naming the tag.
  let d = run(['doctor'], { cwd: dir, path: `${tagged}:${gh}`, online: true });
  assert.match(d.out, new RegExp(`a commit SHA, the commit of v${VERSION.replace(/\./g, '\\.')}`));
  // Any other SHA (an imposter commit from the fork network): fails.
  const other = fakeGitLsRemote('d'.repeat(40), `v${VERSION}`);
  d = run(['doctor'], { cwd: dir, path: `${other}:${gh}`, online: true });
  assert.equal(d.code, 1);
  assert.match(d.out, /not the commit of any vX\.Y\.Z tag of dawnfix\/dawnfix/);
  // Offline: cannot check, says so.
  d = run(['doctor'], { cwd: dir, path: gh });
  assert.match(d.out, /could not check it is a release tag's commit \(offline\)/);
});

test('init and doctor on a public repo: a warning, no findings artifact, no names in summaries (M3)', () => {
  const dir = repo({}, 'example-org/my-app');
  const gh = fakeGh({ repo: { visibility: 'public', private: false }, secrets: ['DAWNFIX_AI_API_KEY'], vars: ['DAWNFIX_AWS_ROLE_ARN'] });
  const git = fakeGitLsRemote('e'.repeat(40), `v${VERSION}`);
  const r = run(['init', '--yes', '--log-group', 'staging-api', '--tools', 'dawnfix,parity,flare'], { cwd: dir, path: `${git}:${gh}`, online: true });
  assert.equal(r.code, 0, r.err);
  assert.match(r.err, /WARNING example-org\/my-app is a PUBLIC repository/);
  assert.match(readFileSync(join(dir, '.github/workflows/dawnfix.yml'), 'utf8'), /\n {6}upload-findings: "false" # public repo/);
  assert.match(readFileSync(join(dir, '.github/workflows/dawnfix-parity.yml'), 'utf8'), /\n {6}summary-names: "false"/);
  assert.match(readFileSync(join(dir, '.github/workflows/dawnfix-flare.yml'), 'utf8'), /\n {4}with:\n {6}summary-names: "false"/);
  const d = run(['doctor'], { cwd: dir, path: `${git}:${gh}`, online: true });
  assert.match(d.out, /warn {2}example-org\/my-app is a PUBLIC repository/);
  assert.match(d.out, /uploads no findings artifact on this public repo/);
  // doctor reads the parsed input, not a substring: an explicit "true" is flagged.
  const wfPath = join(dir, '.github/workflows/dawnfix.yml');
  writeFileSync(wfPath, readFileSync(wfPath, 'utf8').replace('upload-findings: "false"', 'upload-findings: "true" # upload-findings: false'));
  const d2 = run(['doctor'], { cwd: dir, path: `${git}:${gh}`, online: true });
  assert.match(d2.out, /sets upload-findings: true on a public repo/);
  // A private repo: no warning, the artifact stays on.
  const priv = repo({}, 'example-org/other');
  const gh2 = fakeGh({ repo: { visibility: 'private', private: true } });
  const p = run(['init', '--yes', '--log-group', 'staging-api'], { cwd: priv, path: `${git}:${gh2}`, online: true });
  assert.doesNotMatch(p.err, /PUBLIC/);
  assert.doesNotMatch(readFileSync(join(priv, '.github/workflows/dawnfix.yml'), 'utf8'), /upload-findings/);
});
