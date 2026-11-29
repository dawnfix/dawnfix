// npx dawnfix init --tools parity,flare[,receipt]: Parity, Flare and Receipt on GitHub (callers of
// the reusable workflows), GitLab (one pinned include each) and Bitbucket (one custom pipeline each).
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { test } from 'node:test';
import { parse } from 'yaml';
import { CLI_DIR, REPO_ROOT, bitbucketRepo, gitlabRepo, repo, run } from './helpers.mjs';

const VERSION = JSON.parse(readFileSync(join(CLI_DIR, 'package.json'), 'utf8')).version;
const RAW = `https://raw.githubusercontent.com/dawnfix/dawnfix/v${VERSION}`;
const integrity = (p) => `sha256-${createHash('sha256').update(readFileSync(join(REPO_ROOT, p))).digest('base64')}`;
const GL = (t) => `templates/gitlab/${t}.gitlab-ci.yml`;
const PARITY_YML = 'version: 1\nenvironments:\n  staging:\n    region: eu-west-1\n    ssm: {paths: [/app/staging]}\n    ecs: [{cluster: c, services: ["*"]}]\n  prod:\n    region: eu-west-1\n    ssm: {paths: [/app/prod]}\n    ecs: [{cluster: c, services: ["*"]}]\n    skip: [lambda]\n';

test('GitLab: parity and flare alone, one include each, pinned to this release by integrity', () => {
  const dir = gitlabRepo({ '.parity.yml': PARITY_YML });
  const r = run(['init', '--yes', '--platform', 'gitlab', '--tools', 'parity,flare', '--parity-left', 'staging'], { cwd: dir });
  assert.equal(r.code, 0, r.err);
  assert.match(r.out, /wrote \.gitlab-ci\.yml\n/);
  assert.doesNotMatch(r.out, /wrote \.dawnfix\.yml/, 'no Dawnfix config without --tools dawnfix');
  const ci = parse(readFileSync(join(dir, '.gitlab-ci.yml'), 'utf8'));
  assert.deepEqual(ci, { include: ['dawnfix-parity', 'dawnfix-flare'].map((t) => ({ remote: `${RAW}/${GL(t)}`, integrity: integrity(GL(t)) })) });
  const o = r.out;
  assert.match(o, new RegExp(`curl -fsSLO ${RAW.replace(/[./]/g, '\\$&')}/parity/iam/parity-role-gitlab\\.yaml`));
  assert.match(o, /ProjectPath=acme\/platform\/shop-api Branch=main \\\n\s+CreateOIDCProvider=true IncludeEcsEnv=true\n/);
  assert.match(o, /\.parity\.yml reads ecs:/);
  assert.match(o, /verify_readonly\.py "<each RoleArn>" --profile parity --no-lambda-env\n/);
  assert.match(o, /glab variable set PARITY_LEFT --value staging; glab variable set PARITY_RIGHT --value prod/);
  assert.match(o, /glab schedule create --cron "41 5 \* \* 1" --ref main --description dawnfix-parity --variable "DAWNFIX_PARITY:true"/);
  assert.match(o, /glab variable set FLARE_CLOUDFLARE_API_TOKEN --masked --protected --scope dawnfix-flare/);
  assert.match(o, /--variable "DAWNFIX_FLARE:true"/);
  for (const line of o.split('\n').filter((l) => /FLARE_CLOUDFLARE_API_TOKEN|DAWNFIX_ENTERPRISE_KEY/.test(l) && /variable set/.test(l))) {
    assert.doesNotMatch(line, /--value/, `no secret on a command line: ${line}`);
  }
});

