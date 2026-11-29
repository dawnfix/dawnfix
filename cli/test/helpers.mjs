import { execFileSync, spawnSync } from 'node:child_process';
import { chmodSync, mkdirSync, mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

export const CLI_DIR = join(dirname(fileURLToPath(import.meta.url)), '..');
export const REPO_ROOT = join(CLI_DIR, '..');
export const BIN = join(CLI_DIR, 'dist', 'cli.js');

/** A fresh git repo with a GitHub origin and the given files. */
export function repo(files = {}, slug = 'octo/shop-api') {
  const dir = mkdtempSync(join(tmpdir(), 'dawnfix-cli-'));
  execFileSync('git', ['init', '-q', '-b', 'main'], { cwd: dir });
  execFileSync('git', ['remote', 'add', 'origin', `git@github.com:${slug}.git`], { cwd: dir });
  for (const [p, text] of Object.entries(files)) {
    mkdirSync(dirname(join(dir, p)), { recursive: true });
    writeFileSync(join(dir, p), text);
  }
  return dir;
}

/** A directory with a fake `gh` that answers secret/variable lists from env and logs argv. */
export function fakeGh({ secrets = [], vars = [], fail = false, oidcSub = null, repo = null } = {}) {
  const dir = mkdtempSync(join(tmpdir(), 'dawnfix-gh-'));
  const gh = join(dir, 'gh');
  writeFileSync(gh, `#!/bin/sh
echo "$*" >> "${dir}/gh.log"
${fail ? 'echo "gh: not logged in" >&2; exit 4' : ''}
case "$1" in
  secret) echo '${JSON.stringify(secrets.map((name) => ({ name })))}' ;;
  variable) echo '${JSON.stringify(vars.map((name) => ({ name })))}' ;;
  api) case "$2" in
    */actions/oidc/customization/sub) ${oidcSub ? `echo '${JSON.stringify(oidcSub)}'` : 'echo "HTTP 404" >&2; exit 1'} ;;
    repos/*/*/*) echo "HTTP 404" >&2; exit 1 ;;
    repos/*/*) ${repo ? `echo '${JSON.stringify(repo)}'` : 'echo "HTTP 404" >&2; exit 1'} ;;
    *) echo "HTTP 404" >&2; exit 1 ;;
  esac ;;
esac
`);
  chmodSync(gh, 0o755);
  return dir;
}

/** A fake `git` that answers ls-remote of the dawnfix/dawnfix tag with `sha` and runs the real git otherwise. */
export function fakeGitLsRemote(sha, tag) {
  const dir = mkdtempSync(join(tmpdir(), 'dawnfix-git-'));
  const real = execFileSync('sh', ['-c', 'command -v git'], { encoding: 'utf8' }).trim();
  writeFileSync(join(dir, 'git'), `#!/bin/sh
if [ "$1" = ls-remote ]; then
  echo "$*" >> "${dir}/git.log"
  printf '%s\\trefs/tags/${tag}\\n' "${sha}"
  exit 0
fi
exec "${real}" "$@"
`);
  chmodSync(join(dir, 'git'), 0o755);
  return dir;
}

/** A fake `aws` that answers iam list-open-id-connect-providers with `providers` (ARNs), or fails without credentials. */
export function fakeAws({ providers = null } = {}) {
  const dir = mkdtempSync(join(tmpdir(), 'dawnfix-aws-'));
  const body = providers
    ? `echo '${JSON.stringify({ OpenIDConnectProviderList: providers.map((Arn) => ({ Arn })) })}'`
    : 'echo "Unable to locate credentials. You can configure credentials by running \"aws configure\"." >&2; exit 253';
  writeFileSync(join(dir, 'aws'), `#!/bin/sh
echo "$*" >> "${dir}/aws.log"
${body}
`);
  chmodSync(join(dir, 'aws'), 0o755);
  return dir;
}

/** Runs the bundle. Offline by default: no git ls-remote of the release tag, no gh or aws lookups.
 * Online, an `aws` without credentials comes after `path`, so the real one is never called. */
export function run(args, { cwd, path, input, online = false } = {}) {
  const env = { ...process.env, NO_COLOR: '1' };
  if (online) delete env.DAWNFIX_OFFLINE;
  else env.DAWNFIX_OFFLINE = '1';
  delete env.BITBUCKET_TOKEN; // doctor would call the real API with it
  delete env.BITBUCKET_EMAIL;
  const noAws = online ? `${fakeAws()}:` : '';
  env.PATH = `${path ? `${path}:` : ''}${noAws}${process.env.PATH}`;
  const p = spawnSync(process.execPath, [BIN, ...args], { cwd, env, encoding: 'utf8', input: input ?? '' });
  return { code: p.status, out: p.stdout, err: p.stderr };
}

/** A fresh git repo whose origin is a GitLab project (group/subgroup/project). */
export function gitlabRepo(files = {}, remote = 'git@gitlab.com:acme/platform/shop-api.git') {
  const dir = repo(files);
  execFileSync('git', ['remote', 'set-url', 'origin', remote], { cwd: dir });
  return dir;
}

/** A fresh git repo whose origin is a bitbucket.org repository (workspace/repo). */
export function bitbucketRepo(files = {}, remote = 'git@bitbucket.org:acme/shop-api.git') {
  const dir = repo(files);
  execFileSync('git', ['remote', 'set-url', 'origin', remote], { cwd: dir });
  return dir;
}