test('GitLab: with Dawnfix itself, its include first, the tools after it', () => {
  const dir = gitlabRepo();
  const r = run(['init', '--yes', '--tools', 'dawnfix,flare', '--log-group', 'api'], { cwd: dir });
  assert.equal(r.code, 0, r.err);
  const text = readFileSync(join(dir, '.gitlab-ci.yml'), 'utf8');
  assert.deepEqual(parse(text).include.map((i) => i.remote), [`${RAW}/${GL('dawnfix')}`, `${RAW}/${GL('dawnfix-flare')}`]);
  assert.match(text, /^# Also Dawnfix Flare: its jobs run when DAWNFIX_FLARE is true\.$/m);
  assert.match(r.out, /wrote \.dawnfix\.yml/);
  assert.match(r.out, /\nDawnfix Flare:\n1\. Flare's token/);
});

test('GitLab: an existing .gitlab-ci.yml is never changed; only the missing includes are printed', () => {
  const existing = `include:\n  - remote: ${RAW}/${GL('dawnfix-parity')}\n    integrity: x\nbuild:\n  script: [make]\n`;
  const dir = gitlabRepo({ '.gitlab-ci.yml': existing, '.parity.yml': PARITY_YML });
  const r = run(['init', '--yes', '--force', '--host', 'gitlab', '--tools', 'parity,flare'], { cwd: dir });
  assert.equal(r.code, 0, r.err);
  assert.equal(readFileSync(join(dir, '.gitlab-ci.yml'), 'utf8'), existing);
  assert.match(r.out, new RegExp(`include:\\n  - remote: ${`${RAW}/${GL('dawnfix-flare')}`.replace(/[./]/g, '\\$&')}\\n`));
  assert.doesNotMatch(r.out, /- remote: \S+dawnfix-parity\.gitlab-ci\.yml/);
  assert.match(r.out, /Already there: parity/);
});

test('Bitbucket: one file with each custom pipeline; the Parity role trusts one deployment environment', () => {
  const dir = bitbucketRepo();
  const r = run(['init', '--yes', '--host', 'bitbucket', '--tools', 'dawnfix,parity,flare', '--log-group', 'api'], { cwd: dir });
  assert.equal(r.code, 0, r.err);
  const doc = parse(readFileSync(join(dir, 'bitbucket-pipelines.yml'), 'utf8'));
  assert.deepEqual(Object.keys(doc.pipelines.custom), ['dawnfix', 'dawnfix-parity', 'dawnfix-flare']);
  const tpl = (n) => parse(readFileSync(join(REPO_ROOT, 'templates', 'bitbucket', `bitbucket-pipelines-${n}.yml`), 'utf8')).pipelines.custom[`dawnfix-${n}`];
  assert.deepEqual(doc.pipelines.custom['dawnfix-parity'], tpl('parity'));
  assert.deepEqual(doc.pipelines.custom['dawnfix-flare'], tpl('flare'));
  const o = r.out;
  assert.match(o, /EnvironmentUuid='\{<dawnfix-parity UUID>\}'/);
  assert.match(o, /Restrict it to your main branch \(Deployment permissions,\n\s+Bitbucket Premium\)/);
  assert.match(o, /--profile parity --no-lambda-env --no-ecs-env/);
  assert.match(o, /pipeline custom: dawnfix-parity/);
  assert.match(o, /pipeline custom: dawnfix-flare/);
  assert.match(o, /Secret-change tracking between runs is coming soon on Bitbucket/);
  assert.doesNotMatch(o, /not supported|AWS only/i);
});

test('Bitbucket: parity alone is the template itself; an existing file gets the block to merge', () => {
  let dir = bitbucketRepo();
  let r = run(['init', '--yes', '--host', 'bitbucket', '--tools', 'parity'], { cwd: dir });
  assert.equal(r.code, 0, r.err);
  assert.equal(readFileSync(join(dir, 'bitbucket-pipelines.yml'), 'utf8'),
    readFileSync(join(REPO_ROOT, 'templates', 'bitbucket', 'bitbucket-pipelines-parity.yml'), 'utf8'));
  dir = bitbucketRepo({ 'bitbucket-pipelines.yml': 'pipelines:\n  default:\n    - step: { script: [make] }\n' });
  r = run(['init', '--yes', '--host', 'bitbucket', '--tools', 'flare'], { cwd: dir });
  assert.equal(r.code, 0, r.err);
  assert.match(r.out, /Dawnfix Flare: under your pipelines: \(custom:\), indented as here:\n\n {4}dawnfix-flare:\n {6}- step:/);
});

test('GitHub: a pinned caller per tool; Receipt is GitHub only today, coming soon on the others', () => {
  const dir = repo({ '.parity.yml': PARITY_YML });
  const r = run(['init', '--yes', '--tools', 'parity,flare,receipt', '--parity-left', 'staging'], { cwd: dir });
  assert.equal(r.code, 0, r.err);
  const parity = parse(readFileSync(join(dir, '.github/workflows/dawnfix-parity.yml'), 'utf8'));
  assert.equal(parity.jobs.parity.uses, `dawnfix/dawnfix/.github/workflows/parity.yml@v${VERSION}`);
  assert.equal(parity.jobs.parity.with.left, 'staging');
  assert.deepEqual(parity.permissions, { contents: 'read', 'id-token': 'write' });
  const flare = parse(readFileSync(join(dir, '.github/workflows/dawnfix-flare.yml'), 'utf8'));
  assert.deepEqual(flare.permissions, { contents: 'read' });
  const receipt = parse(readFileSync(join(dir, '.github/workflows/dawnfix-receipt.yml'), 'utf8'));
  assert.equal(receipt.jobs.receipt.with['role-arn'], '${{ vars.RECEIPT_ROLE_ARN }}');
  // GitHub's Parity role keeps its defaults; the .parity.yml above reads no Lambda.
  assert.match(r.out, /GitHubOrg=octo GitHubRepo=shop-api Branch=main IncludeLambdaEnv=false/);
  for (const host of ['gitlab', 'bitbucket']) {
    const bad = run(['init', '--yes', '--host', host, '--tools', 'receipt'], { cwd: repo() });
    assert.equal(bad.code, 2);
    assert.match(bad.err, /Receipt on GitLab CI and Bitbucket Pipelines is coming soon/);
  }
});

test('--tools and --platform are checked', () => {
  const dir = repo();
  for (const [args, says] of [[['--tools', 'parity,logbill'], /--tools takes a comma list/],
    [['--host', 'gitlab', '--platform', 'bitbucket'], /differ/],
    [['--tools', 'flare', '--parity-left', 'x'], /are for --tools parity/],
    [['--tools', 'parity', '--parity-left', 'prod'], /must differ/],
    [['--tools', 'parity', '--parity-left', 'a b'], /environment name/]]) {
    const r = run(['init', '--yes', ...args], { cwd: dir });
    assert.equal(r.code, 2, args.join(' '));
    assert.match(r.err, says);
  }
  writeFileSync(join(dir, 'x'), '');
});
